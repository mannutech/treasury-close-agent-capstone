"""Backbone A against hand-built fixtures. No generated data, no network, no model.

Run: .venv/bin/python -m unittest tests.test_backbone -v
"""

from __future__ import annotations

import ast
import json
import random
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from backbone import matcher as M
from backbone.chain import InMemoryChainReader, payment_id
from backbone.journal import format_usdc, render_entry, requires_approval
from backbone.matcher import match
from backbone.predictions import build_rows, dumps_jsonl
from backbone.registry import VendorRegistry, names_near_duplicate
from backbone.run_a import run
from data.schemas import Invoice, LineItem, Transfer, Vendor
from eval import scorer

U = 1_000_000  # 1 USDC in raw units
TREASURY = "0xtreasury"


def ts(day: int, hour: int = 12) -> int:
    return int(datetime(2026, 10, day, hour, tzinfo=timezone.utc).timestamp())


def vendor(vid: str, name: str, *addrs: str) -> Vendor:
    return Vendor(vendor_id=vid, canonical_name=name, payout_addresses=list(addrs))


def invoice(iid: str, vid: str, amount: int, pay_to: str, *, issue: str = "2026-10-01",
            due: str = "2026-10-20", chain: int = 1) -> Invoice:
    return Invoice(
        invoice_id=iid, vendor_id=vid, vendor_name="x", vendor_address="x", vendor_email="x@x.example",
        issue_date=issue, due_date=due, amount=amount, currency="USDC", chain=chain, pay_to_address=pay_to,
        line_items=[LineItem(description="svc", quantity=1, unit_amount_raw=amount, line_total_raw=amount)],
    )


def transfer(tx: str, to: str, amount: int, when: int, *, log_index: int = 0, chain: int = 1,
             sender: str = TREASURY) -> Transfer:
    return Transfer.model_validate({
        "tx_hash": tx, "block_number": when // 12, "timestamp": when, "chain_id": chain, "token": "0xusdc",
        "from": sender, "to": to, "amount_raw": amount, "log_index": log_index,
    })


BASE_VENDORS = [
    vendor("V1", "Acme Widgets", "0xa1"),
    vendor("V2", "Borealis Freight", "0xb1"),
    vendor("V3", "Cobalt Systems", "0xc1", "0xshared"),
    vendor("V4", "Delta Analytics", "0xshared"),
    vendor("V5", "Nimbus Analytics", "0xn1"),
    vendor("V6", "Nimbus Analytics Inc", "0xn2"),
]


def decide(transfers, invoices, vendors=BASE_VENDORS) -> dict[str, M.Decision]:
    return {d.payment_id: d for d in match(transfers, invoices, VendorRegistry(vendors))}


class DecidedCases(unittest.TestCase):
    def test_clean_match_p7(self):
        d = decide([transfer("0x1", "0xa1", 500 * U, ts(5))], [invoice("I1", "V1", 500 * U, "0xa1")])["0x1:0"]
        self.assertFalse(d.abstained)
        self.assertEqual((d.invoice_id, d.outcome, d.clause), ("I1", "matched", "P-7"))

    def test_match_within_tolerance_both_sides(self):
        invs = [invoice("I1", "V1", 500 * U, "0xa1")]
        for amount in (500 * U - U, 500 * U + U):
            d = decide([transfer("0x1", "0xa1", amount, ts(5))], invs)["0x1:0"]
            self.assertEqual(d.outcome, "matched", amount)

    def test_match_above_limit_cites_p8(self):
        d = decide([transfer("0x1", "0xa1", 12_000 * U, ts(5))], [invoice("I1", "V1", 12_000 * U, "0xa1")])["0x1:0"]
        self.assertEqual((d.outcome, d.clause), ("matched", "P-8"))

    def test_exactly_at_limit_is_p7(self):
        d = decide([transfer("0x1", "0xa1", 10_000 * U, ts(5))], [invoice("I1", "V1", 10_000 * U, "0xa1")])["0x1:0"]
        self.assertEqual(d.clause, "P-7")

    def test_partial(self):
        d = decide([transfer("0x1", "0xa1", 300 * U, ts(5))], [invoice("I1", "V1", 500 * U, "0xa1")])["0x1:0"]
        self.assertEqual((d.invoice_id, d.outcome, d.clause), ("I1", "partial", "P-2"))

    def test_one_raw_unit_beyond_tolerance_is_partial(self):
        d = decide([transfer("0x1", "0xa1", 500 * U - U - 1, ts(5))], [invoice("I1", "V1", 500 * U, "0xa1")])["0x1:0"]
        self.assertEqual(d.outcome, "partial")

    def test_overpayment(self):
        d = decide([transfer("0x1", "0xa1", 650 * U, ts(5))], [invoice("I1", "V1", 500 * U, "0xa1")])["0x1:0"]
        self.assertEqual((d.invoice_id, d.outcome, d.clause), ("I1", "overpayment", "P-3"))

    def test_chain_mismatch(self):
        d = decide([transfer("0x1", "0xa1", 500 * U, ts(5))], [invoice("I1", "V1", 500 * U, "0xa1", chain=137)])["0x1:0"]
        self.assertEqual((d.invoice_id, d.outcome, d.clause), ("I1", "chain_mismatch", "P-5"))
        self.assertIn("chain", d.cited_invoice_fields)
        self.assertIn("field mismatch only", d.explanation)

    def test_duplicate_within_window(self):
        ds = decide(
            [transfer("0x1", "0xa1", 500 * U, ts(5)), transfer("0x2", "0xa1", 500 * U, ts(9))],
            [invoice("I1", "V1", 500 * U, "0xa1")],
        )
        self.assertEqual(ds["0x1:0"].outcome, "matched")
        dup = ds["0x2:0"]
        self.assertEqual((dup.invoice_id, dup.outcome, dup.clause), ("I1", "duplicate", "P-4"))
        self.assertEqual(dup.cited_tx_hashes, ("0x2", "0x1"))

    def test_duplicate_original_is_earliest_regardless_of_input_order(self):
        ts_ = [transfer("0x2", "0xa1", 500 * U, ts(9)), transfer("0x1", "0xa1", 500 * U, ts(5))]
        ds = decide(ts_, [invoice("I1", "V1", 500 * U, "0xa1")])
        self.assertEqual((ds["0x1:0"].outcome, ds["0x2:0"].outcome), ("matched", "duplicate"))

    def test_missing_invoice_known_vendor(self):
        d = decide([transfer("0x1", "0xb1", 200 * U, ts(5))], [invoice("I1", "V1", 200 * U, "0xa1")])["0x1:0"]
        self.assertEqual((d.invoice_id, d.outcome, d.clause), (None, "missing_invoice", "P-6"))
        self.assertEqual(d.cited_invoice_fields, ())

    def test_payment_before_issue_date_is_outside_window(self):
        d = decide([transfer("0x1", "0xa1", 500 * U, ts(3))], [invoice("I1", "V1", 500 * U, "0xa1", issue="2026-10-04")])["0x1:0"]
        self.assertEqual(d.outcome, "missing_invoice")

    def test_settled_invoice_frees_the_other_for_pass_two(self):
        # I1 is paid exactly; the short payment can only be against I2.
        ds = decide(
            [transfer("0x1", "0xa1", 500 * U, ts(5)), transfer("0x2", "0xa1", 100 * U, ts(6))],
            [invoice("I1", "V1", 500 * U, "0xa1"), invoice("I2", "V1", 900 * U, "0xa1")],
        )
        self.assertEqual((ds["0x2:0"].invoice_id, ds["0x2:0"].outcome), ("I2", "partial"))


class AbstainReasons(unittest.TestCase):
    """One fixture per abstain reason; together they cover M.ABSTAIN_REASONS."""

    seen: set[str] = set()

    def assertAbstains(self, d: M.Decision, reason: str, candidates: tuple[str, ...]):
        self.assertTrue(d.abstained)
        self.assertEqual(d.abstain_reason, reason)
        self.assertEqual(d.candidate_invoice_ids, candidates)
        self.assertIsNone(d.invoice_id)
        self.assertIsNone(d.outcome)
        type(self).seen.add(reason)

    def test_payee_not_in_registry(self):
        d = decide([transfer("0x1", "0xunknown", 500 * U, ts(5))], [invoice("I1", "V1", 500 * U, "0xunknown")])["0x1:0"]
        self.assertAbstains(d, M.PAYEE_NOT_IN_REGISTRY, ("I1",))

    def test_shared_payout_address_even_if_one_invoice_fits(self):
        d = decide([transfer("0x1", "0xshared", 500 * U, ts(5))], [invoice("I1", "V3", 500 * U, "0xshared")])["0x1:0"]
        self.assertAbstains(d, M.SHARED_PAYOUT_ADDRESS, ("I1",))
        self.assertEqual(d.resolved_vendor_ids, ("V3", "V4"))

    def test_near_duplicate_payee(self):
        d = decide(
            [transfer("0x1", "0xn1", 500 * U, ts(5))],
            [invoice("I1", "V5", 500 * U, "0xn1"), invoice("I2", "V6", 500 * U, "0xn2")],
        )["0x1:0"]
        self.assertAbstains(d, M.NEAR_DUPLICATE_PAYEE, ("I1", "I2"))

    def test_near_duplicate_payee_only_sibling_fits(self):
        d = decide([transfer("0x1", "0xn1", 500 * U, ts(5))], [invoice("I2", "V6", 500 * U, "0xn2")])["0x1:0"]
        self.assertAbstains(d, M.NEAR_DUPLICATE_PAYEE, ("I2",))

    def test_multiple_invoice_candidates_never_picks_first(self):
        invs = [invoice("I1", "V1", 500 * U, "0xa1"), invoice("I2", "V1", 500 * U + U // 2, "0xa1")]
        for order in (invs, invs[::-1]):
            d = decide([transfer("0x1", "0xa1", 500 * U, ts(5))], order)["0x1:0"]
            self.assertAbstains(d, M.MULTIPLE_INVOICE_CANDIDATES, ("I1", "I2"))

    def test_multiple_open_invoices(self):
        d = decide(
            [transfer("0x1", "0xa1", 100 * U, ts(5))],
            [invoice("I1", "V1", 500 * U, "0xa1"), invoice("I2", "V1", 800 * U, "0xa1")],
        )["0x1:0"]
        self.assertAbstains(d, M.MULTIPLE_OPEN_INVOICES, ("I1", "I2"))

    def test_competing_payments_for_one_open_invoice(self):
        ds = decide(
            [transfer("0x1", "0xa1", 100 * U, ts(5)), transfer("0x2", "0xa1", 200 * U, ts(6))],
            [invoice("I1", "V1", 500 * U, "0xa1")],
        )
        self.assertAbstains(ds["0x1:0"], M.COMPETING_PAYMENTS, ("I1",))
        self.assertAbstains(ds["0x2:0"], M.COMPETING_PAYMENTS, ("I1",))

    def test_repeat_payment_outside_duplicate_window(self):
        ds = decide(
            [transfer("0x1", "0xa1", 500 * U, ts(5)), transfer("0x2", "0xa1", 500 * U, ts(16))],
            [invoice("I1", "V1", 500 * U, "0xa1", due="2026-10-25")],
        )
        self.assertEqual(ds["0x1:0"].outcome, "matched")
        self.assertAbstains(ds["0x2:0"], M.REPEAT_OUTSIDE_DUPLICATE_WINDOW, ("I1",))

    def test_zz_every_reason_has_a_fixture(self):
        # Runs last (unittest sorts by name within the class).
        self.assertEqual(type(self).seen, set(M.ABSTAIN_REASONS))


class RegistryAndChain(unittest.TestCase):
    def test_near_duplicate_names(self):
        self.assertTrue(names_near_duplicate("Nimbus Analytics", "Nimbus Analytics Inc"))
        self.assertTrue(names_near_duplicate("Pinnacle Supply", "Pinnacle Supplies"))
        self.assertTrue(names_near_duplicate("Northstar Labs", "North Star Labs"))
        self.assertFalse(names_near_duplicate("Acme Widgets", "Borealis Freight"))
        self.assertFalse(names_near_duplicate("Harbor Finch", "Quiet Harbor Insurance"))

    def test_duplicate_delivery_dropped_second_payment_kept(self):
        a = transfer("0x1", "0xa1", 5 * U, ts(5))
        again = transfer("0x1", "0xa1", 5 * U, ts(5))
        second = transfer("0x1", "0xa1", 5 * U, ts(5), log_index=1)
        out = InMemoryChainReader([a, again, second]).outgoing_transfers(TREASURY)
        self.assertEqual([payment_id(t) for t in out], ["0x1:0", "0x1:1"])

    def test_only_outgoing_from_treasury(self):
        out = InMemoryChainReader([transfer("0x1", "0xa1", U, ts(5), sender="0xother")]).outgoing_transfers(TREASURY)
        self.assertEqual(out, [])


class Journal(unittest.TestCase):
    def test_entry_amount_is_the_cash_that_moved(self):
        t = transfer("0x1", "0xa1", 1_234_560_000, ts(5))
        e = render_entry("matched", t)
        self.assertEqual(e.as_dict(), {"debit_account": "Accounts Payable", "credit_account": "USDC Treasury",
                                       "amount_raw": 1_234_560_000, "currency": "USDC"})
        self.assertIs(type(e.amount_raw), int)

    def test_accounts_per_outcome(self):
        t = transfer("0x1", "0xa1", U, ts(5))
        # DECISIONS.md s5.3, exact strings.
        expected = {"matched": "Accounts Payable", "partial": "Accounts Payable", "overpayment": "Accounts Payable",
                    "duplicate": "Accounts Payable", "chain_mismatch": "Accounts Payable",
                    "missing_invoice": "Unapplied Payments"}
        for outcome, debit in expected.items():
            e = render_entry(outcome, t)
            self.assertEqual((e.debit_account, e.credit_account, e.currency), (debit, "USDC Treasury", "USDC"), outcome)
        with self.assertRaises(ValueError):
            render_entry("refund", t)

    def test_approval_routing(self):
        t_small = transfer("0x1", "0xa1", 10_000 * U, ts(5))
        t_big = transfer("0x1", "0xa1", 10_000 * U + 1, ts(5))
        self.assertFalse(requires_approval("matched", render_entry("matched", t_small)))
        self.assertTrue(requires_approval("matched", render_entry("matched", t_big)))
        self.assertTrue(requires_approval("partial", render_entry("partial", t_small)))

    def test_display_rounds_half_up(self):
        self.assertEqual(format_usdc(1_234_565_000), "1,234.57 USDC")
        self.assertEqual(format_usdc(1_234_564_999), "1,234.56 USDC")
        self.assertEqual(format_usdc(0), "0.00 USDC")
        with self.assertRaises(TypeError):
            format_usdc(1.5)  # type: ignore[arg-type]


class PredictionsContract(unittest.TestCase):
    TRANSFERS = [
        transfer("0x1", "0xa1", 500 * U, ts(5)),
        transfer("0x2", "0xa1", 500 * U, ts(7)),
        transfer("0x3", "0xb1", 70 * U, ts(8)),
        transfer("0x4", "0xshared", 90 * U, ts(8)),
    ]
    INVOICES = [invoice("I1", "V1", 500 * U, "0xa1"), invoice("I9", "V3", 90 * U, "0xshared")]

    def rows(self):
        return build_rows(decide(self.TRANSFERS, self.INVOICES).values(), self.TRANSFERS)

    def test_rows_pass_the_scorer_schema(self):
        rows = self.rows()
        scorer._validate_predictions(rows)  # raises PredictionSchemaError on any violation
        self.assertEqual([r["abstained"] for r in rows], [False, False, False, True])
        self.assertIsNone(rows[3]["entry"])
        self.assertEqual(rows[3]["abstain_reason"], M.SHARED_PAYOUT_ADDRESS)

    def test_evidence_is_valid_against_matching_truth(self):
        def t(pid, inv, outcome, clause, debit, amount, abstain=False):
            return {"payment_id": pid, "invoice_id": inv, "outcome": outcome, "is_abstain_case": abstain,
                    "expected_entry": {"debit_account": debit, "credit_account": "USDC Treasury",
                                       "amount_raw": amount, "currency": "USDC"},
                    "requires_approval": outcome != "matched", "policy_clause": clause, "seed_note": "fixture"}
        truth = [
            t("0x1:0", "I1", "matched", "P-7", "Accounts Payable", 500 * U),
            t("0x2:0", "I1", "duplicate", "P-4", "Accounts Payable", 500 * U),
            t("0x3:0", None, "missing_invoice", "P-6", "Unapplied Payments", 70 * U),
            t("0x4:0", "I9", "matched", "P-7", "Accounts Payable", 90 * U, abstain=True),
        ]
        result = scorer.score_run(truth, self.rows())
        overall = json.dumps(result["description"]["overall"], sort_keys=True)
        nonab = result["description"]["non_abstain_cases"]["metrics"]
        self.assertEqual(nonab["evidence_validity"]["valid"], 3, overall)
        self.assertEqual(nonab["wrong_entry"]["wrong"], 0, overall)
        self.assertEqual(nonab["exact_link"]["correct"], 3, overall)

    def test_output_is_byte_identical_and_order_independent(self):
        first = dumps_jsonl(self.rows())
        rng = random.Random(7)
        for _ in range(5):
            ts_, invs = self.TRANSFERS[:], self.INVOICES[:]
            rng.shuffle(ts_)
            rng.shuffle(invs)
            self.assertEqual(dumps_jsonl(build_rows(decide(ts_, invs).values(), ts_)), first)

    def test_run_a_end_to_end_on_fixture_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "vendors.json").write_text(json.dumps([v.model_dump() for v in BASE_VENDORS]))
            (d / "invoices.json").write_text(json.dumps([i.model_dump() for i in self.INVOICES]))
            (d / "transfers.json").write_text(json.dumps([t.model_dump(by_alias=True) for t in self.TRANSFERS]))
            self.assertEqual(dumps_jsonl(run(d)), dumps_jsonl(self.rows()))


class NoFloatsInBackbone(unittest.TestCase):
    def test_no_float_literals_true_division_or_float_calls(self):
        root = Path(__file__).resolve().parents[1] / "backbone"
        for path in sorted(root.glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for node in ast.walk(tree):
                where = f"{path.name}:{getattr(node, 'lineno', '?')}"
                self.assertFalse(isinstance(node, ast.Constant) and isinstance(node.value, float), where)
                is_div = isinstance(node, (ast.BinOp, ast.AugAssign)) and isinstance(node.op, ast.Div)
                path_join = is_div and isinstance(getattr(node, "right", None), ast.Constant) and isinstance(node.right.value, str)
                self.assertFalse(is_div and not path_join, where)
                self.assertFalse(isinstance(node, ast.Call) and getattr(node.func, "id", None) == "float", where)


if __name__ == "__main__":
    unittest.main()
