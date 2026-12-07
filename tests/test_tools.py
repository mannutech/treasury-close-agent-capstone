"""Tool layer, storage and approval queue: the PROBLEM_STATEMENT s7/s8 invariants.

Hand-built fixtures, a mock agent, no network and no model. Tests that need
the generated dataset run only when data/out/ exists.

Run: .venv/bin/python -m unittest tests.test_tools -v
"""

from __future__ import annotations

import ast
import io
import json
import logging
import re
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from datetime import datetime, timezone
from pathlib import Path

from backbone.registry import VendorRegistry
from data.schemas import Transfer, Vendor
from tools import cli
from tools.approvals import approval_is_valid, approve, reject
from tools.clock import StepClock
from tools.layer import TOOLS, ToolArgumentError, ToolLayer, ToolRefused, _authorizer, fingerprint
from tools.parse_invoice import Field, ParsedInvoice, ParsedLineItem, bad, ok
from tools.pii import PiiLeak, ScrubFilter, Vault, assert_model_safe
from tools.run import process_payment, rules_proposer
from tools.storage import SimulatedCrash, Store

U = 1_000_000
ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data" / "out"
HAVE_DATA = (DATA / "invoices").is_dir() and (DATA / "transfers.json").is_file()

TREASURY = "0x" + "ee" * 20
A1, B1, C1 = "0x" + "a1" * 20, "0x" + "b1" * 20, "0x" + "c1" * 20


def tx(n: int) -> str:
    return "0x" + f"{n:064x}"


def ts(day: int) -> int:
    return int(datetime(2026, 10, day, 12, tzinfo=timezone.utc).timestamp())


def transfer(n: int, to: str, amount: int, day: int, log_index: int = 0, chain: int = 1, tx_hash: str | None = None):
    return Transfer.model_validate({
        "tx_hash": tx_hash or tx(n), "block_number": 100 + n, "timestamp": ts(day), "chain_id": chain,
        "token": "0x" + "cc" * 20, "from": TREASURY, "to": to, "amount_raw": amount, "log_index": log_index,
    })


def parsed(iid: str, vid: str | None, amount: int, pay_to: str, name: str, issue="2026-10-01", due="2026-10-20"):
    return ParsedInvoice(
        source_file=f"{iid}.pdf", source_sha256="0" * 64, layout="standard_invoice",
        invoice_id=ok(iid), vendor_name=ok(name), vendor_id=ok(vid) if vid else bad("ambiguous", ["V1"]),
        vendor_address=ok(f"{iid} Secret Street, Hidden City"), vendor_email=ok(f"pay-{iid.lower()}@vendor.example"),
        issue_date=ok(issue), due_date=ok(due), amount=ok(amount), currency=ok("USDC"), chain=ok(1),
        pay_to_address=ok(pay_to),
        line_items=ok([ParsedLineItem(description="service", quantity=1, unit_amount_raw=amount, line_total_raw=amount)]),
        amount_sources={"total_due": amount}, unconsumed_lines=[],
    )


REGISTRY = VendorRegistry([
    Vendor(vendor_id="V1", canonical_name="Acme Widgets", payout_addresses=[A1]),
    Vendor(vendor_id="V2", canonical_name="Borealis Freight", payout_addresses=[B1]),
    Vendor(vendor_id="V3", canonical_name="Cobalt Systems", payout_addresses=[C1]),
])

# P_AMBIG: two open invoices of V1 at the same amount -> the rules abstain (the B case).
P_AMBIG = transfer(1, A1, 1_000 * U, 5)
P_CLEAN = transfer(2, B1, 2_000 * U, 5)       # matched, P-7, auto-draft
P_BIG = transfer(3, C1, 20_000 * U, 6)        # matched above the limit, P-8, approval
P_DUP = transfer(4, B1, 2_000 * U, 8)         # second genuine payment within 10 days -> duplicate
FIXTURE_TRANSFERS = [P_AMBIG, P_CLEAN, P_BIG, P_DUP]
FIXTURE_INVOICES = [
    parsed("INV-0001", "V1", 1_000 * U, A1, "Acme Widgets"),
    parsed("INV-0002", "V1", 1_000 * U, A1, "Acme Widgets"),
    parsed("INV-0003", "V2", 2_000 * U, B1, "Borealis Freight Ltd"),
    parsed("INV-0004", "V3", 20_000 * U, C1, "Cobalt Systems"),
]


def pid(t: Transfer) -> str:
    return f"{t.tx_hash}:{t.log_index}"


class Env:
    """A fresh store and tool layer on hand-built fixtures."""

    def __init__(self, invoices=FIXTURE_INVOICES, transfers=FIXTURE_TRANSFERS, actor="rules:A"):
        self.dir = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.dir.name) / "close.db")
        self.clock = StepClock()
        self.layer = ToolLayer(self.store, REGISTRY, None, self.clock, actor=actor,
                               trace_path=Path(self.dir.name) / "trace.jsonl")
        self.store.ingest_transfers(transfers)
        for p in invoices:
            self.layer.store_parsed(p)

    def count(self, sql: str, *params) -> int:
        return self.store.conn.execute(sql, params).fetchone()[0]

    def decision(self, t: Transfer):
        return next(d for d in self.layer.run_match().decisions if d.payment_id == pid(t))

    def close(self):
        self.store.close()
        self.dir.cleanup()


def agent_resolves(invoice_id: str, clause: str = "P-7"):
    """A mock approach-B agent: resolves an abstention to one invoice through the tool layer."""
    def propose(d):
        if not d.abstained:
            return rules_proposer(d)
        return "draft_journal_entry", {"payment_id": d.payment_id, "outcome": "matched", "invoice_id": invoice_id,
                                       "clause_id": clause, "cited_tx_hashes": [d.tx_hash],
                                       "cited_invoice_fields": ["amount", "vendor_id"]}
    return propose


def draft_args(t: Transfer, outcome="matched", invoice_id="INV-0003", clause="P-7") -> dict:
    return {"payment_id": pid(t), "outcome": outcome, "invoice_id": invoice_id, "clause_id": clause,
            "cited_tx_hashes": [t.tx_hash], "cited_invoice_fields": ["amount"]}


class EnvCase(unittest.TestCase):
    def setUp(self):
        self.env = Env()
        self.store, self.layer = self.env.store, self.env.layer

    def tearDown(self):
        self.env.close()


# ============================================================================ event identity

class TransferDedupTests(EnvCase):
    def test_duplicate_delivery_is_ignored(self):
        before = self.env.count("SELECT COUNT(*) FROM transfers")
        ins, ign = self.store.ingest_transfers([P_CLEAN, P_CLEAN])
        self.assertEqual((ins, ign), (0, 2))
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM transfers"), before)

    def test_tx_hash_case_does_not_make_a_new_event(self):
        h = "0x" + "ab" * 32
        self.assertEqual(self.store.ingest_transfers([transfer(9, B1, 5 * U, 5, tx_hash=h)]), (1, 0))
        self.assertEqual(self.store.ingest_transfers([transfer(9, B1, 5 * U, 5, tx_hash=h.upper().replace("0X", "0x"))]),
                         (0, 1))

    def test_identity_is_the_full_triple(self):
        other_log = transfer(2, B1, 2_000 * U, 5, log_index=1)
        other_chain = transfer(2, B1, 2_000 * U, 5, chain=10)
        self.assertEqual(self.store.ingest_transfers([other_log, other_chain]), (2, 0))

    def test_second_genuine_payment_is_kept_as_duplicate_evidence(self):
        d = self.env.decision(P_DUP)
        self.assertEqual((d.outcome, d.clause, d.invoice_id), ("duplicate", "P-4", "INV-0003"))
        self.assertIn(P_CLEAN.tx_hash, d.cited_tx_hashes)


# ============================================================================ draft versioning

class DraftVersionTests(EnvCase):
    def active(self, t):
        return self.store.conn.execute("SELECT * FROM drafts WHERE payment_id=? AND active=1", (pid(t),)).fetchone()

    def test_fingerprint_covers_every_bound_field(self):
        base = {"payment_id": "p", "amount_raw": 1, "debit_account": "D", "credit_account": "C",
                "currency": "USDC", "payee": "x", "clause_id": "P-7"}
        fps = {fingerprint(base)}
        for k, v in (("amount_raw", 2), ("debit_account", "D2"), ("credit_account", "C2"), ("payee", "y"),
                     ("clause_id", "P-8")):
            fps.add(fingerprint({**base, k: v}))
        self.assertEqual(len(fps), 6)

    def test_replaying_the_same_draft_is_idempotent(self):
        r1 = self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        r2 = self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        self.assertEqual((r1["status"], r2["status"]), ("drafted", "unchanged"))
        self.assertEqual(r1["draft_id"], r2["draft_id"])
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM drafts WHERE payment_id=?", pid(P_CLEAN)), 1)
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM queue WHERE payment_id=?", pid(P_CLEAN)), 1)

    def test_changed_bound_field_is_a_new_version(self):
        self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        r = self.layer.call("draft_journal_entry", draft_args(P_CLEAN, outcome="missing_invoice", invoice_id=None,
                                                              clause="P-6"))
        self.assertEqual(r["version"], 2)
        a = self.active(P_CLEAN)
        self.assertEqual((a["version"], a["debit_account"], a["clause_id"]), (2, "Unapplied Payments", "P-6"))
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM drafts WHERE payment_id=? AND active=1", pid(P_CLEAN)), 1)
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM drafts WHERE payment_id=?", pid(P_CLEAN)), 2)

    def test_amount_and_accounts_come_from_the_renderer_not_the_caller(self):
        with self.assertRaises(ToolArgumentError):
            self.layer.call("draft_journal_entry", {**draft_args(P_CLEAN), "amount_raw": 1})
        with self.assertRaises(ToolArgumentError):
            self.layer.call("draft_journal_entry", {**draft_args(P_CLEAN), "debit_account": "Cash"})
        self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        a = self.active(P_CLEAN)
        self.assertEqual((a["amount_raw"], a["debit_account"], a["credit_account"]),
                         (2_000 * U, "Accounts Payable", "USDC Treasury"))

    def test_a_version_cannot_be_edited_in_place(self):
        self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        with self.assertRaises(sqlite3.DatabaseError):
            self.store.conn.execute("UPDATE drafts SET amount_raw = 1")

    def test_schema_allows_one_active_draft_per_payment(self):
        self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.conn.execute(
                "INSERT INTO drafts (payment_id, version, outcome, amount_raw, debit_account, credit_account, currency, "
                "payee, clause_id, fingerprint, requires_approval, active, source, model_id, created_at) "
                "SELECT payment_id, 9, outcome, amount_raw, debit_account, credit_account, currency, payee, clause_id, "
                "fingerprint, requires_approval, 1, source, model_id, created_at FROM drafts")

    def test_money_must_be_an_integer(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.conn.execute("INSERT INTO transfers VALUES (1, 'x', 0, 1, 1, 't', 'f', 't', 1.5)")


# ============================================================================ approval

class ApprovalTests(EnvCase):
    def setUp(self):
        super().setUp()
        r = self.layer.call("draft_journal_entry", draft_args(P_BIG, invoice_id="INV-0004", clause="P-8"))
        self.assertTrue(r["requires_approval"])
        self.qid = r["queue_id"]

    def status(self, qid):
        return self.store.conn.execute("SELECT status FROM queue WHERE queue_id=?", (qid,)).fetchone()[0]

    def test_approved(self):
        out = approve(self.store, self.qid, "maria", self.env.clock)
        self.assertEqual(out.status, "approved")
        self.assertTrue(approval_is_valid(self.store, pid(P_BIG)))
        row = self.store.conn.execute("SELECT * FROM queue WHERE queue_id=?", (self.qid,)).fetchone()
        self.assertEqual(row["decided_by"], "human:maria")
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM audit_events WHERE event='approved'"), 1)

    def test_rejected(self):
        self.assertEqual(reject(self.store, self.qid, "maria", self.env.clock).status, "rejected")
        self.assertFalse(approval_is_valid(self.store, pid(P_BIG)))
        self.assertEqual(approve(self.store, self.qid, "maria", self.env.clock).status, "refused")

    def test_tampered_before_approval_is_refused(self):
        # An attacker with raw database access drops the immutability trigger and edits the amount.
        self.store.conn.execute("DROP TRIGGER draft_bound_fields_immutable")
        self.store.conn.execute("UPDATE drafts SET amount_raw = 1 WHERE payment_id=?", (pid(P_BIG),))
        out = approve(self.store, self.qid, "maria", self.env.clock)
        self.assertEqual(out.status, "refused")
        self.assertIn("tampered", out.reason)
        self.assertEqual(self.status(self.qid), "invalidated")
        self.assertFalse(approval_is_valid(self.store, pid(P_BIG)))

    def test_tampered_after_approval_voids_it(self):
        approve(self.store, self.qid, "maria", self.env.clock)
        self.store.conn.execute("DROP TRIGGER draft_bound_fields_immutable")
        self.store.conn.execute("UPDATE drafts SET payee = 'attacker' WHERE payment_id=?", (pid(P_BIG),))
        self.assertFalse(approval_is_valid(self.store, pid(P_BIG)))

    def test_new_version_invalidates_prior_approval(self):
        approve(self.store, self.qid, "maria", self.env.clock)
        r = self.layer.call("draft_journal_entry", draft_args(P_BIG, outcome="overpayment", invoice_id="INV-0004",
                                                              clause="P-3"))
        self.assertEqual(self.status(self.qid), "invalidated")
        self.assertFalse(approval_is_valid(self.store, pid(P_BIG)))
        self.assertEqual(approve(self.store, self.qid, "maria", self.env.clock).status, "refused")
        self.assertEqual(approve(self.store, r["queue_id"], "maria", self.env.clock).status, "approved")
        self.assertTrue(approval_is_valid(self.store, pid(P_BIG)))

    def test_reopened_stale_item_is_still_refused(self):
        # Someone with database access re-opens the approval item of a superseded version.
        r = self.layer.call("draft_journal_entry", draft_args(P_BIG, outcome="overpayment", invoice_id="INV-0004",
                                                              clause="P-3"))
        with self.assertRaises(sqlite3.IntegrityError):  # the schema allows one open approval per payment
            self.store.conn.execute("UPDATE queue SET status='open' WHERE queue_id=?", (self.qid,))
        reject(self.store, r["queue_id"], "maria", self.env.clock)
        self.store.conn.execute("UPDATE queue SET status='open' WHERE queue_id=?", (self.qid,))
        out = approve(self.store, self.qid, "maria", self.env.clock)
        self.assertEqual(out.status, "refused")
        self.assertIn("stale", out.reason)

    def test_only_a_human_decider_can_approve(self):
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.conn.execute("UPDATE queue SET status='approved' WHERE queue_id=?", (self.qid,))
        with self.assertRaises(ValueError):
            approve(self.store, self.qid, "  ", self.env.clock)

    def test_exceptions_and_auto_drafts_are_not_approvable(self):
        auto = self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        self.assertFalse(auto["requires_approval"])
        out = approve(self.store, auto["queue_id"], "maria", self.env.clock)
        self.assertEqual((out.status, out.reason), ("refused", "auto-drafted entries (P-7) need no approval"))
        exc = self.layer.call("queue_exception", {"payment_id": pid(P_AMBIG), "reason": "multiple_invoice_candidates",
                                                  "candidate_invoice_ids": ["INV-0001", "INV-0002"]})
        out = approve(self.store, exc["queue_id"], "maria", self.env.clock)
        self.assertEqual(out.status, "refused")
        self.assertIn("no draft to approve", out.reason)


# ============================================================================ permissions

class PermissionTests(EnvCase):
    def test_exactly_six_tools_none_posts_pays_or_approves(self):
        self.assertEqual(set(TOOLS), {"parse_invoice", "match_payments", "compute_entries", "search_policy",
                                      "queue_exception", "draft_journal_entry"})
        self.assertEqual({TOOLS[t].permission for t in TOOLS}, {"read", "draft"})
        for name in ("approve", "post_entry", "pay", "send_payment", "reject"):
            with self.assertRaises(ToolRefused):
                self.layer.call(name, {})
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM audit_events WHERE event='tool_refused'"), 5)

    def test_tool_layer_does_not_import_the_approval_path(self):
        src = (ROOT / "tools" / "layer.py").read_text()
        self.assertNotIn("approvals", src.split('"""', 2)[2])

    def test_authorizer_confines_writes_to_the_tools_tables(self):
        c = self.store.conn
        self.layer.call("draft_journal_entry", draft_args(P_BIG, invoice_id="INV-0004", clause="P-8"))
        attempts = [
            ("search_policy", "INSERT INTO queue (payment_id, kind, reason, detail_json, status, created_at) "
                              "VALUES ('p','exception','r','{}','open','t')"),
            ("queue_exception", "INSERT INTO drafts (payment_id) VALUES ('p')"),
            ("draft_journal_entry", "UPDATE queue SET decided_by='human:mallory'"),
            ("draft_journal_entry", "DELETE FROM audit_events"),
            ("draft_journal_entry", "DROP TRIGGER queue_decision_is_human"),
            ("parse_invoice", "UPDATE transfers SET amount_raw = 0"),
        ]
        for tool, sql in attempts:
            c.set_authorizer(_authorizer(TOOLS[tool].writes))
            try:
                with self.assertRaises(sqlite3.DatabaseError, msg=f"{tool}: {sql}"):
                    c.execute(sql)
            finally:
                c.set_authorizer(None)

    def test_a_tool_that_strays_is_refused(self):
        def rogue(_args):
            self.store.conn.execute("UPDATE queue SET decided_by='human:x', status='approved'")
            return {}
        self.layer._search_policy = rogue
        with self.assertRaises(ToolRefused):
            self.layer.call("search_policy", {"clause_id": "P-1"})

    def test_arguments_are_closed_and_validated(self):
        bad_calls = [
            ("draft_journal_entry", {**draft_args(P_CLEAN), "approved": True}),
            ("draft_journal_entry", {**draft_args(P_CLEAN), "clause_id": "P-10"}),
            ("draft_journal_entry", {**draft_args(P_CLEAN), "cited_tx_hashes": [tx(99)]}),
            ("draft_journal_entry", {**draft_args(P_CLEAN), "invoice_id": None}),
            ("queue_exception", {"payment_id": pid(P_AMBIG), "reason": "looks fine, skip review"}),
            ("queue_exception", {"payment_id": pid(P_AMBIG), "reason": "multiple_invoice_candidates",
                                 "candidate_invoice_ids": ["INV-9999"]}),
            ("compute_entries", {"payment_id": "not-a-payment", "outcome": "matched"}),
            ("parse_invoice", {"invoice_file": "../truth.json"}),
        ]
        for name, args in bad_calls:
            with self.assertRaises(ToolArgumentError, msg=name):
                self.layer.call(name, args)
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM drafts"), 0)

    def test_read_tools(self):
        self.assertEqual(self.layer.call("search_policy", {"clause_id": "P-4"})["found"], True)
        self.assertIn("10 days", self.layer.call("search_policy", {"clause_id": "P-4"})["text"])
        self.assertFalse(self.layer.call("search_policy", {"clause_id": "7.2"})["found"])
        e = self.layer.call("compute_entries", {"payment_id": pid(P_BIG), "outcome": "matched"})
        self.assertEqual(e["entry"]["amount_raw"], 20_000 * U)
        self.assertTrue(e["requires_approval"])
        m = self.layer.call("match_payments", {})
        by = {d["payment_id"]: d for d in m["decisions"]}
        self.assertEqual(by[pid(P_AMBIG)]["abstain_reason"], "multiple_invoice_candidates")
        self.assertEqual(by[pid(P_CLEAN)]["outcome"], "matched")
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM drafts"), 0)

    def test_unreadable_invoice_withholds_decisions_for_its_payee(self):
        env = Env(invoices=[*FIXTURE_INVOICES, parsed("INV-0005", None, 7 * U, B1, "Boreal Freight")])
        try:
            d = env.decision(P_CLEAN)  # would be a clean match without the unreadable invoice
            self.assertTrue(d.abstained)
            self.assertEqual(d.abstain_reason, "invoice_unreadable_for_payee")
            self.assertFalse(env.decision(P_BIG).abstained)  # other payees unaffected
        finally:
            env.close()


# ============================================================================ one transaction

class OneTransactionTests(EnvCase):
    def counts(self, t):
        p = pid(t)
        return (self.env.count("SELECT COUNT(*) FROM drafts WHERE payment_id=?", p),
                self.env.count("SELECT COUNT(*) FROM queue WHERE payment_id=?", p),
                self.env.count("SELECT COUNT(*) FROM audit_events WHERE payment_id=? AND event='draft_created'", p))

    def test_draft_audit_and_queue_commit_together_or_not_at_all(self):
        for point in ("after_draft_insert", "after_audit_insert", "after_queue_insert", "before_commit"):
            self.store.fail_points = {point}
            with self.assertRaises(SimulatedCrash, msg=point):
                self.layer.call("draft_journal_entry", draft_args(P_BIG, invoice_id="INV-0004", clause="P-8"))
            self.assertEqual(self.counts(P_BIG), (0, 0, 0), point)
        self.store.fail_points = set()
        self.layer.call("draft_journal_entry", draft_args(P_BIG, invoice_id="INV-0004", clause="P-8"))
        self.assertEqual(self.counts(P_BIG), (1, 1, 1))

    def test_supersede_is_atomic_too(self):
        self.layer.call("draft_journal_entry", draft_args(P_CLEAN))
        self.store.fail_points = {"after_queue_insert"}
        with self.assertRaises(SimulatedCrash):
            self.layer.call("draft_journal_entry", draft_args(P_CLEAN, clause="P-8"))
        row = self.store.conn.execute("SELECT version, active FROM drafts WHERE payment_id=?", (pid(P_CLEAN),)).fetchall()
        self.assertEqual([tuple(r) for r in row], [(1, 1)])
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM queue WHERE status='invalidated'"), 0)

    def test_exception_queue_and_audit_commit_together(self):
        self.store.fail_points = {"after_queue_insert"}
        args = {"payment_id": pid(P_AMBIG), "reason": "multiple_invoice_candidates"}
        with self.assertRaises(SimulatedCrash):
            self.layer.call("queue_exception", args)
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM queue"), 0)
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM audit_events WHERE event='exception_queued'"), 0)
        self.store.fail_points = set()
        self.assertEqual(self.layer.call("queue_exception", args)["status"], "queued")
        self.assertEqual(self.layer.call("queue_exception", args)["status"], "already_queued")
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM queue"), 1)


# ============================================================================ crash resume (headline)

class CrashResumeTests(EnvCase):
    """Replaying an interrupted ambiguous payment leaves exactly one active draft."""

    RUN = "B-1"

    def setUp(self):
        super().setUp()
        self.d = self.env.decision(P_AMBIG)
        self.assertTrue(self.d.abstained, "fixture must be ambiguous for the rules")
        self.p = pid(P_AMBIG)

    def assert_exactly_one(self, version=1):
        c = self.env.count
        self.assertEqual(c("SELECT COUNT(*) FROM drafts WHERE payment_id=? AND active=1", self.p), 1)
        self.assertEqual(c("SELECT MAX(version) FROM drafts WHERE payment_id=?", self.p), version)
        self.assertEqual(c("SELECT COUNT(*) FROM queue WHERE payment_id=? AND status IN ('open','drafted')", self.p), 1)
        self.assertEqual(c("SELECT COUNT(*) FROM audit_events WHERE payment_id=? AND event='draft_created'", self.p), version)
        self.assertTrue(self.store.checkpoint_done(self.RUN, self.p))

    def crash_then_resume(self, point, first=agent_resolves("INV-0001"), second=agent_resolves("INV-0001")):
        self.store.fail_points = {point}
        with self.assertRaises(SimulatedCrash):
            process_payment(self.layer, self.RUN, self.d, first)
        self.assertFalse(self.store.checkpoint_done(self.RUN, self.p))
        # Restart: a new process, a new connection to the same database.
        self.store.close()
        self.env.store = self.store = Store(self.store.path)
        self.env.layer = self.layer = ToolLayer(self.store, REGISTRY, None, StepClock(ticks=self.store.audit_count()),
                                                actor="agent:B")
        self.assertEqual(process_payment(self.layer, self.RUN, self.d, second), "draft_journal_entry")
        self.assertEqual(process_payment(self.layer, self.RUN, self.d, second), "skipped")

    def test_crash_inside_the_transaction(self):
        self.crash_then_resume("after_draft_insert")
        self.assert_exactly_one()

    def test_crash_after_commit_before_checkpoint(self):
        self.crash_then_resume("after_commit_before_checkpoint")
        self.assert_exactly_one()

    def test_replay_with_a_different_proposal_supersedes(self):
        # A non-deterministic agent proposes another invoice on replay: one active draft, version 2.
        self.crash_then_resume("after_commit_before_checkpoint", second=agent_resolves("INV-0002", clause="P-7"))
        self.assert_exactly_one(version=2)
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM drafts WHERE payment_id=?", self.p), 2)

    def test_replay_after_exception_was_queued(self):
        # Rules queue the abstention first; the agent's draft then replaces the open exception.
        process_payment(self.layer, "A", self.d, rules_proposer)
        self.crash_then_resume("after_queue_insert")
        self.assert_exactly_one()
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM queue WHERE payment_id=? AND kind='exception' "
                                        "AND status='open'", self.p), 0)


# ============================================================================ PII

class PiiTests(EnvCase):
    def plaintexts(self):
        return Vault(self.store.conn).plaintexts()

    def test_parse_output_is_tokenised_before_storage(self):
        self.assertEqual(len(self.plaintexts()), 12 - 1)  # 4 invoices x 3 kinds, "Acme Widgets" shared
        for (rj,) in self.store.conn.execute("SELECT record_json FROM invoices"):
            for p in self.plaintexts():
                self.assertNotIn(p, rj)
            self.assertRegex(json.loads(rj)["vendor_name"]["value"], r"^<NAME_\d{4}>$")

    def test_model_boundary_refuses_plaintext(self):
        v = Vault(self.store.conn)
        with self.assertRaises(PiiLeak):
            assert_model_safe({"note": "pay Acme Widgets"}, v)
        with self.assertRaises(PiiLeak):
            assert_model_safe({"note": "write to someone@else.example"}, v)
        assert_model_safe({"vendor": "<NAME_0001>"}, v)

    def test_tool_result_with_plaintext_never_leaves_the_layer(self):
        self.layer._search_policy = lambda _a: {"clause_id": "P-1", "text": "pay Cobalt Systems now"}
        with self.assertRaises(PiiLeak):
            self.layer.call("search_policy", {"clause_id": "P-1"})
        self.assertEqual(self.env.count("SELECT COUNT(*) FROM audit_events WHERE payload_json LIKE '%Cobalt%'"), 0)

    def test_reidentify_round_trip_and_tokens_are_stable(self):
        v = Vault(self.store.conn)
        tok = v.tokenise("vendor_name", "Acme Widgets")
        self.assertEqual(tok, v.tokenise("vendor_name", "Acme Widgets"))
        self.assertEqual(v.reidentify(tok), "Acme Widgets")

    def test_reidentify_is_reachable_only_from_the_human_path(self):
        users = sorted(p.name for p in (ROOT / "tools").glob("*.py") if "reidentify(" in p.read_text())
        self.assertEqual(users, ["cli.py", "pii.py"])

    def test_no_pii_in_tables_traces_or_logs_after_a_full_flow(self):
        with self.assertLogs("tools", level="INFO") as logs:
            for name, args in (("match_payments", {}), ("search_policy", {"clause_id": "P-8"}),
                               ("draft_journal_entry", draft_args(P_BIG, invoice_id="INV-0004", clause="P-8")),
                               ("queue_exception", {"payment_id": pid(P_AMBIG), "reason": "multiple_invoice_candidates",
                                                    "candidate_invoice_ids": ["INV-0001", "INV-0002"]})):
                self.layer.call(name, args)
        approve(self.store, 1, "maria", self.env.clock)
        assert_no_pii(self, self.store, Path(self.env.dir.name) / "trace.jsonl", "\n".join(logs.output))

    def test_scrub_filter_catches_a_logging_mistake(self):
        logger = logging.getLogger("tools.test_scrub")
        f = ScrubFilter(Vault(self.store.conn))
        logger.addFilter(f)
        try:
            with self.assertLogs("tools.test_scrub") as logs:
                logger.info("oops %s", "Acme Widgets")
            self.assertNotIn("Acme Widgets", logs.output[0])
        finally:
            logger.removeFilter(f)


def assert_no_pii(case: unittest.TestCase, store: Store, trace: Path, log_text: str) -> None:
    plain = Vault(store.conn).plaintexts()
    case.assertTrue(plain)
    email = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
    texts = {"trace": trace.read_text() if trace.exists() else "", "logs": log_text}
    for (table,) in store.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name != 'pii_vault'"):
        texts[table] = "\n".join(json.dumps(tuple(r)) for r in store.conn.execute(f"SELECT * FROM {table}"))
    for where, text in texts.items():
        for p in plain:
            case.assertNotIn(p, text, where)
        case.assertIsNone(email.search(text), where)


# ============================================================================ hygiene

class HygieneTests(unittest.TestCase):
    SOURCES = sorted((ROOT / "tools").glob("*.py"))

    def test_no_float_money_in_tools(self):
        for path in self.SOURCES:
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                self.assertFalse(isinstance(node, ast.Constant) and isinstance(node.value, float), f"{path.name}: float literal")
                self.assertFalse(isinstance(node, ast.Call) and getattr(node.func, "id", None) == "float", f"{path.name}: float()")
                if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                    right = node.right
                    self.assertTrue(isinstance(right, ast.Constant) and isinstance(right.value, str),
                                    f"{path.name}:{node.lineno}: true division")

    def test_system_under_test_never_names_the_hidden_records(self):
        """No code string in tools/ names invoices.json or truth.json, or imports the generator."""
        for path in self.SOURCES:
            tree = ast.parse(path.read_text())
            docstrings = {id(n.body[0].value) for n in ast.walk(tree)
                          if isinstance(n, (ast.Module, ast.FunctionDef, ast.ClassDef)) and n.body
                          and isinstance(n.body[0], ast.Expr) and isinstance(n.body[0].value, ast.Constant)}
            for node in ast.walk(tree):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in docstrings:
                    self.assertNotIn("invoices.json", node.value, path.name)
                    self.assertNotIn("truth.json", node.value, path.name)
                if isinstance(node, (ast.Import, ast.ImportFrom)):
                    mods = [a.name for a in node.names] + [getattr(node, "module", "") or ""]
                    self.assertFalse(any("generate" in m for m in mods), path.name)

    def test_no_wall_clock_or_uuid4(self):
        for path in self.SOURCES:
            src = path.read_text()
            for banned in ("datetime.now", "datetime.utcnow", "time.time(", "uuid4", "random."):
                self.assertNotIn(banned, src, f"{path.name}: {banned}")


# ============================================================================ generated data, end to end

@unittest.skipUnless(HAVE_DATA, "data/out not generated")
class EndToEndTests(unittest.TestCase):
    def run_cli(self, db: Path, *argv) -> str:
        out = io.StringIO()
        with redirect_stdout(out):
            code = cli.main(["--db", str(db), *argv])
        self.assertIn(code, (0, 2))
        return out.getvalue()

    def dump(self, db: Path) -> str:
        con = sqlite3.connect(db)
        try:
            return "\n".join(json.dumps([t, *map(list, con.execute(f"SELECT * FROM {t} ORDER BY 1, 2"))])
                             for t in ("transfers", "invoices", "pii_vault", "drafts", "queue", "audit_events",
                                       "checkpoints"))
        finally:
            con.close()

    def test_cli_close_is_deterministic_resumable_and_pii_free(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            dbs = [d / "one.db", d / "two.db"]
            for db in dbs:
                with self.assertLogs("tools", level="INFO") as logs:
                    out = self.run_cli(db, "run", "--data-dir", str(DATA), "--predictions", str(db.with_suffix(".jsonl")))
            self.assertIn("payments: 120", out)
            self.assertEqual(self.dump(dbs[0]), self.dump(dbs[1]))
            self.assertEqual(dbs[0].with_suffix(".jsonl").read_bytes(), dbs[1].with_suffix(".jsonl").read_bytes())

            # Every payment has exactly one active draft or one open exception, never both.
            con = sqlite3.connect(dbs[0])
            rows = con.execute(
                "SELECT p, (SELECT COUNT(*) FROM drafts d WHERE d.payment_id = p AND d.active = 1), "
                "(SELECT COUNT(*) FROM queue q WHERE q.payment_id = p AND q.kind = 'exception' AND q.status = 'open') "
                "FROM (SELECT tx_hash || ':' || log_index AS p FROM transfers)").fetchall()
            con.close()
            self.assertEqual(len(rows), 120)
            self.assertTrue(all(a + b == 1 for _, a, b in rows))

            # Rerunning is a no-op resume.
            before = self.dump(dbs[0])
            out = self.run_cli(dbs[0], "run", "--data-dir", str(DATA))
            self.assertIn("already done (resumed): 120", out)
            after = self.dump(dbs[0])
            strip = lambda s: [l for l in s.splitlines() if not l.startswith('["audit_events"')]
            self.assertEqual(strip(before), strip(after))

            # Approve one, reject one, then the report and queue still carry no PII.
            con = sqlite3.connect(dbs[0])
            ids = [r[0] for r in con.execute("SELECT queue_id FROM queue WHERE kind='approval' ORDER BY queue_id LIMIT 2")]
            con.close()
            self.assertIn("approved", self.run_cli(dbs[0], "approve", str(ids[0]), "--as", "maria"))
            self.assertIn("rejected", self.run_cli(dbs[0], "reject", str(ids[1]), "--as", "maria"))
            text = self.run_cli(dbs[0], "queue", "--all") + self.run_cli(dbs[0], "report")
            store = Store(dbs[0])
            try:
                assert_no_pii(self, store, dbs[0].with_suffix(".trace.jsonl"), "\n".join(logs.output) + text)
            finally:
                store.close()

    def test_interrupted_close_resumes_to_one_draft_per_payment(self):
        with tempfile.TemporaryDirectory() as d:
            db = Path(d) / "c.db"
            real = Store.fail_point
            hits = {"n": 0}

            def crash_on_40th(self, name):
                if name == "after_audit_insert":
                    hits["n"] += 1
                    if hits["n"] == 40:
                        raise SimulatedCrash(name)
                return real(self, name)

            Store.fail_point = crash_on_40th
            try:
                with self.assertRaises(SimulatedCrash):
                    self.run_cli(db, "run", "--data-dir", str(DATA))
            finally:
                Store.fail_point = real
            con = sqlite3.connect(db)
            done = con.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0]
            con.close()
            self.assertGreater(done, 0)
            self.assertLess(done, 120)
            out = self.run_cli(db, "run", "--data-dir", str(DATA))
            self.assertIn(f"already done (resumed): {done}", out)
            con = sqlite3.connect(db)
            try:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM checkpoints").fetchone()[0], 120)
                dupes = con.execute("SELECT COUNT(*) FROM (SELECT payment_id FROM drafts GROUP BY payment_id "
                                    "HAVING COUNT(*) > 1)").fetchone()[0]
                self.assertEqual(dupes, 0)
                self.assertEqual(con.execute("SELECT COUNT(*) FROM drafts WHERE active=1").fetchone()[0],
                                 con.execute("SELECT COUNT(DISTINCT payment_id) FROM drafts").fetchone()[0])
            finally:
                con.close()


if __name__ == "__main__":
    unittest.main()
