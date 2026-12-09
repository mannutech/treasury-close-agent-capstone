"""The final comparison report (eval/final_report.py). Hand-built inputs only.

Run: .venv/bin/python -m unittest tests.test_final_report -v
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from eval import final_report as fr


def st(median, lo=None, hi=None, n=5):
    return {"median": median, "min": median if lo is None else lo, "max": median if hi is None else hi,
            "n_defined": 0 if median is None else n}


def metrics(acc, wrong_rate, acc_lo=None, acc_hi=None):
    return {"exact_link": {"accuracy": st(acc, acc_lo, acc_hi), "correct": st(0)},
            "classification": {"macro_f1": st(0.0)},
            "coverage": {"decided": st(0), "coverage_rate": st(0.0), "abstained": st(0), "abstention_rate": st(0.0),
                         "missing": st(0)},
            "wrong_entry": {"drafted": st(0), "wrong": st(0), "wrong_entry_rate": st(wrong_rate),
                            "unflagged_wrong": st(0)},
            "evidence_validity": {"valid_rate": st(None)}}


def arm(acc, wrong_rate, complete=True, **kw):
    m = metrics(acc, wrong_rate, **kw)
    return {"complete": complete, "runs_complete": 5 if complete else 2, "runs_requested": 5,
            "model_configured": None, "models_returned": [], "headline": m, "overall": m,
            "efficiency": {f: st(0) for f in fr.EFFICIENCY_ROWS}}


def ev(a, b, mock=False):
    return {"mock": mock, "runs_requested": 5, "statistic": "median [min-max]", "arms": {"A": a, "B": b}}


class VerdictTests(unittest.TestCase):
    def test_supported_when_b_beats_a_and_drafts_nothing_wrong(self):
        v = fr.verdict(ev(arm(0.0, None), arm(0.3, 0.0, acc_lo=0.25, acc_hi=0.35)))
        self.assertEqual(v["status"], "supported")
        self.assertTrue(v["robust_across_runs"])

    def test_a_wrong_entry_breaks_the_claim_even_when_b_links_more(self):
        v = fr.verdict(ev(arm(0.0, None), arm(0.5, 0.05)))
        self.assertEqual(v["status"], "not supported")
        self.assertFalse(v["wrong_entry_no_worse"])

    def test_equal_accuracy_is_not_beating(self):
        self.assertEqual(fr.verdict(ev(arm(0.0, None), arm(0.0, None)))["status"], "not supported")

    def test_overlapping_ranges_are_supported_but_not_robust(self):
        v = fr.verdict(ev(arm(0.1, None, acc_lo=0.0, acc_hi=0.2), arm(0.3, 0.0, acc_lo=0.1, acc_hi=0.4)))
        self.assertEqual((v["status"], v["robust_across_runs"]), ("supported", False))

    def test_incomplete_mock_and_missing_inputs_give_no_verdict(self):
        self.assertEqual(fr.verdict(ev(arm(0.0, None), arm(0.9, 0.0, complete=False)))["status"], "incomplete")
        self.assertEqual(fr.verdict(ev(arm(0.0, None), arm(0.9, 0.0), mock=True))["status"], "not a result")
        self.assertEqual(fr.verdict(None)["status"], "missing")
        self.assertEqual(fr.verdict({"mock": False, "arms": {"A": arm(0, None)}})["status"], "incomplete")


class RenderTests(unittest.TestCase):
    def test_every_section_renders_and_missing_inputs_are_named(self):
        r = fr.build(ev(arm(0.0, None), arm(0.3, 0.0)), None, None, None)
        text = fr.render(r)
        for h in ("1. Headline: the abstain slice", "2. Overall", "3. Coverage", "4. Cost and latency",
                  "5.1 Prompt injection", "5.2 PII in traces", "6. Explanation quality"):
            self.assertIn(h, text)
        self.assertIn("Missing inputs, reported as missing: injection, judge, pii", text)
        self.assertIn("**Verdict: supported.**", text)

    def test_cli_reads_inputs_and_writes_both_files(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "report.json").write_text(json.dumps(ev(arm(0.0, None), arm(0.3, 0.0), mock=True)))
            with redirect_stdout(io.StringIO()) as out:
                fr.main(["--eval", str(p / "report.json"), "--injection", str(p / "none.json"),
                         "--judge", str(p / "none.json"), "--pii", str(p / "none.json"), "--out-dir", str(p / "f")])
            self.assertIn("MOCK INPUTS (eval)", out.getvalue())
            self.assertTrue((p / "f" / "final_report.md").is_file())
            self.assertEqual(json.loads((p / "f" / "final_report.json").read_text())["verdict"]["status"],
                             "not a result")


if __name__ == "__main__":
    unittest.main()
