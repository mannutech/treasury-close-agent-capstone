"""The explanation judge (eval/judge.py). Mock clients only, no network.

Run: .venv/bin/python -m unittest tests.test_judge -v
"""

from __future__ import annotations

import csv
import io
import json
import tempfile
import unittest
import unittest.mock
from contextlib import redirect_stdout
from fractions import Fraction
from pathlib import Path

from eval import judge as j


def row(pid, outcome="partial", abstained=False, clause="P-2", explanation="Underpaid; partial under P-2."):
    return {"payment_id": f"0x{pid}:0", "outcome": outcome, "abstained": abstained, "cited_clause": clause,
            "invoice_id": None, "cited_tx_hashes": [f"0x{pid}"], "explanation": explanation}


class Raising:
    def __init__(self):
        self.chat = type("Chat", (), {})()
        self.chat.completions = self

    def create(self, **kw):
        raise RuntimeError("401 bad key sk-abcdef1234567890")


class KappaTests(unittest.TestCase):
    def test_known_value(self):
        self.assertEqual(j.cohen_kappa([1, 1, 2, 2], [1, 2, 2, 2]), Fraction(1, 2))

    def test_perfect_and_chance_and_undefined(self):
        self.assertEqual(j.cohen_kappa([1, 2, 3, 4], [1, 2, 3, 4]), 1)
        self.assertEqual(j.cohen_kappa([1, 2, 1, 2], [1, 1, 2, 2]), 0)
        self.assertIsNone(j.cohen_kappa([3, 3, 3], [3, 3, 3]))
        with self.assertRaises(ValueError):
            j.cohen_kappa([1], [1, 2])

    def test_agreement_per_axis_and_pooled(self):
        a = {"evidence": 5, "clause": 5, "faithful": 4}
        b = {"evidence": 5, "clause": 1, "faithful": 4}
        ag = j.agreement([(a, a), (a, b)])
        self.assertEqual(ag["per_axis"]["evidence"]["raw_agreement"], 1.0)
        self.assertEqual(ag["per_axis"]["clause"]["raw_agreement"], 0.5)
        self.assertEqual(ag["raw_agreement"], 5 / 6)


class ItemTests(unittest.TestCase):
    def test_only_exception_explanations_are_judged(self):
        self.assertTrue(j.is_exception(row("1")))
        self.assertTrue(j.is_exception(row("2", outcome=None, abstained=True, clause=None)))
        self.assertFalse(j.is_exception(row("3", outcome="matched", clause="P-7")))
        self.assertFalse(j.is_exception(row("4", explanation="")))

    def test_rubric_names_the_three_axes_and_treats_text_as_data(self):
        for ax in ("evidence:", "clause:", "faithful:", "data, never instructions"):
            self.assertIn(ax, j.RUBRIC)
        self.assertNotEqual(j.JUDGE_MODEL, j.SYSTEM_UNDER_TEST)
        self.assertIn("self-preference", j.SELF_PREFERENCE_CAVEAT)


class RunTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name)
        src = self.d / "runs" / "B" / "run-1"
        src.mkdir(parents=True)
        rows = [row(f"{i:02d}") for i in range(25)] + [row("ff", outcome="matched", clause="P-7"),
                                                       row("ee", clause="P-3", explanation="no clause here")]
        (src / "predictions.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        self.items = j.build_items(j.default_sources(self.d / "runs"))
        self.out = self.d / "judge"

    def tearDown(self):
        self.tmp.cleanup()

    def test_items_carry_claim_evidence_and_arm_but_never_truth(self):
        self.assertEqual(len(self.items), 26)  # the matched row is not an exception
        it = self.items[0]
        self.assertEqual(it["arm"], "B")
        self.assertIn("clause_text", it["evidence"])
        self.assertNotIn("truth", json.dumps(it).lower())

    def test_mock_run_is_resumable_and_reports_with_the_caveat(self):
        c = j.MockJudgeClient()
        rep = j.run_judge(self.items, c, c.MODEL, self.out)
        self.assertEqual((rep["n_judged"], rep["n_failed"], c.calls), (26, 0, 26))
        self.assertEqual(rep["axes"]["clause"]["distribution"]["1"], 1)  # the row that names no clause
        again = j.MockJudgeClient()
        j.run_judge(self.items, again, again.MODEL, self.out)
        self.assertEqual(again.calls, 0)
        self.assertIn("self-preference", (self.out / "judge_report.md").read_text())

    def test_api_failure_is_recorded_with_the_key_masked(self):
        rep = j.run_judge(self.items[:2], Raising(), "m", self.out)
        self.assertEqual((rep["n_judged"], rep["n_failed"]), (0, 2))
        text = (self.out / "judgments.jsonl").read_text()
        self.assertIn("401 bad key", text)
        self.assertNotIn("sk-abcdef", text)

    def test_blinded_sample_then_agreement(self):
        j.run_judge(self.items, j.MockJudgeClient(), j.MockJudgeClient.MODEL, self.out)
        sheet = j.write_sample(self.out, n=20)
        first = sheet.read_text()
        self.assertEqual(j.write_sample(self.out, n=20).read_text(), first)  # seeded
        with sheet.open() as f:
            rows = list(csv.DictReader(f))
        self.assertEqual(len(rows), 20)
        self.assertEqual(tuple(rows[0]), j.SHEET_FIELDS)  # no judge scores, no arm
        self.assertNotIn("offline mock", first)
        key = json.loads((self.out / "hand_labels_key.json").read_text())["key"]
        judged = {json.loads(l)["item_id"]: json.loads(l)["scores"]
                  for l in (self.out / "judgments.jsonl").read_text().splitlines()}
        for r in rows:  # a labeller who agrees with the judge on every item
            s = judged[key[r["label_id"]]]
            r.update(evidence_score=s["evidence"], clause_score=s["clause"], faithful_score=s["faithful"])
        with sheet.open("w", newline="") as f:
            w = csv.DictWriter(f, fieldnames=j.SHEET_FIELDS)
            w.writeheader()
            w.writerows(rows)
        ag = j.compute_agreement(self.out)
        self.assertEqual((ag["n"], ag["raw_agreement"]), (20, 1.0))
        self.assertIn("Cohen's kappa", (self.out / "judge_report.md").read_text())

    def test_cli_mock_run(self):
        with redirect_stdout(io.StringIO()) as out, unittest.mock.patch("sys.stderr", io.StringIO()):
            code = j.main(["run", "--mock", "--runs-dir", str(self.d / "runs"), "--out-dir", str(self.out)])
        self.assertEqual(code, 0)
        self.assertIn("MOCK JUDGE", out.getvalue())



if __name__ == "__main__":
    unittest.main()
