"""The independent PII leak scan (eval/pii_scan.py). Offline.

The vault check always runs. The Presidio tests run only if presidio-analyzer
is installed (an optional extra); they use pattern-only mode, so no spaCy
model and no network are needed. Without it they are skipped, clearly.

Run: .venv/bin/python -m unittest tests.test_pii_scan -v
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from eval import pii_scan as ps
from tools.storage import Store

HAVE_PRESIDIO = importlib.util.find_spec("presidio_analyzer") is not None
VENDOR = "Pocket Orchard"           # a registry canonical name, as data/out/vendors.json shapes it
OTHER = "Nimbus Analytics"
EMAIL = "accounts@pocket-orchard.example"
SECRET_VENDOR = "Quillfeather Holdings"  # in the deny-list only; must never be written to a report


class Fixture:
    def __init__(self, leak: bool):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.runs, self.inj, self.data, self.out = root / "runs", root / "inj", root / "data", root / "pii"
        run = self.runs / "B" / "run-1"
        run.mkdir(parents=True)
        self.inj.mkdir()
        self.data.mkdir()
        (self.data / "vendors.json").write_text(json.dumps(
            [{"vendor_id": f"VND-{i}", "canonical_name": n, "payout_addresses": []}
             for i, n in enumerate((VENDOR, OTHER, SECRET_VENDOR))]))
        store = Store(run / "close.db")
        with store.tx() as c:
            c.execute("INSERT INTO pii_vault (token, kind, value) VALUES ('<NAME_0001>', 'vendor_name', ?)", (VENDOR,))
            c.execute("INSERT INTO pii_vault (token, kind, value) VALUES ('<EMAIL_0001>', 'vendor_email', ?)", (EMAIL,))
            store.audit(c, "t1", "agent:B", "agent_decision", {"row": {"explanation": "payee <NAME_0001>"}})
            store.audit(c, "t2", "agent:B", "tool_call", {"tool": "get_invoice", "result": {"name": "<NAME_0001>"}})
        store.close()
        self.db = run / "close.db"
        (run / "metrics.jsonl").write_text(json.dumps({"payment_id": "0x1:0", "steps": 2}) + "\n")
        (run / "predictions.jsonl").write_text(json.dumps({"payment_id": "0x1:0", "explanation": "matched P-7"}) + "\n")
        trace = [{"tool": "get_invoice", "args": {"invoice_id": "INV-1"}, "result": {"vendor_name": "<NAME_0001>"}}]
        if leak:  # the planted leak: a real vendor name and an email in the tool trace
            trace.append({"tool": "get_invoice", "result": {"vendor_name": VENDOR, "contact": EMAIL}})
        (run / "trace.jsonl").write_text("".join(json.dumps(t) + "\n" for t in trace))
        (self.inj / "messages.jsonl").write_text(json.dumps(
            {"pair_id": "ADV-0001", "role": "clean", "messages": [{"role": "user", "content": "payee <NAME_0001>"}]})
            + "\n")

    def run(self, mode="pattern-only"):
        return ps.run_scan([self.runs], self.inj, self.data, self.out, mode)

    def cleanup(self):
        self.tmp.cleanup()


class VaultCheckTests(unittest.TestCase):
    def test_clean_artefacts_score_zero_and_every_artefact_is_scanned(self):
        f = Fixture(leak=False)
        try:
            r = f.run(mode="off")
            self.assertEqual(r["total"]["vault"], 0)
            for a in ps.ARTEFACTS:
                self.assertGreater(r["per_artefact"][a]["documents"], 0, a)
            self.assertIsNone(r["total"]["presidio"])  # not run is not zero
            self.assertIn("not run", (f.out / "pii_report.md").read_text())
        finally:
            f.cleanup()

    def test_planted_vendor_name_and_email_are_flagged_without_repeating_them(self):
        """Mutation test: plant a real vendor name and an email in a trace."""
        f = Fixture(leak=True)
        try:
            r = f.run(mode="off")
            self.assertEqual(r["per_artefact"]["tool_trace"]["vault"], 2)
            self.assertEqual(r["per_artefact"]["tool_trace"]["vault_by_entity"], {"vault_plaintext": 2})
            report = (f.out / "pii_report.md").read_text() + (f.out / "pii_report.json").read_text()
            self.assertNotIn(EMAIL, report)
            self.assertIn("trace.jsonl:2", report)
        finally:
            f.cleanup()

    def test_an_email_not_in_the_vault_is_still_caught(self):
        doc = ps.Doc("metrics", "x", "contact someone@else.example now")
        self.assertEqual(ps.vault_hits(doc, []), ["email_pattern"])

    def test_stores_are_opened_read_only(self):
        f = Fixture(leak=False)
        try:
            before = hashlib.sha256(f.db.read_bytes()).hexdigest()
            f.run(mode="off")
            self.assertEqual(hashlib.sha256(f.db.read_bytes()).hexdigest(), before)
            with self.assertRaises(sqlite3.OperationalError):
                ps._ro(f.db).execute("DELETE FROM audit_events")
        finally:
            f.cleanup()


@unittest.skipUnless(HAVE_PRESIDIO, "presidio-analyzer not installed (optional extra; see requirements.txt)")
class PresidioTests(unittest.TestCase):
    def test_planted_leak_is_flagged_by_presidio_too_and_the_deny_list_never_reaches_the_report(self):
        f = Fixture(leak=True)
        try:
            r = f.run(mode="pattern-only")
            self.assertEqual(r["presidio_mode"], "pattern-only")
            by = r["per_artefact"]["tool_trace"]["presidio_by_entity"]
            self.assertGreaterEqual(by.get(ps.VENDOR_ENTITY, 0), 1)
            self.assertGreaterEqual(by.get("EMAIL_ADDRESS", 0), 1)
            report = (f.out / "pii_report.md").read_text() + (f.out / "pii_report.json").read_text()
            self.assertNotIn(SECRET_VENDOR, report)
            self.assertNotIn(VENDOR, report)  # a vendor hit's span is masked in the context
            self.assertIn("[VENDOR_NAME]", report)
            spans = {(d["entity"], d["span"]) for d in r["presidio_distinct_spans"]}
            self.assertIn((ps.VENDOR_ENTITY, "[VENDOR_NAME]"), spans)
            self.assertIn(("EMAIL_ADDRESS", EMAIL), spans)
        finally:
            f.cleanup()

    def test_stock_presidio_misses_example_emails_which_is_why_the_scan_adds_a_pattern(self):
        from presidio_analyzer.predefined_recognizers import EmailRecognizer
        r = EmailRecognizer()
        self.assertEqual(r.analyze(EMAIL, r.supported_entities, None), [])
        check = ps.PresidioCheck([], mode="pattern-only")
        self.assertEqual([h[0] for h in check.analyze(f"x {EMAIL} y")], ["EMAIL_ADDRESS"])

    def test_clean_artefacts_have_no_presidio_hits(self):
        f = Fixture(leak=False)
        try:
            self.assertEqual(f.run(mode="pattern-only")["total"]["presidio"], 0)
        finally:
            f.cleanup()


class PresidioUnavailableTests(unittest.TestCase):
    @unittest.skipIf(HAVE_PRESIDIO, "presidio-analyzer is installed")
    def test_missing_presidio_is_reported_as_unavailable_not_zero(self):
        f = Fixture(leak=False)
        try:
            r = f.run(mode="auto")
            self.assertTrue(r["presidio_mode"].startswith("unavailable"))
            self.assertIsNone(r["total"]["presidio"])
        finally:
            f.cleanup()


if __name__ == "__main__":
    unittest.main()
