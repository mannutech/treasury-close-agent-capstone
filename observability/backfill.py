"""Load the recorded live evaluation (10 Dec 2026) into Langfuse as traces and scores.

    python -m observability.backfill --dry-run out.json   # write the OTLP + scores payloads, send nothing
    python -m observability.backfill                      # send, with LANGFUSE_* from the environment
                                                          # or from the git-ignored .langfuse.env

For each approach (A rules, B bounded agent, C single prompt) and each scored
run (1 to ``runs_requested`` in ``runs/eval/report.json``; later run
directories were not scored and are skipped), it sends one trace:

* a root span carrying the run record (tokens, latency, decided, abstained);
* for B, one agent span per payment the agent handled, with a generation per
  model step (model, tokens, cached, latency, finish reason) and a tool span
  per tool call the step asked for (names only: the run recorded no tool
  arguments or results);
* for C, the single generation;
* the scorer's headline metrics for that run (the pre-registered abstain slice)
  as scores on the trace.

Metadata only: the recorded runs kept counts and names, not prompts, so there
is no content to send. Timestamps are reconstructed: each run ends when its
``run.json`` was written, and steps are laid back to back from their recorded
latencies. Ids are derived from stable keys, so sending twice updates the same
traces rather than adding new ones.

Reads ``runs/`` and, for the keys, the environment or ``.langfuse.env`` (LANGFUSE_* lines
only). Never reads ``.env``, which holds the model key.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

from gateway.otel import Exporter, LangfuseConfig, Span, as_json, otlp_body, trace_id

ARM_NAMES = {"A": "rules (backbone)", "B": "bounded agent on A's abstentions", "C": "single prompt"}
HEADLINE_SCORES = {  # score name -> path in the scorer's headline metrics
    "abstain_slice.exact_link_accuracy": ("exact_link", "accuracy"),
    "abstain_slice.coverage_rate": ("coverage", "coverage_rate"),
    "abstain_slice.wrong_entry_rate": ("wrong_entry", "wrong_entry_rate"),
    "abstain_slice.unflagged_wrong_entry_rate": ("wrong_entry", "unflagged_wrong_entry_rate"),
    "abstain_slice.evidence_valid_rate": ("evidence_validity", "valid_rate"),
    "abstain_slice.macro_f1": ("classification", "macro_f1"),
}
RUN_FIELDS = ("payments", "decided", "abstained", "model_calls", "tool_calls", "prompt_tokens", "completion_tokens",
              "cached_tokens", "reasoning_tokens", "total_tokens", "latency_ms_p50", "latency_ms_p95",
              "model_requested", "inputs_sha256", "predictions_sha256")


def _read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _usage(rec: dict) -> str:
    return as_json({k: v for k, v in {"input": rec.get("prompt_tokens"), "output": rec.get("completion_tokens"),
                                      "input_cached_tokens": rec.get("cached_tokens"),
                                      "output_reasoning_tokens": rec.get("reasoning_tokens")}.items()
                    if isinstance(v, int)})


def _common(exp: Exporter, arm: str, run: int) -> dict:
    return {**exp.common(session="recorded-eval-2026-12-10", trace_name=f"eval {arm} run {run}"),
            "langfuse.trace.tags": ["recorded-eval", f"approach-{arm}"],
            "langfuse.trace.metadata.approach": arm, "langfuse.trace.metadata.run": run}


def _steps(exp: Exporter, base: dict, trace: str, parent: str, steps: list[dict], t: int) -> tuple[list[Span], int]:
    """Generations back to back from ``t`` (ns), each followed by its tool calls (zero length)."""
    out = []
    for st in steps:
        key = f"{parent}:step:{st.get('step')}"
        end = t + int(st.get("latency_ns") or 0)
        out.append(Span(trace, key, "chat.completions", t, end, {
            **base, "langfuse.observation.type": "generation",
            "langfuse.observation.model.name": st.get("model_returned"),
            "langfuse.observation.usage_details": _usage(st),
            "langfuse.observation.metadata.step": st.get("step"),
            "langfuse.observation.metadata.finish_reason": st.get("finish_reason")}, parent_key=parent))
        for i, name in enumerate(st.get("tool_calls") or []):
            out.append(Span(trace, f"{key}:tool:{i}", str(name), end, end,
                            {**base, "langfuse.observation.type": "tool"}, parent_key=parent))
        t = end
    return out, t


def run_spans(exp: Exporter, runs_dir: Path, arm: str, run: int) -> list[Span]:
    rd = runs_dir / arm / f"run-{run}"
    rec = json.loads((rd / "run.json").read_text(encoding="utf-8"))
    end_ns = int((rd / "run.json").stat().st_mtime * 1e9)
    trace, root = f"eval:{arm}:run-{run}", f"eval:{arm}:run-{run}:root"
    base = _common(exp, arm, run)
    spans: list[Span] = []
    if arm == "B":
        metrics = _read_jsonl(rd / "metrics.jsonl")
        preds = {p["payment_id"]: p for p in _read_jsonl(rd / "predictions.jsonl")}
        t = end_ns - sum(int(m.get("latency_ns") or 0) for m in metrics)
        start_ns = t
        for m in metrics:
            pkey = f"{trace}:payment:{m['payment_id']}"
            p0 = t
            steps, t = _steps(exp, base, trace, pkey, m.get("step_log") or [], t)
            pred = preds.get(m["payment_id"], {})
            spans.append(Span(trace, pkey, "agent on one payment", p0, max(t, p0 + int(m.get("latency_ns") or 0)), {
                **base, "langfuse.observation.type": "agent",
                "langfuse.observation.level": "DEFAULT" if m.get("status") != "error" else "ERROR",
                "langfuse.observation.status_message": m.get("status"),
                "langfuse.observation.usage_details": _usage(m),
                "langfuse.observation.metadata.payment_id": m["payment_id"],
                "langfuse.observation.metadata.status": m.get("status"),
                "langfuse.observation.metadata.escalation_reason": m.get("escalation_reason"),
                "langfuse.observation.metadata.steps": m.get("steps"),
                "langfuse.observation.metadata.tool_calls": m.get("tool_calls"),
                "langfuse.observation.metadata.validation_rejections": m.get("validation_rejections"),
                "langfuse.observation.metadata.abstained": pred.get("abstained"),
                "langfuse.observation.metadata.outcome": pred.get("outcome"),
                "langfuse.observation.metadata.invoice_id": pred.get("invoice_id"),
                "langfuse.observation.metadata.decided_by": pred.get("decided_by")}, parent_key=root))
            spans.extend(steps)
    elif arm == "C":
        m = json.loads((rd / "metrics.json").read_text(encoding="utf-8"))
        start_ns = end_ns - int(m.get("latency_ns") or 0)
        steps, _ = _steps(exp, base, trace, root, m.get("step_log") or [], start_ns)
        spans.extend(steps)
    else:
        start_ns = end_ns - 1_000_000
    root_attrs = {**base, "langfuse.observation.type": "chain" if arm != "B" else "agent",
                  "langfuse.observation.input": as_json({"approach": arm, "what": ARM_NAMES[arm], "run": run}),
                  "langfuse.observation.output": as_json({k: rec.get(k) for k in RUN_FIELDS}),
                  **{f"langfuse.observation.metadata.{k}": rec.get(k) for k in RUN_FIELDS}}
    if isinstance(rec.get("prompt_tokens"), int):
        root_attrs["langfuse.observation.usage_details"] = _usage(rec)
    spans.insert(0, Span(trace, root, f"approach {arm}: {ARM_NAMES[arm]}", start_ns, end_ns, root_attrs))
    return spans


def run_scores(runs_dir: Path, arm: str, run: int) -> list[dict]:
    score = json.loads((runs_dir / arm / "score.json").read_text(encoding="utf-8"))
    head = score["runs"][run - 1]["headline"]["metrics"]
    tkey = f"eval:{arm}:run-{run}"
    out = []
    for name, (group, key) in HEADLINE_SCORES.items():
        v = head.get(group, {}).get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            out.append({"id": hashlib.sha256(f"score:{tkey}:{name}".encode()).hexdigest()[:32],
                        "traceId": trace_id(tkey), "name": name, "value": v, "dataType": "NUMERIC",
                        "comment": f"scorer {score.get('scorer_version')}, abstain slice, n={score['runs'][run - 1]['headline']['n']}"})
    return out


def build(runs_dir: Path, exp: Exporter) -> tuple[list[Span], list[dict]]:
    n = int(json.loads((runs_dir / "report.json").read_text(encoding="utf-8"))["runs_requested"])
    spans, scores = [], []
    for arm in ("A", "B", "C"):
        for run in range(1, n + 1):
            spans += run_spans(exp, runs_dir, arm, run)
            scores += run_scores(runs_dir, arm, run)
    return spans, scores


def already_sent(exp: Exporter, trace_keys: list[str], get=None) -> list[str]:
    """Trace keys that Langfuse already holds. Re-sending the same span ids duplicates observations."""
    import urllib.error
    import urllib.parse
    import urllib.request

    def default_get(url: str, headers: dict) -> dict:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
            return json.loads(r.read())

    get = get or default_get
    headers = {k: v for k, v in exp._headers().items() if k != "Content-Type"}
    found = []
    for key in trace_keys:
        url = exp.cfg.host + "/api/public/v2/observations?" + urllib.parse.urlencode({"traceId": trace_id(key), "limit": 1})
        if get(url, headers).get("data"):
            found.append(key)
    return found


def load_env_file(path: Path, env: dict) -> int:
    """Add LANGFUSE_* settings from a git-ignored KEY=VALUE file; the environment wins. Returns how many."""
    if not path.is_file():
        return 0
    n = 0
    for line in path.read_text(encoding="utf-8").splitlines():
        key, sep, value = line.strip().removeprefix("export ").partition("=")
        key, value = key.strip(), value.strip().strip("'\"")
        if sep and key.startswith("LANGFUSE_") and value and not env.get(key, "").strip():
            env[key] = value
            n += 1
    return n


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--runs-dir", default="runs/eval", type=Path)
    ap.add_argument("--dry-run", metavar="OUT", type=Path, help="write the payloads to OUT and send nothing")
    ap.add_argument("--resend", action="store_true",
                    help="send even if Langfuse already holds these traces (Langfuse then stores the spans twice)")
    ap.add_argument("--env-file", type=Path,
                    help="git-ignored file of LANGFUSE_* settings; default: .langfuse.env here, else in the "
                         "checkout that holds --runs-dir. The environment wins")
    args = ap.parse_args(argv)
    env = dict(os.environ)
    candidates = [args.env_file] if args.env_file else [Path(".langfuse.env"),
                                                        args.runs_dir.resolve().parent.parent / ".langfuse.env"]
    env_file = next((f for f in candidates if f.is_file()), None)
    if env_file is not None:
        load_env_file(env_file, env)
    cfg = LangfuseConfig.from_env(env)
    cfg.environment, cfg.daily_span_cap = "recorded-eval", 10**9
    if args.dry_run:
        exp = Exporter(cfg, "treasury-close-eval", background=False)
        spans, scores = build(args.runs_dir, exp)
        args.dry_run.write_text(json.dumps({"traces": otlp_body(spans, "treasury-close-eval"), "scores": scores},
                                           indent=1, sort_keys=True), encoding="utf-8")
        print(f"{len(spans)} spans, {len(scores)} scores written to {args.dry_run}")
        return 0
    if not cfg.enabled:
        where = f"the environment and {env_file}" if env_file else \
            "the environment (no key file at " + " or ".join(str(f) for f in candidates) + ")"
        print(f"Langfuse settings missing from {where}: " + ", ".join(cfg.missing()), file=sys.stderr)
        return 2
    exp = Exporter(cfg, "treasury-close-eval", background=False, max_queue=10**6, batch=200)
    spans, scores = build(args.runs_dir, exp)
    if not args.resend:
        keys = sorted({s.trace_key for s in spans})
        try:
            done = already_sent(exp, keys)
        except Exception as exc:  # cannot tell: do not risk duplicating
            print(f"could not check Langfuse for earlier sends ({type(exc).__name__}); nothing sent. "
                  "Use --resend to send anyway.", file=sys.stderr)
            return 3
        if done:
            print(f"Langfuse already holds {len(done)} of these {len(keys)} traces; nothing sent. Sending again "
                  "would store every span twice. Use --resend only after deleting them in Langfuse.", file=sys.stderr)
            return 3
    exp.add(*spans)
    for s in scores:
        exp.score(**s)
    exp.flush()
    c = exp.counts
    print(f"spans sent {c['spans_sent']}, failed {c['spans_failed']}; scores sent {c['scores_sent']}, "
          f"failed {c['scores_failed']}; last HTTP status {c['last_status']}")
    return 0 if not (c["spans_failed"] or c["scores_failed"]) else 1


if __name__ == "__main__":
    sys.exit(main())
