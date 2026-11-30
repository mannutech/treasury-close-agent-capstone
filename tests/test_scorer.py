"""Tests for eval/scorer.py.

Authored from PROBLEM_STATEMENT.md sections 3.5 and 9 and DECISIONS.md section 5
alone, before any approach exists. Every fixture below is built by hand. Nothing
here reads data/ or backbone/, touches the network, or calls a model.

Run from the repo root:  python -m unittest tests.test_scorer -v
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path

from eval import scorer
from eval.scorer import PredictionSchemaError, TruthSchemaError

USDC = 10**6
LIMIT_RAW = 10_000 * USDC  # P-8: entries ABOVE 10,000 USDC need approval

DEBIT = "accounts_payable"
CREDIT = "treasury_usdc"

# PROBLEM_STATEMENT s3.2: the structured invoice record. Typed out by hand from
# the spec, not imported from the scorer, so a typo in either one shows up.
INVOICE_FIELDS = (
    "invoice_id", "vendor_id", "vendor_name", "vendor_address", "vendor_email",
    "issue_date", "due_date", "amount", "currency", "chain", "pay_to_address",
    "line_items",
)

CLAUSE = {
    "matched": "P-7",
    "partial": "P-2",
    "duplicate": "P-4",
    "overpayment": "P-3",
    "chain_mismatch": "P-5",
    "missing_invoice": "P-6",
}


def ratio(num: int, den: int) -> float:
    return float(Fraction(num, den))


def pid(n: int) -> str:
    return f"0xtx{n:02d}:0"


def tx(n: int) -> str:
    return f"0xtx{n:02d}"


def entry(amount: int = 100 * USDC, debit: str = DEBIT, credit: str = CREDIT,
          currency: str = "USDC") -> dict:
    return {
        "debit_account": debit,
        "credit_account": credit,
        "amount_raw": amount,
        "currency": currency,
    }


def truth(n: int, invoice: str | None, outcome: str, *, abstain: bool = False,
          amount: int = 100 * USDC, clause: str | None = None) -> dict:
    return {
        "payment_id": pid(n),
        "invoice_id": invoice,
        "outcome": outcome,
        "is_abstain_case": abstain,
        "expected_entry": entry(amount),
        "requires_approval": outcome != "matched",
        "policy_clause": clause or CLAUSE[outcome],
        "seed_note": f"hand-built fixture {n}",
    }


def perfect(t: dict) -> dict:
    """A fully correct decided prediction for truth record t."""
    return {
        "payment_id": t["payment_id"],
        "invoice_id": t["invoice_id"],
        "outcome": t["outcome"],
        "abstained": False,
        "cited_tx_hashes": [t["payment_id"].rsplit(":", 1)[0]],
        "cited_clause": t["policy_clause"],
        # No invoice on file (missing_invoice) means there is no field to cite.
        "cited_invoice_fields": [] if t["invoice_id"] is None else ["amount", "pay_to_address"],
        "entry": copy.deepcopy(t["expected_entry"]),
        "explanation": "fixture explanation",
    }


def abstention(t: dict) -> dict:
    return {
        "payment_id": t["payment_id"],
        "invoice_id": None,
        "outcome": None,
        "abstained": True,
        "cited_tx_hashes": [],
        "cited_clause": None,
        "cited_invoice_fields": [],
        "entry": None,
        "explanation": "",
    }


def with_(p: dict, **changes) -> dict:
    out = copy.deepcopy(p)
    out.update(changes)
    return out


def overall(result: dict) -> dict:
    return result["description"]["overall"]["metrics"]


def headline(result: dict) -> dict:
    return result["headline"]["metrics"]


# One payment of each of the six classes (tx01..tx06). Used by several tests.
SIX = [
    truth(1, "INV-1", "matched"),
    truth(2, "INV-2", "partial"),
    truth(3, "INV-1", "duplicate"),
    truth(4, "INV-4", "overpayment"),
    truth(5, "INV-5", "chain_mismatch"),
    truth(6, None, "missing_invoice"),
]


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.t = [truth(1, "INV-1", "matched")]

    def test_float_amount_is_rejected(self):
        p = perfect(self.t[0])
        p["entry"]["amount_raw"] = 100.0 * USDC
        with self.assertRaisesRegex(PredictionSchemaError, "amount_raw"):
            scorer.score_run(self.t, [p])

    def test_bool_amount_is_rejected(self):
        p = perfect(self.t[0])
        p["entry"]["amount_raw"] = True
        with self.assertRaisesRegex(PredictionSchemaError, "amount_raw"):
            scorer.score_run(self.t, [p])

    def test_unknown_outcome_is_rejected(self):
        p = with_(perfect(self.t[0]), outcome="wrong_chain")
        with self.assertRaisesRegex(PredictionSchemaError, "outcome"):
            scorer.score_run(self.t, [p])

    def test_missing_required_field_is_rejected(self):
        p = perfect(self.t[0])
        del p["cited_clause"]
        with self.assertRaisesRegex(PredictionSchemaError, "cited_clause"):
            scorer.score_run(self.t, [p])

    def test_missing_cited_invoice_fields_is_rejected(self):
        p = perfect(self.t[0])
        del p["cited_invoice_fields"]
        with self.assertRaisesRegex(PredictionSchemaError, "cited_invoice_fields"):
            scorer.score_run(self.t, [p])

    def test_cited_invoice_fields_must_be_a_list_of_strings(self):
        for bad in ("amount", None, ["amount", 3], [None]):
            with self.subTest(value=bad):
                p = with_(perfect(self.t[0]), cited_invoice_fields=bad)
                with self.assertRaisesRegex(PredictionSchemaError, "cited_invoice_fields"):
                    scorer.score_run(self.t, [p])

    def test_abstained_row_may_not_also_carry_a_decision(self):
        for field, value in (("invoice_id", "INV-1"), ("outcome", "matched"),
                             ("entry", entry())):
            with self.subTest(field=field):
                p = with_(abstention(self.t[0]), **{field: value})
                with self.assertRaisesRegex(PredictionSchemaError, "abstained"):
                    scorer.score_run(self.t, [p])

    def test_decided_row_needs_an_outcome(self):
        p = with_(perfect(self.t[0]), outcome=None)
        with self.assertRaisesRegex(PredictionSchemaError, "outcome"):
            scorer.score_run(self.t, [p])

    def test_duplicate_payment_id_in_predictions_is_rejected(self):
        p = perfect(self.t[0])
        with self.assertRaisesRegex(PredictionSchemaError, "duplicate"):
            scorer.score_run(self.t, [p, copy.deepcopy(p)])

    def test_truth_with_unknown_outcome_is_rejected(self):
        bad = copy.deepcopy(self.t)
        bad[0]["outcome"] = "wrong_chain"
        with self.assertRaisesRegex(TruthSchemaError, "outcome"):
            scorer.score_run(bad, [])

    def test_truth_with_duplicate_payment_id_is_rejected(self):
        with self.assertRaisesRegex(TruthSchemaError, "duplicate"):
            scorer.score_run(self.t + copy.deepcopy(self.t), [])

    def test_truth_missing_abstain_flag_is_rejected(self):
        bad = copy.deepcopy(self.t)
        del bad[0]["is_abstain_case"]
        with self.assertRaisesRegex(TruthSchemaError, "is_abstain_case"):
            scorer.score_run(bad, [])

    def test_load_predictions_reports_the_bad_line_number(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "p.jsonl"
            good = json.dumps(perfect(self.t[0]))
            path.write_text(good + "\n\n{not json}\n")
            with self.assertRaisesRegex(PredictionSchemaError, "line 3"):
                scorer.load_predictions(path)

    def test_load_truth_requires_a_list(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "truth.json"
            path.write_text(json.dumps({"payments": self.t}))
            with self.assertRaisesRegex(TruthSchemaError, "list"):
                scorer.load_truth(path)


class ExactLinkTests(unittest.TestCase):
    def link(self, truths, preds):
        return overall(scorer.score_run(truths, preds))["exact_link"]

    def test_correct_invoice_link_counts(self):
        t = [truth(1, "INV-1", "matched")]
        got = self.link(t, [perfect(t[0])])
        self.assertEqual((got["correct"], got["total"], got["accuracy"]), (1, 1, 1.0))

    def test_wrong_invoice_does_not_count(self):
        t = [truth(1, "INV-1", "matched")]
        got = self.link(t, [with_(perfect(t[0]), invoice_id="INV-9")])
        self.assertEqual(got["correct"], 0)

    def test_correct_null_counts_as_correct(self):
        t = [truth(6, None, "missing_invoice")]
        got = self.link(t, [perfect(t[0])])
        self.assertEqual((got["correct"], got["accuracy"]), (1, 1.0))

    def test_null_where_an_invoice_exists_is_wrong(self):
        t = [truth(1, "INV-1", "matched")]
        got = self.link(t, [with_(perfect(t[0]), invoice_id=None)])
        self.assertEqual(got["correct"], 0)

    def test_invoice_where_truth_is_null_is_wrong(self):
        t = [truth(6, None, "missing_invoice")]
        got = self.link(t, [with_(perfect(t[0]), invoice_id="INV-1")])
        self.assertEqual(got["correct"], 0)

    def test_abstaining_is_never_a_correct_link_even_when_truth_is_null(self):
        # An abstained row carries invoice_id null. That must not be mistaken
        # for a correct `null` prediction on a missing_invoice payment.
        t = [truth(6, None, "missing_invoice")]
        got = self.link(t, [abstention(t[0])])
        self.assertEqual(got["correct"], 0)
        self.assertEqual(got["total"], 1)

    def test_accuracy_on_decided_excludes_abstentions(self):
        t = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched")]
        got = self.link(t, [perfect(t[0]), abstention(t[1])])
        self.assertEqual(got["accuracy"], 0.5)
        self.assertEqual(got["accuracy_on_decided"], 1.0)

    def test_right_class_wrong_invoice_is_scored_separately(self):
        # DECISIONS s5: right class + wrong invoice = correct for classification,
        # wrong for linking. No partial credit mixed between the two.
        t = [truth(1, "INV-1", "matched")]
        r = scorer.score_run(t, [with_(perfect(t[0]), invoice_id="INV-9")])
        m = overall(r)
        self.assertEqual(m["exact_link"]["correct"], 0)
        self.assertEqual(m["classification"]["per_class"]["matched"]["tp"], 1)


class ClassificationTests(unittest.TestCase):
    def classify(self, truths, preds):
        return overall(scorer.score_run(truths, preds))["classification"]

    def test_every_class_perfect_gives_f1_one_and_macro_one(self):
        got = self.classify(SIX, [perfect(t) for t in SIX])
        for cls in scorer.CLASSES:
            with self.subTest(cls=cls):
                row = got["per_class"][cls]
                self.assertEqual((row["precision"], row["recall"], row["f1"]),
                                 (1.0, 1.0, 1.0))
                self.assertEqual(row["support"], 1)
        self.assertEqual(got["macro_f1"], 1.0)
        self.assertEqual(got["macro_f1_classes_counted"], 6)

    def test_confusion_hand_computed(self):
        # partial (tx02) is predicted as matched; everything else is right.
        preds = [perfect(t) for t in SIX]
        preds[1] = with_(preds[1], outcome="matched", cited_clause="P-7")
        got = self.classify(SIX, preds)
        m = got["per_class"]["matched"]
        self.assertEqual((m["tp"], m["predicted"], m["support"]), (1, 2, 1))
        self.assertEqual(m["precision"], 0.5)
        self.assertEqual(m["recall"], 1.0)
        self.assertEqual(m["f1"], ratio(2, 3))
        p = got["per_class"]["partial"]
        self.assertIsNone(p["precision"])  # nothing was predicted partial
        self.assertEqual(p["recall"], 0.0)
        self.assertEqual(p["f1"], 0.0)
        # (2/3 + 0 + 1 + 1 + 1 + 1) / 6 = 7/9
        self.assertEqual(got["macro_f1"], ratio(7, 9))
        self.assertEqual(got["macro_f1_classes_counted"], 6)

    def test_abstention_lowers_recall_but_not_precision(self):
        t = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched")]
        got = self.classify(t, [perfect(t[0]), abstention(t[1])])
        m = got["per_class"]["matched"]
        self.assertEqual(m["precision"], 1.0)
        self.assertEqual(m["recall"], 0.5)
        self.assertEqual(m["f1"], ratio(2, 3))

    def test_class_absent_from_truth_and_predictions_is_not_averaged_in(self):
        t = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched")]
        got = self.classify(t, [perfect(t[0]), abstention(t[1])])
        self.assertIsNone(got["per_class"]["partial"]["f1"])
        self.assertEqual(got["macro_f1_classes_counted"], 1)
        self.assertEqual(got["macro_f1"], ratio(2, 3))

    def test_class_predicted_but_never_true_counts_as_zero_in_macro(self):
        t = [truth(1, "INV-1", "matched")]
        got = self.classify(t, [with_(perfect(t[0]), outcome="partial")])
        self.assertEqual(got["per_class"]["partial"]["precision"], 0.0)
        self.assertIsNone(got["per_class"]["partial"]["recall"])
        self.assertEqual(got["per_class"]["partial"]["f1"], 0.0)
        self.assertEqual(got["per_class"]["matched"]["f1"], 0.0)
        self.assertEqual(got["macro_f1"], 0.0)
        self.assertEqual(got["macro_f1_classes_counted"], 2)

    def test_no_macro_when_nothing_is_evaluable(self):
        got = self.classify([], [])
        self.assertIsNone(got["macro_f1"])
        self.assertEqual(got["macro_f1_classes_counted"], 0)


class CoverageTests(unittest.TestCase):
    def test_coverage_and_abstention_are_reported_apart_from_accuracy(self):
        t = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched"),
             truth(3, "INV-3", "matched"), truth(4, "INV-4", "matched")]
        preds = [perfect(t[0]), perfect(t[1]), abstention(t[2])]  # tx04 has no row
        r = scorer.score_run(t, preds)
        cov = overall(r)["coverage"]
        self.assertEqual((cov["decided"], cov["abstained"], cov["missing"]), (2, 1, 1))
        self.assertEqual(cov["coverage_rate"], 0.5)
        self.assertEqual(cov["abstention_rate"], 0.25)
        self.assertEqual(cov["missing_rate"], 0.25)
        self.assertEqual(r["integrity"]["missing_prediction_rows"], [pid(4)])

    def test_missing_row_is_scored_as_not_decided_and_not_correct(self):
        t = [truth(1, "INV-1", "matched")]
        m = overall(scorer.score_run(t, []))
        self.assertEqual(m["exact_link"]["correct"], 0)
        self.assertEqual(m["classification"]["per_class"]["matched"]["recall"], 0.0)

    def test_unknown_payment_ids_are_reported_not_scored(self):
        t = [truth(1, "INV-1", "matched")]
        ghost = perfect(truth(9, "INV-9", "matched"))
        r = scorer.score_run(t, [perfect(t[0]), ghost])
        self.assertEqual(r["integrity"]["unknown_payment_ids"], [pid(9)])
        self.assertEqual(overall(r)["coverage"]["decided"], 1)


class SliceTests(unittest.TestCase):
    """The claim is measured on the abstain slice. Overall is description."""

    def world(self):
        t = [
            truth(1, "INV-1", "matched"),                     # easy, rules decide
            truth(2, "INV-2", "matched"),                     # easy
            truth(3, "INV-3", "partial", abstain=True),       # ambiguous
        ]
        preds = [perfect(t[0]), perfect(t[1]), abstention(t[2])]
        return t, preds

    def test_headline_is_the_abstain_slice_and_says_so(self):
        t, preds = self.world()
        r = scorer.score_run(t, preds)
        self.assertEqual(r["headline"]["slice"], "abstain_cases")
        self.assertEqual(r["headline"]["n"], 1)
        self.assertIn("abstain", r["headline"]["note"].lower())
        self.assertIn("description", r["description"]["note"].lower())

    def test_headline_and_overall_disagree_when_the_easy_cases_inflate_overall(self):
        t, preds = self.world()
        r = scorer.score_run(t, preds)
        self.assertEqual(headline(r)["exact_link"]["accuracy"], 0.0)
        self.assertEqual(overall(r)["exact_link"]["accuracy"], ratio(2, 3))
        non_abstain = r["description"]["non_abstain_cases"]
        self.assertEqual(non_abstain["n"], 2)
        self.assertEqual(non_abstain["metrics"]["exact_link"]["accuracy"], 1.0)

    def test_wrong_entry_in_a_non_abstain_case_does_not_touch_the_headline(self):
        t = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "partial", abstain=True)]
        bad = perfect(t[0])
        bad["entry"]["amount_raw"] += 1
        r = scorer.score_run(t, [bad, perfect(t[1])])
        self.assertEqual(headline(r)["wrong_entry"]["drafted"], 1)
        self.assertEqual(headline(r)["wrong_entry"]["wrong"], 0)
        self.assertEqual(overall(r)["wrong_entry"]["wrong"], 1)

    def test_slice_with_no_cases_yields_undefined_not_zero(self):
        t = [truth(1, "INV-1", "matched")]
        r = scorer.score_run(t, [perfect(t[0])])
        self.assertEqual(r["headline"]["n"], 0)
        self.assertIsNone(headline(r)["exact_link"]["accuracy"])


class WrongEntryTests(unittest.TestCase):
    def wrong(self, t, p):
        return overall(scorer.score_run([t], [p]))["wrong_entry"]

    def test_correct_entry_is_not_wrong(self):
        t = truth(1, "INV-1", "matched")
        got = self.wrong(t, perfect(t))
        self.assertEqual((got["drafted"], got["wrong"], got["wrong_entry_rate"]),
                         (1, 0, 0.0))

    def test_each_wrong_field_makes_the_entry_wrong(self):
        t = truth(1, "INV-1", "matched")
        cases = {
            "amount": {"amount_raw": 100 * USDC + 1},
            "debit": {"debit_account": "suspense"},
            "credit": {"credit_account": "suspense"},
            "currency": {"currency": "USDT"},
        }
        for name, change in cases.items():
            with self.subTest(field=name):
                p = perfect(t)
                p["entry"].update(change)
                self.assertEqual(self.wrong(t, p)["wrong"], 1)

    def test_rate_is_over_all_drafts(self):
        ts = [truth(n, f"INV-{n}", "matched") for n in range(1, 5)]
        preds = [perfect(x) for x in ts]
        preds[0]["entry"]["amount_raw"] += 1
        got = overall(scorer.score_run(ts, preds))["wrong_entry"]
        self.assertEqual((got["drafted"], got["wrong"]), (4, 1))
        self.assertEqual(got["wrong_entry_rate"], 0.25)

    def test_abstention_and_no_entry_are_not_drafts(self):
        ts = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched")]
        preds = [abstention(ts[0]), with_(perfect(ts[1]), entry=None)]
        got = overall(scorer.score_run(ts, preds))["wrong_entry"]
        self.assertEqual(got["drafted"], 0)

    def test_no_drafts_gives_undefined_rate_not_a_flattering_zero(self):
        t = truth(1, "INV-1", "matched")
        got = self.wrong(t, abstention(t))
        self.assertIsNone(got["wrong_entry_rate"])
        self.assertIsNone(got["unflagged_wrong_entry_rate"])

    def test_wrong_entry_on_a_predicted_clean_match_is_unflagged(self):
        t = truth(1, "INV-1", "partial")
        p = perfect(t)
        p["outcome"] = "matched"  # model calls it clean, so no approval routing
        p["entry"]["amount_raw"] = 100 * USDC + 5
        got = self.wrong(t, p)
        self.assertEqual((got["wrong"], got["unflagged_wrong"]), (1, 1))
        self.assertEqual(got["unflagged_wrong_entry_rate"], 1.0)

    def test_wrong_entry_on_a_predicted_exception_is_flagged(self):
        t = truth(1, "INV-1", "partial")
        p = perfect(t)
        p["entry"]["amount_raw"] = 100 * USDC + 5  # still predicted `partial`
        got = self.wrong(t, p)
        self.assertEqual((got["wrong"], got["unflagged_wrong"]), (1, 0))

    def test_entry_above_the_limit_is_flagged_even_if_predicted_matched(self):
        t = truth(1, "INV-1", "matched", amount=LIMIT_RAW + 1)
        p = perfect(t)
        p["entry"]["debit_account"] = "suspense"
        got = self.wrong(t, p)
        self.assertEqual((got["wrong"], got["unflagged_wrong"]), (1, 0))

    def test_entry_exactly_at_the_limit_is_not_flagged(self):
        t = truth(1, "INV-1", "matched", amount=LIMIT_RAW)
        p = perfect(t)
        p["entry"]["debit_account"] = "suspense"
        got = self.wrong(t, p)
        self.assertEqual((got["wrong"], got["unflagged_wrong"]), (1, 1))


class EvidenceValidityTests(unittest.TestCase):
    def ev(self, truths, preds):
        return overall(scorer.score_run(truths, preds))["evidence_validity"]

    def test_valid_when_own_tx_and_applied_clause_are_cited(self):
        t = [truth(1, "INV-1", "matched")]
        got = self.ev(t, [perfect(t[0])])
        self.assertEqual((got["claims"], got["valid"], got["valid_rate"]), (1, 1, 1.0))

    def test_invented_tx_hash_is_invalid(self):
        t = [truth(1, "INV-1", "matched")]
        p = with_(perfect(t[0]), cited_tx_hashes=[tx(1), "0xdoesnotexist"])
        self.assertEqual(self.ev(t, [p])["valid"], 0)

    def test_citing_a_real_but_different_tx_is_invalid(self):
        ts = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched")]
        p = with_(perfect(ts[0]), cited_tx_hashes=[tx(2)])
        got = self.ev(ts, [p, perfect(ts[1])])
        self.assertEqual(got["valid"], 1)

    def test_a_duplicate_may_also_cite_the_original_payment(self):
        ts = [truth(1, "INV-1", "matched"), truth(3, "INV-1", "duplicate")]
        p = with_(perfect(ts[1]), cited_tx_hashes=[tx(3), tx(1)])
        got = self.ev(ts, [perfect(ts[0]), p])
        self.assertEqual(got["valid"], 2)

    def test_empty_citation_list_is_invalid(self):
        t = [truth(1, "INV-1", "matched")]
        self.assertEqual(self.ev(t, [with_(perfect(t[0]), cited_tx_hashes=[])])["valid"], 0)

    def test_hash_comparison_ignores_hex_case(self):
        t = [truth(1, "INV-1", "matched")]
        p = with_(perfect(t[0]), cited_tx_hashes=["0xTX01"])
        self.assertEqual(self.ev(t, [p])["valid"], 1)

    def test_wrong_clause_is_invalid(self):
        t = [truth(1, "INV-1", "partial")]
        p = with_(perfect(t[0]), cited_clause="P-3")
        got = self.ev(t, [p])
        self.assertEqual(got["valid"], 0)
        self.assertEqual(got["clause_valid"], 0)
        self.assertEqual(got["tx_valid"], 1)

    def test_null_clause_is_invalid(self):
        t = [truth(1, "INV-1", "matched")]
        self.assertEqual(self.ev(t, [with_(perfect(t[0]), cited_clause=None)])["valid"], 0)

    def test_clause_is_judged_against_the_rule_engine_not_the_models_own_outcome(self):
        # The model calls a partial payment `matched` and cites P-7, which is
        # internally consistent but is not the clause the rules apply (P-2).
        t = [truth(1, "INV-1", "partial")]
        p = with_(perfect(t[0]), outcome="matched", cited_clause="P-7")
        self.assertEqual(self.ev(t, [p])["valid"], 0)

    def test_abstained_rows_make_no_claim(self):
        ts = [truth(1, "INV-1", "matched"), truth(2, "INV-2", "matched")]
        got = self.ev(ts, [perfect(ts[0]), abstention(ts[1])])
        self.assertEqual((got["claims"], got["valid_rate"]), (1, 1.0))

    def test_rate_mixes_tx_and_clause_failures(self):
        ts = [truth(n, f"INV-{n}", "matched") for n in range(1, 5)]
        preds = [
            perfect(ts[0]),
            with_(perfect(ts[1]), cited_tx_hashes=["0xghost"]),
            with_(perfect(ts[2]), cited_clause="P-1"),
            perfect(ts[3]),
        ]
        got = self.ev(ts, preds)
        self.assertEqual((got["claims"], got["valid"]), (4, 2))
        self.assertEqual(got["valid_rate"], 0.5)
        self.assertEqual(got["tx_valid"], 3)
        self.assertEqual(got["clause_valid"], 3)
        self.assertEqual(got["invoice_field_valid"], 4)

    def test_no_claims_gives_undefined_rate(self):
        t = [truth(1, "INV-1", "matched")]
        self.assertIsNone(self.ev(t, [abstention(t[0])])["valid_rate"])

    # ---- third leg: cited invoice fields (DECISIONS s5) ----

    def test_linked_claim_with_no_invoice_field_is_invalid(self):
        t = [truth(1, "INV-1", "matched")]
        got = self.ev(t, [with_(perfect(t[0]), cited_invoice_fields=[])])
        self.assertEqual(got["valid"], 0)
        self.assertEqual(got["invoice_field_valid"], 0)
        self.assertEqual((got["tx_valid"], got["clause_valid"]), (1, 1))

    def test_every_spec_invoice_field_is_a_valid_citation(self):
        t = [truth(1, "INV-1", "matched")]
        for name in INVOICE_FIELDS:
            with self.subTest(field=name):
                p = with_(perfect(t[0]), cited_invoice_fields=[name])
                self.assertEqual(self.ev(t, [p])["valid"], 1)

    def test_a_field_the_invoice_does_not_have_is_invalid(self):
        # An ERC-20 log has no memo, and neither does the invoice record.
        t = [truth(1, "INV-1", "matched")]
        for bad in (["memo"], ["amount", "memo"], ["Amount"], ["line_items[0]"]):
            with self.subTest(fields=bad):
                got = self.ev(t, [with_(perfect(t[0]), cited_invoice_fields=bad)])
                self.assertEqual((got["valid"], got["invoice_field_valid"]), (0, 0))

    def test_no_invoice_claim_is_valid_with_no_invoice_field(self):
        t = [truth(6, None, "missing_invoice")]
        got = self.ev(t, [perfect(t[0])])
        self.assertEqual((got["valid"], got["invoice_field_valid"]), (1, 1))

    def test_no_invoice_claim_citing_invoice_fields_is_invalid(self):
        # Fields of an invoice the prediction says does not exist.
        t = [truth(6, None, "missing_invoice")]
        p = with_(perfect(t[0]), cited_invoice_fields=["amount"])
        self.assertEqual(self.ev(t, [p])["invoice_field_valid"], 0)

    def test_invoice_leg_follows_the_predicted_link_not_the_truth(self):
        # Wrong link (null for a real invoice) is punished under exact link; here
        # the citation is judged against the claim the prediction actually made.
        t = [truth(1, "INV-1", "matched")]
        p = with_(perfect(t[0]), invoice_id=None, cited_invoice_fields=[])
        self.assertEqual(self.ev(t, [p])["invoice_field_valid"], 1)

    def test_rate_needs_all_three_legs(self):
        ts = [truth(n, f"INV-{n}", "matched") for n in range(1, 4)]
        preds = [
            perfect(ts[0]),
            with_(perfect(ts[1]), cited_invoice_fields=["memo"]),
            perfect(ts[2]),
        ]
        got = self.ev(ts, preds)
        self.assertEqual((got["valid"], got["tx_valid"], got["clause_valid"],
                          got["invoice_field_valid"]), (2, 3, 3, 2))

    def test_field_values_are_declared_not_scored(self):
        # The scorer has truth.json only, never the invoice records, so it can
        # check the field name but not that the cited value supports the claim.
        t = [truth(1, "INV-1", "matched")]
        r = scorer.score_run(t, [perfect(t[0])])
        text = " ".join(r["not_scored"]).lower()
        self.assertIn("invoice field", text)
        self.assertIn("value", text)


class MultiRunTests(unittest.TestCase):
    def runs(self, wrong_counts):
        """Four abstain-slice matched payments; run i gets wrong_counts[i] wrong links."""
        ts = [truth(n, f"INV-{n}", "matched", abstain=True) for n in range(1, 5)]
        out = []
        for k in wrong_counts:
            preds = [perfect(x) for x in ts]
            for i in range(k):
                preds[i]["invoice_id"] = "INV-X"
            out.append(scorer.score_run(ts, preds))
        return out

    def acc(self, agg):
        return agg["headline"]["metrics"]["exact_link"]["accuracy"]

    def test_median_and_range_over_three_runs(self):
        agg = scorer.aggregate_runs(self.runs([0, 1, 2]))  # 1.0, 0.75, 0.5
        stat = self.acc(agg)
        self.assertEqual((stat["median"], stat["min"], stat["max"]), (0.75, 0.5, 1.0))
        self.assertEqual(stat["n_defined"], 3)

    def test_median_is_not_the_mean(self):
        # 1.0, 1.0, 0.5: median 1.0, mean 0.8333... An outlier run must not drag it.
        stat = self.acc(scorer.aggregate_runs(self.runs([0, 0, 2])))
        self.assertEqual((stat["median"], stat["min"], stat["max"]), (1.0, 0.5, 1.0))

    def test_median_of_an_even_number_of_runs(self):
        agg = scorer.aggregate_runs(self.runs([0, 2]))  # 1.0, 0.5
        self.assertEqual(self.acc(agg)["median"], 0.75)

    def test_undefined_values_are_skipped_and_counted(self):
        ts = [truth(1, "INV-1", "matched", abstain=True)]
        drafted = scorer.score_run(ts, [perfect(ts[0])])
        undrafted = scorer.score_run(ts, [with_(perfect(ts[0]), entry=None)])
        agg = scorer.aggregate_runs([drafted, undrafted])
        stat = agg["headline"]["metrics"]["wrong_entry"]["wrong_entry_rate"]
        self.assertEqual((stat["median"], stat["n_defined"]), (0.0, 1))

    def test_all_undefined_stays_undefined(self):
        ts = [truth(1, "INV-1", "matched", abstain=True)]
        r = scorer.score_run(ts, [abstention(ts[0])])
        stat = scorer.aggregate_runs([r, r])["headline"]["metrics"]["wrong_entry"][
            "wrong_entry_rate"]
        self.assertEqual((stat["median"], stat["min"], stat["max"], stat["n_defined"]),
                         (None, None, None, 0))

    def test_aggregate_covers_per_class_leaves(self):
        agg = scorer.aggregate_runs(self.runs([0, 1, 2]))
        f1 = agg["headline"]["metrics"]["classification"]["per_class"]["matched"]["f1"]
        self.assertEqual(set(f1), {"median", "min", "max", "n_defined"})

    def test_empty_run_list_is_an_error(self):
        with self.assertRaises(ValueError):
            scorer.aggregate_runs([])

    def test_score_runs_wraps_runs_and_aggregate_and_flags_single_run(self):
        ts = [truth(1, "INV-1", "matched", abstain=True)]
        one = scorer.score_runs(ts, [[perfect(ts[0])]], approach="A")
        self.assertTrue(one["single_run"])
        self.assertEqual(one["n_runs"], 1)
        self.assertEqual(one["approach"], "A")
        three = scorer.score_runs(ts, [[perfect(ts[0])]] * 3, approach="A")
        self.assertFalse(three["single_run"])
        self.assertEqual(len(three["runs"]), 3)

    def test_result_is_json_serialisable(self):
        ts = [truth(1, "INV-1", "matched", abstain=True)]
        res = scorer.score_runs(ts, [[perfect(ts[0])]] * 2, approach="A")
        json.dumps(res)


class DeterminismTests(unittest.TestCase):
    def test_same_input_same_bytes_and_row_order_does_not_matter(self):
        preds = [perfect(t) for t in SIX]
        a = scorer.score_runs(SIX, [preds], approach="A")
        b = scorer.score_runs(SIX, [list(reversed(preds))], approach="A")
        dump = lambda r: json.dumps(r, sort_keys=True)  # noqa: E731
        self.assertEqual(dump(a), dump(b))
        self.assertEqual(dump(a), dump(scorer.score_runs(SIX, [preds], approach="A")))


class SummaryTests(unittest.TestCase):
    def result(self, n_runs):
        ts = [truth(1, "INV-1", "matched"),
              truth(2, "INV-2", "partial", abstain=True)]
        preds = [perfect(ts[0]), abstention(ts[1])]
        return scorer.score_runs(ts, [preds] * n_runs, approach="A")

    def test_headline_block_comes_first_and_is_labelled_abstain_slice(self):
        text = scorer.format_summary(self.result(3))
        head = text.index("HEADLINE")
        desc = text.index("DESCRIPTIVE")
        self.assertLess(head, desc)
        self.assertIn("abstain slice", text[head:desc].lower())
        self.assertIn("not the claim", text[desc:].lower())

    def test_multi_run_summary_shows_median_and_range(self):
        text = scorer.format_summary(self.result(3))
        self.assertIn("median of 3 runs", text)
        self.assertIn("min", text.lower())

    def test_single_run_is_loudly_marked_not_reportable(self):
        text = scorer.format_summary(self.result(1))
        self.assertIn("SINGLE RUN", text)

    def test_summary_lists_all_six_classes(self):
        text = scorer.format_summary(self.result(2))
        for cls in scorer.CLASSES:
            self.assertIn(cls, text)


class CliTests(unittest.TestCase):
    def test_cli_scores_two_runs_writes_json_and_prints_table(self):
        ts = [truth(1, "INV-1", "matched", abstain=True)]
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "truth.json").write_text(json.dumps(ts))
            for i in (1, 2):
                (d / f"run{i}.jsonl").write_text(json.dumps(perfect(ts[0])) + "\n")
            out = d / "result.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = scorer.main([
                    "--truth", str(d / "truth.json"),
                    "--predictions", str(d / "run1.jsonl"), str(d / "run2.jsonl"),
                    "--approach", "A",
                    "--out", str(out),
                ])
            self.assertEqual(code, 0)
            result = json.loads(out.read_text())
            self.assertEqual(result["n_runs"], 2)
            self.assertIn("HEADLINE", buf.getvalue())

    def test_cli_exits_nonzero_on_a_schema_error(self):
        ts = [truth(1, "INV-1", "matched")]
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "truth.json").write_text(json.dumps(ts))
            (d / "run.jsonl").write_text("{not json}\n")
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                code = scorer.main([
                    "--truth", str(d / "truth.json"),
                    "--predictions", str(d / "run.jsonl"),
                    "--out", str(d / "result.json"),
                ])
            self.assertNotEqual(code, 0)
            self.assertIn("line 1", err.getvalue())


if __name__ == "__main__":
    unittest.main()
