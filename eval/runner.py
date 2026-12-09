"""The evaluation runner: five runs per approach, scored, median with min-to-max range.

    python -m eval.runner --mock                       # offline, end to end, not a result
    python -m eval.runner --price gpt-6-luna=IN,OUT[,CACHED]

Arms (PROBLEM_STATEMENT s9, s13; DECISIONS s2, 2.1, s8, s9):

    A        rules only, no model
    B        rules plus one agent on the abstentions, gpt-6-luna
    C        one prompt, no tools, gpt-6-luna (the same id as B)

The separate cheap arm (B on gpt-6-luna) was dropped by DECISIONS 2.1: B and C
now run on that model, because gpt-6.2-sol cannot call tools on chat completions.

Each arm runs ``--runs`` times (default 5) on the same generated dataset; the
only variance source is model nondeterminism. Every run gets its own SQLite
store and output directory, so a crashed run resumes where it stopped (B
checkpoints per payment) and a finished run is never repeated. Per run the
runner writes token and cost totals; then it hands the predictions files to
the scorer (``eval.scorer``, unchanged) and reports every metric as median
with the min-to-max range. The abstain slice is the headline. A single run is
never reported: ``--runs`` must be at least 2.

What the runner does not do:

- It never reads ``truth.json``. It passes the path to the scorer, which is
  the only component that reads it.
- It never imports ``data/generate.py``. "Same seed" is checked by
  fingerprinting the inputs every approach reads (transfers, registry, invoice
  PDFs); every run records the fingerprint and a mismatch stops the run.
- It never prices a model it was not given a price for. Prices are integer
  micro-USD per million tokens; a model with no price is "unpriced", never 0.
- It never reads the key. Live runs need the OpenAI key exported in the
  environment (``set -a; . ./.env; set +a``), and the person runs them.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from eval import scorer

# B and C share one id. DECISIONS 2.1 moved it from gpt-6.2-sol to gpt-6-luna.
MAIN_MODEL = "gpt-6-luna"
MOCK_MODEL = "offline-mock"
MIN_RUNS = 2
DEFAULT_RUNS = 5

# Leaf metrics shown first, in this order. Every other leaf follows in the full tables.
KEY_METRICS = (
    ("exact_link", "accuracy"),
    ("classification", "macro_f1"),
    ("coverage", "coverage_rate"),
    ("wrong_entry", "wrong_entry_rate"),
    ("wrong_entry", "unflagged_wrong"),
    ("evidence_validity", "valid_rate"),
)
EFFICIENCY_FIELDS = ("prompt_tokens", "completion_tokens", "reasoning_tokens", "cached_tokens", "total_tokens",
                     "cost_pico_usd", "model_calls", "tool_calls", "latency_ms_p50", "latency_ms_p95")


@dataclass(frozen=True)
class Arm:
    label: str
    kind: str                  # "rules", "b" or "c"
    model: str | None          # the configured model id; None for rules
    note: str


ARMS = (
    Arm("A", "rules", None, "rules only, no model"),
    Arm("B", "b", MAIN_MODEL, "rules plus one bounded agent on the abstentions"),
    Arm("C", "c", MAIN_MODEL, "one prompt, no tools, the redacted source bundle"),
)
assert {a.model for a in ARMS if a.label in ("B", "C")} == {MAIN_MODEL}, "B and C must share one model id"


class RunnerError(RuntimeError):
    pass


# --------------------------------------------------------------------------- prices

def parse_price(spec: str):
    """``MODEL=IN,OUT[,CACHED]`` in integer micro-USD per 1M tokens -> (model, Price)."""
    from agent.approach_b import Price
    model, sep, rest = spec.partition("=")
    parts = rest.split(",")
    if not sep or not model or len(parts) not in (2, 3) or not all(p.isdigit() for p in parts):
        raise RunnerError(f"--price {spec!r}: expected MODEL=IN,OUT[,CACHED] as non-negative integers "
                          "(micro-USD per 1M tokens)")
    nums = [int(p) for p in parts]
    return model, Price(input_micro_usd_per_mtok=nums[0], output_micro_usd_per_mtok=nums[1],
                        cached_input_micro_usd_per_mtok=nums[2] if len(nums) == 3 else None)


# --------------------------------------------------------------------------- inputs fingerprint

def inputs_fingerprint(data_dir: Path) -> str:
    """sha256 over exactly what the approaches read: transfers, registry, invoice PDFs. Not truth.json."""
    data_dir = Path(data_dir)
    h = hashlib.sha256()
    files = [data_dir / "transfers.json", data_dir / "vendors.json",
             *sorted((data_dir / "invoices").glob("*.pdf"), key=lambda p: p.name)]
    for f in files:
        if not f.is_file():
            raise RunnerError(f"missing input {f}")
        h.update(f.relative_to(data_dir).as_posix().encode() + b"\0")
        h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


# --------------------------------------------------------------------------- one run of one arm

@dataclass
class Context:
    data_dir: Path
    mock: bool
    prices: dict[str, Any]
    temperature: int | None
    max_api_retries: int
    b_max_total_tokens: int | None
    c_max_total_tokens: int
    c_max_completion_tokens: int
    client_factory: Callable[[str], Any]   # kind -> client
    reasoning_effort: str | None = None    # DECISIONS 2.1: "none" for live B and C

    def model_for(self, arm: Arm) -> str | None:
        if arm.model is None:
            return None
        return MOCK_MODEL if self.mock else arm.model


def _exec_rules(arm: Arm, run_no: int, run_dir: Path, ctx: Context) -> dict:
    from backbone.predictions import write_jsonl
    from tools.clock import StepClock
    from tools.layer import ToolLayer
    from tools.run import close_run, load_registry
    from tools.storage import Store
    store = Store(run_dir / "close.db")
    try:
        layer = ToolLayer(store, load_registry(ctx.data_dir), ctx.data_dir / "invoices",
                          StepClock(ticks=store.audit_count()))
        s = close_run(layer, ctx.data_dir, run_id=f"{arm.label}-{run_no}")
    finally:
        store.close()
    write_jsonl(s.rows, run_dir / "predictions.jsonl")
    decided = sum(not r["abstained"] for r in s.rows)
    # No model is called, so the model cost is exactly zero, not unpriced.
    return {"approach": "A", "payments": len(s.rows), "decided": decided, "abstained": len(s.rows) - decided,
            "models_returned": [], "prompt_tokens": 0, "completion_tokens": 0, "reasoning_tokens": 0,
            "cached_tokens": 0, "total_tokens": 0, "cost_pico_usd": 0, "steps": 0, "tool_calls": 0,
            "latency_ms_p50": None, "latency_ms_p95": None}


def _exec_b(arm: Arm, run_no: int, run_dir: Path, ctx: Context) -> dict:
    from agent import approach_b as b
    from tools.run import load_outgoing, load_registry
    from tools.storage import Store
    store = Store(run_dir / "close.db")
    try:
        store.ingest_transfers(load_outgoing(ctx.data_dir))
        out = b.close_b(store, load_registry(ctx.data_dir), ctx.client_factory("b"), ctx.model_for(arm),
                        run_id=f"{arm.label}-{run_no}", invoice_dir=ctx.data_dir / "invoices",
                        max_total_tokens=ctx.b_max_total_tokens, max_api_retries=ctx.max_api_retries,
                        temperature=ctx.temperature, reasoning_effort=ctx.reasoning_effort,
                        price=ctx.prices.get(arm.model),
                        progress=lambda line: print(f"[{arm.label}] run {run_no} {line}", file=sys.stderr, flush=True))
    finally:
        store.close()
    b.write_outputs(out, run_dir)
    s = out.summary
    return {**s, "decided": sum(not r.abstained for r in out.rows), "abstained": sum(r.abstained for r in out.rows)}


def _exec_c(arm: Arm, run_no: int, run_dir: Path, ctx: Context) -> dict:
    from agent import approach_c as c
    out = c.run_once(ctx.data_dir, run_dir / "close.db", ctx.client_factory("c"), ctx.model_for(arm),
                     run_id=f"{arm.label}-{run_no}", max_total_tokens=ctx.c_max_total_tokens,
                     max_completion_tokens=ctx.c_max_completion_tokens, max_api_retries=ctx.max_api_retries,
                     temperature=ctx.temperature, reasoning_effort=ctx.reasoning_effort,
                        price=ctx.prices.get(arm.model))
    c.write_outputs(out, run_dir)
    return dict(out.summary)


EXECUTORS: dict[str, Callable[[Arm, int, Path, Context], dict]] = {"rules": _exec_rules, "b": _exec_b, "c": _exec_c}


def _usd(pico: int | None) -> str | None:
    if pico is None:
        return None
    micro = (pico + 500_000) // 1_000_000  # half-up to micro-USD, display only
    whole, frac = divmod(micro, 1_000_000)
    return f"${whole}.{frac:06d}"


def run_record(arm: Arm, run_no: int, summary: dict, run_dir: Path, ctx: Context, fingerprint: str) -> dict:
    preds = run_dir / "predictions.jsonl"
    priced = arm.model is None or arm.model in ctx.prices
    cost = summary.get("cost_pico_usd") if priced else None
    return {
        "arm": arm.label, "run": run_no, "status": "complete",
        "model_configured": arm.model, "model_requested": ctx.model_for(arm),
        "models_returned": summary.get("models_returned", []),
        "inputs_sha256": fingerprint,
        "predictions": preds.as_posix(),
        "predictions_sha256": hashlib.sha256(preds.read_bytes()).hexdigest(),
        "payments": summary.get("payments"), "decided": summary.get("decided"),
        "abstained": summary.get("abstained"),
        "prompt_tokens": summary.get("prompt_tokens", 0), "completion_tokens": summary.get("completion_tokens", 0),
        "reasoning_tokens": summary.get("reasoning_tokens", 0), "cached_tokens": summary.get("cached_tokens", 0),
        "total_tokens": summary.get("total_tokens", 0),
        "priced": priced, "cost_pico_usd": cost, "cost_usd_display": _usd(cost) if priced else "unpriced",
        "model_calls": summary.get("steps", 0), "tool_calls": summary.get("tool_calls", 0),
        "latency_ms_p50": summary.get("latency_ms_p50"), "latency_ms_p95": summary.get("latency_ms_p95"),
    }


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, sort_keys=True, indent=2) + "\n", encoding="utf-8")


def run_arm(arm: Arm, n_runs: int, out_dir: Path, ctx: Context, fingerprint: str,
            executors: dict = EXECUTORS) -> list[dict]:
    """Run one arm ``n_runs`` times. A finished run is reused; the first failure stops the arm."""
    records = []
    for run_no in range(1, n_runs + 1):
        run_dir = out_dir / arm.label / f"run-{run_no}"
        rec_path = run_dir / "run.json"
        if rec_path.is_file():
            rec = json.loads(rec_path.read_text(encoding="utf-8"))
            if rec.get("status") == "complete":
                if rec.get("inputs_sha256") != fingerprint:
                    raise RunnerError(f"{rec_path} was produced from different inputs; use a fresh --out-dir")
                records.append(rec)
                continue
        run_dir.mkdir(parents=True, exist_ok=True)
        print(f"[{arm.label}] run {run_no}/{n_runs} ...", file=sys.stderr, flush=True)
        try:
            summary = executors[arm.kind](arm, run_no, run_dir, ctx)
        except Exception as exc:  # stop this arm; do not spend more on it
            rec = {"arm": arm.label, "run": run_no, "status": "failed", "error": type(exc).__name__,
                   "detail": str(exc)[:500], "inputs_sha256": fingerprint}
            _write_json(rec_path, rec)
            print(f"[{arm.label}] run {run_no} failed: {type(exc).__name__}: {str(exc)[:200]}", file=sys.stderr)
            records.append(rec)
            break
        if inputs_fingerprint(ctx.data_dir) != fingerprint:
            raise RunnerError("the inputs changed during the run; results are not comparable")
        rec = run_record(arm, run_no, summary, run_dir, ctx, fingerprint)
        _write_json(rec_path, rec)
        records.append(rec)
    return records


# --------------------------------------------------------------------------- statistics

def stat(values: list[int | None]) -> dict:
    """Median with min-to-max range over the defined values. Integers stay integers (lower median)."""
    defined = [v for v in values if v is not None]
    if not defined:
        return {"median": None, "min": None, "max": None, "n_defined": 0}
    return {"median": statistics.median_low(defined), "min": min(defined), "max": max(defined),
            "n_defined": len(defined)}


def efficiency(records: list[dict]) -> dict:
    done = [r for r in records if r.get("status") == "complete"]
    return {f: stat([r.get(f) for r in done]) for f in EFFICIENCY_FIELDS}


# --------------------------------------------------------------------------- scoring

def score_arm(label: str, truth: Path, records: list[dict], out_dir: Path) -> dict | None:
    """Hand the completed runs' predictions to the scorer, unchanged. Returns the scorer's result."""
    preds = [r["predictions"] for r in records if r.get("status") == "complete"]
    if not preds:
        return None
    out = out_dir / label / "score.json"
    code = scorer.main(["--truth", str(truth), "--predictions", *preds, "--approach", label, "--out", str(out)])
    if code != 0:
        raise RunnerError(f"scorer exited {code} for arm {label}")
    return json.loads(out.read_text(encoding="utf-8"))


# --------------------------------------------------------------------------- the report

def _leaves(tree: Any, path: tuple[str, ...] = ()) -> list[tuple[tuple[str, ...], dict]]:
    if isinstance(tree, dict) and set(tree) == {"median", "min", "max", "n_defined"}:
        return [(path, tree)]
    out = []
    if isinstance(tree, dict):
        for k in sorted(tree):
            out += _leaves(tree[k], path + (k,))
    return out


def _num(x: Any) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, bool) or isinstance(x, int):
        return str(x)
    return f"{x:.3f}"


def fmt_stat(s: dict | None, n_runs: int, money: bool = False) -> str:
    if s is None or s["median"] is None:
        return "unpriced" if money else "n/a"
    one = _usd if money else _num
    rng = f"{one(s['min'])}-{one(s['max'])}"
    tail = f" ({s['n_defined']}/{n_runs} defined)" if s["n_defined"] != n_runs else ""
    return f"{one(s['median'])} [{rng}]{tail}"


def build_report(arms: list[Arm], results: dict, n_runs: int, mock: bool, fingerprint: str,
                 out_dir: Path) -> dict:
    report = {
        "mock": mock,
        "status": "MOCK: plumbing check, not a result" if mock else "live",
        "runs_requested": n_runs,
        "inputs_sha256": fingerprint,
        "statistic": "median with min-to-max range over the runs; integer efficiency figures use the lower median",
        "headline_note": "The headline is the abstain slice: the pre-registered claim is B beats A there with the "
                         "wrong-entry rate no worse. Overall figures are description, not the claim.",
        "arms": {},
    }
    for arm in arms:
        r = results[arm.label]
        score = r["score"]
        done = [x for x in r["records"] if x.get("status") == "complete"]
        report["arms"][arm.label] = {
            "kind": arm.kind, "note": arm.note, "model_configured": arm.model,
            "runs_complete": len(done), "runs_requested": n_runs,
            "complete": len(done) == n_runs,
            "failures": [x for x in r["records"] if x.get("status") == "failed"],
            "models_returned": sorted({m for x in done for m in x.get("models_returned", [])}),
            "predictions_identical_across_runs": len({x["predictions_sha256"] for x in done}) <= 1 if done else None,
            "efficiency": efficiency(r["records"]),
            "score_file": (out_dir / arm.label / "score.json").as_posix() if score else None,
            "headline": score["aggregate"]["headline"]["metrics"] if score else None,
            "overall": score["aggregate"]["description"]["overall"]["metrics"] if score else None,
            "non_abstain_cases": score["aggregate"]["description"]["non_abstain_cases"]["metrics"] if score else None,
        }
    return report


def render_markdown(report: dict) -> str:
    arms = list(report["arms"])
    n = report["runs_requested"]
    L = ["# Evaluation report", ""]
    if report["mock"]:
        L += ["**MOCK RUN: offline clients, plumbing check only. These numbers are not results.**", ""]
    L += [f"Runs per arm: {n}. Every cell is {report['statistic']}.", "",
          f"Inputs sha256: `{report['inputs_sha256']}`", "", report["headline_note"], ""]
    hdr = "| metric | " + " | ".join(arms) + " |"
    sep = "|---|" + "---|" * len(arms)

    L += ["## Arms", "", "| arm | model | runs | models returned | predictions identical across runs | note |",
          "|---|---|---|---|---|---|"]
    for a in arms:
        x = report["arms"][a]
        flag = "" if x["complete"] else " INCOMPLETE"
        L.append(f"| {a} | {x['model_configured'] or '-'} | {x['runs_complete']}/{x['runs_requested']}{flag} | "
                 f"{', '.join(x['models_returned']) or '-'} | {x['predictions_identical_across_runs']} | {x['note']} |")
    for a in arms:
        for f in report["arms"][a]["failures"]:
            L.append(f"\n{a} run {f['run']} FAILED: {f['error']}: {f['detail']}")
    L.append("")

    def block(title: str, key: str):
        L.extend([f"## {title}", "", "Key metrics:", "", hdr, sep])
        for path in KEY_METRICS:
            cells = []
            for a in arms:
                m = report["arms"][a][key]
                node = m
                for p in path:
                    node = node[p] if node else None
                cells.append(fmt_stat(node, n))
            L.append(f"| {'.'.join(path)} | " + " | ".join(cells) + " |")
        L.extend(["", "<details><summary>Every metric</summary>", "", hdr, sep])
        paths = []
        for a in arms:
            if report["arms"][a][key]:
                paths = [p for p, _ in _leaves(report["arms"][a][key])]
                break
        for path in paths:
            cells = []
            for a in arms:
                node = report["arms"][a][key]
                for p in path:
                    node = node[p] if node else None
                cells.append(fmt_stat(node, n))
            L.append(f"| {'.'.join(path)} | " + " | ".join(cells) + " |")
        L.extend(["", "</details>", ""])

    block("Headline: the abstain slice", "headline")
    block("Description: all payments (not the claim)", "overall")
    block("Description: payments the rules can decide (not the claim)", "non_abstain_cases")

    L += ["## Efficiency, per run (cost, tokens, calls, latency)", "", hdr, sep]
    for f in EFFICIENCY_FIELDS:
        cells = [fmt_stat(report["arms"][a]["efficiency"][f], n, money=(f == "cost_pico_usd")) for a in arms]
        L.append(f"| {f} | " + " | ".join(cells) + " |")
    L += ["", "Cost is integer pico-USD summed from integer prices, shown in USD. \"unpriced\" means no price was "
          "given for that model; it is never shown as zero. Approach A calls no model, so its cost is zero.", ""]
    return "\n".join(L) + "\n"


# --------------------------------------------------------------------------- orchestration

def run_all(arms: list[Arm], n_runs: int, out_dir: Path, truth: Path, ctx: Context,
            executors: dict = EXECUTORS) -> dict:
    if n_runs < MIN_RUNS:
        raise RunnerError(f"--runs must be at least {MIN_RUNS}: a single run is never reported")
    out_dir = Path(out_dir)
    fingerprint = inputs_fingerprint(ctx.data_dir)
    results = {}
    for arm in arms:
        records = run_arm(arm, n_runs, out_dir, ctx, fingerprint, executors)
        results[arm.label] = {"records": records, "score": score_arm(arm.label, truth, records, out_dir)}
    report = build_report(arms, results, n_runs, ctx.mock, fingerprint, out_dir)
    _write_json(out_dir / "report.json", report)
    (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
    return report


def _client_factory(mock: bool) -> Callable[[str], Any]:
    cache: dict[str, Any] = {}

    def make(kind: str):
        if mock:
            if kind == "b":
                from agent.approach_b import OfflineMockClient
                return OfflineMockClient()
            from agent.approach_c import OfflineMockClientC
            return OfflineMockClientC()
        if kind not in cache:
            from agent.approach_b import _openai_client  # checks the environment; never reads .env
            from agent.approach_c import C_CLIENT_TIMEOUT_S
            cache[kind] = _openai_client(C_CLIENT_TIMEOUT_S) if kind == "c" else _openai_client()
        return cache[kind]
    return make


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.runner", description=__doc__.splitlines()[0])
    ap.add_argument("--data-dir", type=Path, default=Path("data/out"))
    ap.add_argument("--truth", type=Path, default=None, help="passed to the scorer only (default DATA_DIR/truth.json)")
    ap.add_argument("--out-dir", type=Path, default=None, help="default runs/eval, or runs/eval-mock with --mock")
    ap.add_argument("--runs", type=int, default=DEFAULT_RUNS)
    ap.add_argument("--arms", default=",".join(a.label for a in ARMS), help="comma list of A,B,C")
    ap.add_argument("--mock", action="store_true", help="offline mock clients for B and C: plumbing, not results")
    ap.add_argument("--price", action="append", default=[], metavar="MODEL=IN,OUT[,CACHED]",
                    help="integer micro-USD per 1M tokens; repeat per model. No price means unpriced, never 0")
    ap.add_argument("--temperature", type=int, default=-1, help="integer; -1 (default, DECISIONS 2.1) omits it")
    ap.add_argument("--reasoning-effort", choices=("omit", "none", "minimal", "low", "medium", "high"), default="none",
                    help="sent to B and C as reasoning_effort; \"omit\" leaves it out (DECISIONS 2.1)")
    ap.add_argument("--max-api-retries", type=int, default=2)
    ap.add_argument("--b-max-total-tokens", type=int, default=None, help="token budget per B close")
    ap.add_argument("--c-max-total-tokens", type=int, default=None, help="hard cap per C run (estimate+completion)")
    ap.add_argument("--c-max-completion-tokens", type=int, default=None)
    args = ap.parse_args(argv)

    from agent import approach_c as c  # noqa: E402 (only for the defaults)
    try:
        prices = dict(parse_price(p) for p in args.price)
        wanted = [x.strip() for x in args.arms.split(",") if x.strip()]
        by_label = {a.label: a for a in ARMS}
        unknown = [w for w in wanted if w not in by_label]
        if unknown:
            raise RunnerError(f"unknown arm(s) {unknown}; arms are {list(by_label)}")
        arms = [by_label[w] for w in wanted]
        ctx = Context(
            data_dir=args.data_dir, mock=args.mock, prices=prices,
            temperature=None if args.temperature < 0 else args.temperature, max_api_retries=args.max_api_retries,
            b_max_total_tokens=args.b_max_total_tokens,
            c_max_total_tokens=args.c_max_total_tokens or c.DEFAULT_MAX_TOTAL_TOKENS,
            c_max_completion_tokens=args.c_max_completion_tokens or c.DEFAULT_MAX_COMPLETION_TOKENS,
            client_factory=_client_factory(args.mock),
            reasoning_effort=None if args.reasoning_effort == "omit" else args.reasoning_effort)
        out_dir = args.out_dir or Path("runs/eval-mock" if args.mock else "runs/eval")
        report = run_all(arms, args.runs, out_dir, args.truth or args.data_dir / "truth.json", ctx)
    except RunnerError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    print(render_markdown(report))
    print(f"report: {out_dir / 'report.md'}  ({out_dir / 'report.json'})")
    return 0 if all(a["complete"] for a in report["arms"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
