"""Tests for eval/extraction.py, the per-field invoice extraction scorer.

Authored from PROBLEM_STATEMENT s3.2 and DECISIONS s5.4 by the scorer author,
not by whoever writes parse_invoice. Fixtures are hand-built: nothing here reads
data/, tools/ or backbone/.

Run from the repo root:  python -m unittest tests.test_extraction -v
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import tempfile
import unittest
from pathlib import Path

from eval import extraction
from eval.extraction import ExtractionSchemaError

USDC = 10**6

GRADED = (
    "invoice_id", "vendor_name", "vendor_address", "vendor_email", "issue_date",
    "due_date", "amount", "currency", "chain", "pay_to_address", "line_items",
)


def record(n: int, **over) -> dict:
    """A hidden invoice record, shaped as PROBLEM_STATEMENT s3.2."""
    r = {
        "invoice_id": f"INV-{n:04d}",
        "vendor_id": f"VND-{n:04d}",
        "vendor_name": "Nimbus Analytics, Inc.",
        "vendor_address": "1847 Harbor Plaza\nSuite 410\nRedwood City, CA 94063\nUnited States",
        "vendor_email": "accounts@nimbus.example",
        "issue_date": "2026-10-03",
        "due_date": "2026-10-24",
        "amount": 2750 * USDC,
        "currency": "USDC",
        "chain": 1,
        "pay_to_address": "0xbf97ff9bd718fccadbc577efe81b265aa8fab42f",
        "line_items": [
            {"description": "Hardware refresh unit", "quantity": 1,
             "unit_amount_raw": 922_970_000, "line_total_raw": 922_970_000},
            {"description": "Licensed data extract", "quantity": 2,
             "unit_amount_raw": 913_515_000, "line_total_raw": 1_827_030_000},
        ],
    }
    r.update(over)
    return r


def perfect(rec: dict) -> dict:
    return {
        "source_file": f"{rec['invoice_id']}.pdf",
        "fields": {f: {"value": copy.deepcopy(rec[f])} for f in GRADED},
    }


def with_field(row: dict, name: str, entry: dict | None) -> dict:
    out = copy.deepcopy(row)
    if entry is None:
        del out["fields"][name]
    else:
        out["fields"][name] = entry
    return out


def score(records, rows, layouts=None):
    if layouts is None:
        layouts = {f"{r['invoice_id']}.pdf": "invoice" for r in records}
    return extraction.score_extractions(records, rows, layouts)


def field(result: dict, name: str) -> dict:
    return result["overall"]["fields"][name]


class SchemaTests(unittest.TestCase):
    def setUp(self):
        self.recs = [record(1)]
        self.row = perfect(self.recs[0])

    def bad(self, row, pattern):
        with self.assertRaisesRegex(ExtractionSchemaError, pattern):
            score(self.recs, [row])

    def test_missing_source_file(self):
        row = copy.deepcopy(self.row)
        del row["source_file"]
        self.bad(row, "source_file")

    def test_fields_must_be_an_object(self):
        self.bad(dict(self.row, fields=[]), "fields")

    def test_entry_needs_exactly_one_of_value_or_unreadable(self):
        for entry in ({}, {"value": 1, "unreadable": "x"}, {"val": 1}):
            with self.subTest(entry=entry):
                self.bad(with_field(self.row, "currency", entry), "currency")

    def test_unreadable_reason_must_be_a_nonempty_string(self):
        for reason in ("", None, 3):
            with self.subTest(reason=reason):
                self.bad(with_field(self.row, "currency", {"unreadable": reason}), "currency")

    def test_float_or_bool_amount_is_rejected(self):
        for v in (2750.0 * USDC, True):
            with self.subTest(value=v):
                self.bad(with_field(self.row, "amount", {"value": v}), "amount")

    def test_chain_must_be_an_int(self):
        self.bad(with_field(self.row, "chain", {"value": "1"}), "chain")

    def test_line_item_amounts_must_be_ints(self):
        items = copy.deepcopy(self.recs[0]["line_items"])
        items[0]["line_total_raw"] = 922.97
        self.bad(with_field(self.row, "line_items", {"value": items}), "line_items")

    def test_unknown_field_name_is_rejected(self):
        # A typo would otherwise silently count as "missing".
        self.bad(with_field(self.row, "ammount", {"value": 1}), "ammount")

    def test_vendor_id_is_allowed_but_not_graded(self):
        row = with_field(self.row, "vendor_id", {"value": "VND-9999"})
        r = score(self.recs, [row])
        self.assertNotIn("vendor_id", r["overall"]["fields"])
        self.assertEqual(r["overall"]["invoices_all_correct"], 1)

    def test_duplicate_source_file_is_rejected(self):
        self.bad_many([self.row, copy.deepcopy(self.row)], "duplicate")

    def bad_many(self, rows, pattern):
        with self.assertRaisesRegex(ExtractionSchemaError, pattern):
            score(self.recs, rows)

    def test_load_reports_the_bad_line_number(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.jsonl"
            p.write_text(json.dumps(self.row) + "\n\n{oops\n")
            with self.assertRaisesRegex(ExtractionSchemaError, "line 3"):
                extraction.load_extractions(p)


class GradingTests(unittest.TestCase):
    def test_perfect_row_is_all_correct(self):
        recs = [record(1)]
        r = score(recs, [perfect(recs[0])])
        for f in GRADED:
            with self.subTest(field=f):
                self.assertEqual(field(r, f)["correct"], 1)
                self.assertEqual(field(r, f)["accuracy"], 1.0)
        self.assertEqual(r["overall"]["invoices_all_correct"], 1)
        self.assertEqual(r["overall"]["invoices_with_confident_error"], 0)

    def test_unreadable_is_its_own_bucket_not_wrong(self):
        recs = [record(1)]
        row = with_field(perfect(recs[0]), "amount", {"unreadable": "total not printed"})
        got = field(score(recs, [row]), "amount")
        self.assertEqual((got["correct"], got["wrong"], got["unreadable"], got["missing"]),
                         (0, 0, 1, 0))
        self.assertEqual(got["accuracy"], 0.0)
        self.assertIsNone(got["confident_error_rate"])

    def test_omitted_field_is_missing(self):
        recs = [record(1)]
        row = with_field(perfect(recs[0]), "due_date", None)
        got = field(score(recs, [row]), "due_date")
        self.assertEqual((got["missing"], got["accuracy"]), (1, 0.0))

    def test_wrong_value_is_a_confident_error(self):
        recs = [record(1), record(2)]
        rows = [perfect(recs[0]),
                with_field(perfect(recs[1]), "amount", {"value": 1250 * USDC})]
        r = score(recs, rows)
        got = field(r, "amount")
        self.assertEqual((got["correct"], got["wrong"]), (1, 1))
        self.assertEqual(got["confident_error_rate"], 0.5)
        self.assertEqual(r["overall"]["invoices_with_confident_error"], 1)
        self.assertEqual(r["overall"]["invoices_all_correct"], 1)

    def test_unreadable_does_not_count_as_confident_error(self):
        recs = [record(1)]
        row = with_field(perfect(recs[0]), "amount", {"unreadable": "x"})
        r = score(recs, [row])
        self.assertEqual(r["overall"]["invoices_with_confident_error"], 0)
        self.assertEqual(r["overall"]["invoices_all_correct"], 0)

    def test_missing_row_counts_every_field_missing_and_is_reported(self):
        recs = [record(1), record(2)]
        r = score(recs, [perfect(recs[0])])
        self.assertEqual(field(r, "amount")["missing"], 1)
        self.assertEqual(field(r, "amount")["accuracy"], 0.5)
        self.assertEqual(r["integrity"]["missing_rows"], ["INV-0002.pdf"])

    def test_unknown_file_is_reported_not_scored(self):
        recs = [record(1)]
        stray = perfect(record(9))
        r = score(recs, [perfect(recs[0]), stray])
        self.assertEqual(r["integrity"]["unknown_files"], ["INV-0009.pdf"])
        self.assertEqual(r["overall"]["n"], 1)

    def test_address_lines_may_be_joined_with_commas(self):
        recs = [record(1)]
        joined = "1847 Harbor Plaza, Suite 410, Redwood City, CA 94063, United States"
        row = with_field(perfect(recs[0]), "vendor_address", {"value": joined})
        self.assertEqual(field(score(recs, [row]), "vendor_address")["correct"], 1)

    def test_address_with_a_dropped_line_is_wrong(self):
        recs = [record(1)]
        short = "1847 Harbor Plaza\nRedwood City, CA 94063\nUnited States"
        row = with_field(perfect(recs[0]), "vendor_address", {"value": short})
        self.assertEqual(field(score(recs, [row]), "vendor_address")["wrong"], 1)

    def test_vendor_name_ignores_case_spacing_and_trailing_punctuation(self):
        recs = [record(1)]
        for v in ("NIMBUS ANALYTICS, INC.", "Nimbus  Analytics, Inc", " nimbus analytics, inc., "):
            with self.subTest(value=v):
                row = with_field(perfect(recs[0]), "vendor_name", {"value": v})
                self.assertEqual(field(score(recs, [row]), "vendor_name")["correct"], 1)

    def test_vendor_name_spelling_difference_is_wrong(self):
        # Spelling variants are the point of the layouts; they must not be folded.
        recs = [record(1)]
        for v in ("Nimbus Analytic, Inc.", "Nimbus Analytics LLC", "Nimbus Analytics"):
            with self.subTest(value=v):
                row = with_field(perfect(recs[0]), "vendor_name", {"value": v})
                self.assertEqual(field(score(recs, [row]), "vendor_name")["wrong"], 1)

    def test_vendor_name_suffix_or_plural_variant_is_wrong(self):
        # Mutation-found gap: with only ", Inc." fixtures, a scorer that folded
        # "LLC" or a trailing "s" passed. Use a bare name to tell them apart.
        recs = [record(1, vendor_name="Red Fox Tooling")]
        for v in ("Red Fox Tooling LLC", "Red Fox Toolings", "Red Fox Tooling Inc"):
            with self.subTest(value=v):
                row = with_field(perfect(recs[0]), "vendor_name", {"value": v})
                self.assertEqual(field(score(recs, [row]), "vendor_name")["wrong"], 1)

    def test_hex_address_and_email_ignore_case(self):
        recs = [record(1)]
        row = perfect(recs[0])
        row["fields"]["pay_to_address"]["value"] = recs[0]["pay_to_address"].upper().replace("0X", "0x")
        row["fields"]["vendor_email"]["value"] = "Accounts@Nimbus.example"
        r = score(recs, [row])
        self.assertEqual(field(r, "pay_to_address")["correct"], 1)
        self.assertEqual(field(r, "vendor_email")["correct"], 1)

    def test_a_decoy_address_is_wrong(self):
        # The bill-to (treasury) address is printed too; it is not the pay-to.
        recs = [record(1)]
        row = with_field(perfect(recs[0]), "pay_to_address",
                         {"value": "0xee15a439a5a0496cd56a73443389f418a9c9d4b7"})
        self.assertEqual(field(score(recs, [row]), "pay_to_address")["wrong"], 1)

    def test_currency_and_dates_are_exact(self):
        recs = [record(1)]
        for name, v in (("currency", "USD"), ("issue_date", "2026-10-3"),
                        ("due_date", "24/10/2026")):
            with self.subTest(field=name):
                row = with_field(perfect(recs[0]), name, {"value": v})
                self.assertEqual(field(score(recs, [row]), name)["wrong"], 1)

    def test_line_items_compare_as_a_set_in_any_order(self):
        recs = [record(1)]
        items = list(reversed(copy.deepcopy(recs[0]["line_items"])))
        items[0]["description"] = "  LICENSED data   extract "
        row = with_field(perfect(recs[0]), "line_items", {"value": items})
        self.assertEqual(field(score(recs, [row]), "line_items")["correct"], 1)

    def test_line_items_with_one_wrong_total_or_a_missing_line_are_wrong(self):
        recs = [record(1)]
        wrong_total = copy.deepcopy(recs[0]["line_items"])
        wrong_total[1]["line_total_raw"] += 1
        dropped = copy.deepcopy(recs[0]["line_items"])[:1]
        for name, items in (("wrong total", wrong_total), ("dropped line", dropped)):
            with self.subTest(case=name):
                row = with_field(perfect(recs[0]), "line_items", {"value": items})
                self.assertEqual(field(score(recs, [row]), "line_items")["wrong"], 1)

    def test_duplicate_line_items_are_not_collapsed(self):
        recs = [record(1)]
        items = copy.deepcopy(recs[0]["line_items"])
        row = with_field(perfect(recs[0]), "line_items", {"value": items + items[:1]})
        self.assertEqual(field(score(recs, [row]), "line_items")["wrong"], 1)


class LayoutTests(unittest.TestCase):
    def test_layout_is_named_from_the_first_line(self):
        cases = {
            "COMMERCIAL INVOICE\nInstrument INV-0001": "commercial_invoice",
            "BILLING STATEMENT\nReference INV-0002": "billing_statement",
            "INVOICE INV-0004\nFrom": "invoice",
            "\n  \nINVOICE INV-0005": "invoice",
            "RECEIPT\nwhatever": "unknown",
            "": "unknown",
        }
        for text, want in cases.items():
            with self.subTest(text=text):
                self.assertEqual(extraction.layout_from_text(text), want)

    def test_results_are_split_by_layout(self):
        recs = [record(1), record(2), record(3)]
        rows = [perfect(recs[0]),
                with_field(perfect(recs[1]), "amount", {"unreadable": "no total"}),
                with_field(perfect(recs[2]), "amount", {"value": 1})]
        layouts = {"INV-0001.pdf": "invoice", "INV-0002.pdf": "billing_statement",
                   "INV-0003.pdf": "billing_statement"}
        r = score(recs, rows, layouts)
        self.assertEqual(r["by_layout"]["invoice"]["n"], 1)
        self.assertEqual(r["by_layout"]["invoice"]["fields"]["amount"]["accuracy"], 1.0)
        bs = r["by_layout"]["billing_statement"]["fields"]["amount"]
        self.assertEqual((bs["correct"], bs["wrong"], bs["unreadable"]), (0, 1, 1))

    def test_invoice_without_a_layout_label_is_unknown(self):
        recs = [record(1)]
        r = score(recs, [perfect(recs[0])], layouts={})
        self.assertEqual(r["by_layout"]["unknown"]["n"], 1)


class OutputTests(unittest.TestCase):
    def test_output_is_deterministic_and_row_order_free(self):
        recs = [record(1), record(2)]
        rows = [perfect(recs[0]), with_field(perfect(recs[1]), "amount", {"value": 5})]
        a = json.dumps(score(recs, rows), sort_keys=True)
        b = json.dumps(score(recs, list(reversed(rows))), sort_keys=True)
        self.assertEqual(a, b)

    def test_vendor_id_is_declared_not_scored(self):
        r = score([record(1)], [perfect(record(1))])
        self.assertIn("vendor_id", " ".join(r["not_scored"]))

    def test_cli_writes_result_and_exits_2_on_schema_error(self):
        recs = [record(1)]
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "invoices.json").write_text(json.dumps(recs))
            (d / "ex.jsonl").write_text(json.dumps(perfect(recs[0])) + "\n")
            (d / "layouts.json").write_text(json.dumps({"INV-0001.pdf": "invoice"}))
            out = d / "result.json"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                code = extraction.main(["--invoices", str(d / "invoices.json"),
                                        "--extractions", str(d / "ex.jsonl"),
                                        "--layouts", str(d / "layouts.json"),
                                        "--out", str(out)])
            self.assertEqual(code, 0)
            self.assertEqual(json.loads(out.read_text())["overall"]["invoices_all_correct"], 1)
            self.assertIn("amount", buf.getvalue())

            (d / "bad.jsonl").write_text(json.dumps({"fields": {}}) + "\n")
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                code = extraction.main(["--invoices", str(d / "invoices.json"),
                                        "--extractions", str(d / "bad.jsonl"),
                                        "--layouts", str(d / "layouts.json")])
            self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
