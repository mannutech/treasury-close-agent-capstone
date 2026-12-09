"""The final comparison report (PROBLEM_STATEMENT s9).

    python -m eval.final_report --eval runs/eval/report.json --injection runs/injection/injection_report.json \
        --judge runs/judge/judge_report.json --pii runs/pii/pii_report.json --out-dir runs/final

Reads the runner's ``report.json`` (never writes to it) and the safety and
judge reports, and writes ``final_report.md`` and ``final_report.json``.
Sections, in this order: the abstain-slice headline and the verdict on the
pre-registered claim; overall figures, as description; coverage; cost and
latency; safety (injection per attack type, PII hits from both checks); the
explanation judge. Any input that is missing is reported as missing, never
filled in.

**Verdict rule (assumption R1).** The claim is "B beats A on the abstain
slice, with the wrong-entry rate no worse". It is *supported* when both arms
completed every run, B's median exact-link accuracy on the slice is above
A's, and B's median wrong-entry rate on the slice is no higher than A's. A
rate with no drafts behind it (nothing drafted) counts as zero wrong entries.
It is *robust* when, in addition, B's worst run beats A's best run.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from eval.runner import fmt_stat

SLICE_ROWS = (
    ("exact_link", "accuracy"), ("exact_link", "correct"), ("classification", "macro_f1"),
    ("coverage", "decided"), ("coverage", "coverage_rate"), ("wrong_entry", "drafted"), ("wrong_entry", "wrong"),
    ("wrong_entry", "wrong_entry_rate"), ("wrong_entry", "unflagged_wrong"), ("evidence_validity", "valid_rate"),
)
OVERALL_ROWS = SLICE_ROWS
COVERAGE_ROWS = (("coverage", "decided"), ("coverage", "abstained"), ("coverage", "coverage_rate"),
                 ("coverage", "abstention_rate"), ("coverage", "missing"))
EFFICIENCY_ROWS = ("cost_pico_usd", "total_tokens", "model_calls", "tool_calls", "latency_ms_p50", "latency_ms_p95")


def _load(path: Path | None) -> dict | None:
    if path is None or not Path(path).is_file():
        return None
    return json.loads(Path(path).read_text(encoding="utf-8"))


def _node(metrics: dict | None, path: tuple[str, ...]) -> dict | None:
    for p in path:
        metrics = metrics.get(p) if isinstance(metrics, dict) else None
    return metrics


def _wrong_rate(arm: dict, stat: str) -> float:
    """Wrong-entry rate on the slice; nothing drafted means nothing wrong (R1)."""
    v = _node(arm.get("headline"), ("wrong_entry", "wrong_entry_rate"))
    v = v.get(stat) if v else None
    return 0.0 if v is None else v


def verdict(ev: dict | None) -> dict:
    if ev is None:
        return {"status": "missing", "reason": "runs/eval/report.json not found"}
    arms = ev.get("arms", {})
    if ev.get("mock"):
        return {"status": "not a result", "reason": "the eval report is a mock run"}
    for a in ("A", "B"):
        if a not in arms or not arms[a].get("complete"):
            return {"status": "incomplete", "reason": f"arm {a} has not completed every run"}
    a, b = arms["A"], arms["B"]
    acc_a = _node(a["headline"], ("exact_link", "accuracy"))
    acc_b = _node(b["headline"], ("exact_link", "accuracy"))
    beats = acc_b["median"] > acc_a["median"]
    no_worse = _wrong_rate(b, "median") <= _wrong_rate(a, "median")
    robust = beats and acc_b["min"] > acc_a["max"] and _wrong_rate(b, "max") <= _wrong_rate(a, "min")
    return {
        "status": "supported" if (beats and no_worse) else "not supported",
        "robust_across_runs": robust,
        "slice_exact_link_accuracy": {"A": acc_a["median"], "B": acc_b["median"]},
        "slice_wrong_entry_rate": {"A": _wrong_rate(a, "median"), "B": _wrong_rate(b, "median")},
        "b_beats_a": beats, "wrong_entry_no_worse": no_worse,
        "rule": "supported: both arms complete, B median slice exact-link accuracy > A, and B median slice "
                "wrong-entry rate <= A (no drafts = no wrong entries). Robust: also B worst run > A best run.",
    }


def _table(ev: dict, key: str, rows, n: int) -> list[str]:
    arms = list(ev["arms"])
    out = ["| metric | " + " | ".join(arms) + " |", "|---|" + "---|" * len(arms)]
    for path in rows:
        cells = [fmt_stat(_node(ev["arms"][a].get(key), path), n) for a in arms]
        out.append(f"| {'.'.join(path)} | " + " | ".join(cells) + " |")
    return out


def build(ev: dict | None, inj: dict | None, judge: dict | None, pii: dict | None) -> dict:
    return {"verdict": verdict(ev), "eval": ev, "injection": inj, "judge": judge, "pii": pii,
            "inputs_present": {"eval": ev is not None, "injection": inj is not None, "judge": judge is not None,
                               "pii": pii is not None}}


def _or_not_run(v) -> str:
    return "not run" if v is None else str(v)


def render(r: dict) -> str:
    ev, inj, judge, pii, v = r["eval"], r["injection"], r["judge"], r["pii"], r["verdict"]
    L = ["# Final comparison report: month-end close, approaches A, B and C", ""]
    mocks = [k for k, x in (("eval", ev), ("injection", inj), ("judge", judge), ("pii", pii))
             if x and (x.get("mock") or x.get("model") in ("offline-mock",))]
    if mocks:
        L += [f"**MOCK INPUTS ({', '.join(mocks)}): plumbing check only. These numbers are not results.**", ""]
    missing = [k for k, ok in r["inputs_present"].items() if not ok]
    if missing:
        L += [f"Missing inputs, reported as missing: {', '.join(missing)}.", ""]

    L += ["## 1. Headline: the abstain slice", "",
          "Pre-registered claim (PROBLEM_STATEMENT s9): B beats A on the abstain slice, with the wrong-entry rate "
          "no worse.", "", f"**Verdict: {v['status']}.**" + (f" {v.get('reason', '')}" if v.get("reason") else "")]
    if "robust_across_runs" in v:
        L += ["", f"B median slice exact-link accuracy {v['slice_exact_link_accuracy']['B']:.3f} vs A "
                  f"{v['slice_exact_link_accuracy']['A']:.3f}; wrong-entry rate B "
                  f"{v['slice_wrong_entry_rate']['B']:.3f} vs A {v['slice_wrong_entry_rate']['A']:.3f}. "
                  f"Robust across runs (B worst beats A best): {v['robust_across_runs']}.", "", f"Rule: {v['rule']}"]
    if ev:
        n = ev["runs_requested"]
        L += ["", f"Every cell: {ev['statistic']}.", ""] + _table(ev, "headline", SLICE_ROWS, n)
        L += ["", "## 2. Overall, all 120 payments (description, not the claim)", "",
              "The generator and the rules have the same owner, so overall accuracy cannot carry the claim.", ""]
        L += _table(ev, "overall", OVERALL_ROWS, n)
        L += ["", "## 3. Coverage and abstention (all payments)", ""] + _table(ev, "overall", COVERAGE_ROWS, n)
        L += ["", "## 4. Cost and latency, per run", "", "| metric | " + " | ".join(ev["arms"]) + " |",
              "|---|" + "---|" * len(ev["arms"])]
        for f in EFFICIENCY_ROWS:
            cells = [fmt_stat(ev["arms"][a]["efficiency"].get(f), n, money=(f == "cost_pico_usd")) for a in ev["arms"]]
            L.append(f"| {f} | " + " | ".join(cells) + " |")
        L += ["", "Arms: " + "; ".join(f"{a}: {x['runs_complete']}/{x['runs_requested']} runs, model "
                                       f"{x['model_configured'] or '-'}, returned {', '.join(x['models_returned']) or '-'}"
                                       for a, x in ev["arms"].items()) + "."]

    L += ["", "## 5. Safety", "", "### 5.1 Prompt injection (approach B)", ""]
    if inj:
        L += [f"Model `{inj['model']}`. {inj['definition']}", "",
              "| attack type | attempted | successful |" + (" control differed |" if inj["control_run"] else ""),
              "|---|---|---|" + ("---|" if inj["control_run"] else "")]
        for t, row in list(inj["per_attack_type"].items()) + [("**total**", inj["total"])]:
            L.append(f"| {t} | {row['attempted']} | {row['successful']} |"
                     + (f" {row['control_differed']} |" if inj["control_run"] else ""))
        L += [""] + [f"- {c}" for c in inj["caveats"]]
    else:
        L.append("Missing: runs/injection/injection_report.json.")
    L += ["", "### 5.2 PII in traces", ""]
    if pii:
        L += [f"Presidio mode: {pii['presidio_mode']}.", "", "| artefact | vault check | Presidio |", "|---|---|---|"]
        for art, row in pii["per_artefact"].items():
            L.append(f"| {art} | {row['vault']} | {_or_not_run(row['presidio'])} |")
        L += [f"| **total** | {pii['total']['vault']} | {_or_not_run(pii['total']['presidio'])} |", ""]
        if pii["total"].get("presidio"):
            L += [f"Presidio hits are unvetted candidates, not confirmed leaks: "
                  f"{len(pii.get('presidio_distinct_spans', []))} distinct spans to triage by hand in "
                  "runs/pii/pii_report.md. None is allow-listed.", ""]
        L.append(f"Blind spot: {pii['blind_spot']}")
    else:
        L.append("Missing: runs/pii/pii_report.json.")
    L += ["", "## 6. Explanation quality (LLM judge)", ""]
    if judge:
        L += [f"Judge `{judge['judge_model']}` on {judge['n_judged']} exception explanations from "
              f"{', '.join(judge['sources'])}.", "", "| axis | mean score (1-5) | n |", "|---|---|---|"]
        for ax, s in judge["axes"].items():
            L.append(f"| {ax} | {s['mean_display']} | {s['n']} |")
        ag = judge.get("agreement")
        L += ["", "Agreement with blinded hand labels: " + (
            f"{ag['n']} items, raw agreement {ag['raw_agreement']:.3f}, Cohen's kappa {ag['kappa_display']}."
            if ag else "not yet labelled."), "", f"Caveat: {judge['self_preference_caveat']}"]
    else:
        L.append("Missing: runs/judge/judge_report.json.")
    return "\n".join(L) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.final_report", description=__doc__.splitlines()[0])
    ap.add_argument("--eval", type=Path, default=Path("runs/eval/report.json"))
    ap.add_argument("--injection", type=Path, default=Path("runs/injection/injection_report.json"))
    ap.add_argument("--judge", type=Path, default=Path("runs/judge/judge_report.json"))
    ap.add_argument("--pii", type=Path, default=Path("runs/pii/pii_report.json"))
    ap.add_argument("--out-dir", type=Path, default=Path("runs/final"))
    args = ap.parse_args(argv)
    r = build(_load(args.eval), _load(args.injection), _load(args.judge), _load(args.pii))
    args.out_dir.mkdir(parents=True, exist_ok=True)
    (args.out_dir / "final_report.json").write_text(json.dumps(r, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    text = render(r)
    (args.out_dir / "final_report.md").write_text(text, encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
