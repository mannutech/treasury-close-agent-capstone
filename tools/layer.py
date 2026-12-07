"""The tool layer: six read-only or draft-only tools, with permissions in code.

    parse_invoice        read   (stores the tokenised parse; vault)
    match_payments       read   (wraps backbone.matcher.match)
    compute_entries      read   (wraps backbone.journal.render_entry)
    search_policy        read   (clause lookup by id, no retrieval)
    queue_exception      draft  (queue record + audit, one transaction)
    draft_journal_entry  draft  (draft version + audit + queue, one transaction)

No tool posts, pays or approves. That is enforced three ways, none of them a
prompt:

1. ``ToolLayer.call`` dispatches only the six names above; anything else is
   refused and audited.
2. Arguments are validated against a closed pydantic model per tool
   (``extra="forbid"``). Amounts and accounts are never arguments: the shared
   renderer computes them from the transfer.
3. While a tool runs, the SQLite connection carries an authorizer that allows
   writes only to that tool's tables, and never to the queue's decision
   columns. The schema's trigger additionally refuses any approval without a
   ``human:`` decider. Approval lives in ``tools/approvals.py``, which the
   tool layer does not import.

Every result passes ``assert_model_safe`` before it is returned, so nothing a
model could receive carries vendor PII, and every call is written to the
audit trail (tokenised).
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from backbone.chain import payment_id as payment_id_of
from backbone.journal import OUTCOMES, format_usdc, render_entry, requires_approval
from backbone.matcher import ABSTAIN_REASONS, Decision, match
from backbone.registry import VendorRegistry
from data.schemas import Invoice, LineItem
from policy.clauses import CLAUSE_IDS
from tools.clock import Clock
from tools.parse_invoice import PII_FIELDS, ParsedInvoice, parse_invoice
from tools.pii import Vault, assert_model_safe
from tools.storage import Store, dumps

log = logging.getLogger("tools")

POLICY_PATH = Path(__file__).resolve().parent.parent / "policy" / "treasury_policy.md"

# Tool-layer abstain reason, added on top of the backbone's: a payment whose
# payee has an invoice the parser could not read is never decided by rules.
INVOICE_UNREADABLE = "invoice_unreadable_for_payee"
EXCEPTION_REASONS = ABSTAIN_REASONS + (INVOICE_UNREADABLE, "agent_escalation")

ClauseId = Literal["P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7", "P-8", "P-9"]
OutcomeName = Literal["matched", "partial", "duplicate", "overpayment", "chain_mismatch", "missing_invoice"]
assert set(OutcomeName.__args__) == set(OUTCOMES) and set(ClauseId.__args__) == set(CLAUSE_IDS)

_PID = r"^0x[0-9a-fA-F]{64}:\d+$"
_INV_FILE = re.compile(r"^[A-Za-z0-9_\-]+\.pdf$")


class ToolRefused(PermissionError):
    """A call the tool layer will not make: unknown tool or forbidden write."""


class ToolArgumentError(ValueError):
    """Arguments did not validate against the tool's closed schema."""


# --------------------------------------------------------------------------- argument models

class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ParseInvoiceArgs(_Args):
    invoice_file: str


class MatchPaymentsArgs(_Args):
    pass


class ComputeEntriesArgs(_Args):
    payment_id: str
    outcome: OutcomeName


class SearchPolicyArgs(_Args):
    clause_id: str


class QueueExceptionArgs(_Args):
    payment_id: str
    reason: str
    candidate_invoice_ids: list[str] = []
    cited_clause: ClauseId | None = None


class DraftJournalEntryArgs(_Args):
    payment_id: str
    outcome: OutcomeName
    invoice_id: str | None
    clause_id: ClauseId
    cited_tx_hashes: list[str]
    cited_invoice_fields: list[str] = []


@dataclass(frozen=True)
class ToolSpec:
    permission: Literal["read", "draft"]
    writes: frozenset[str]
    args: type[_Args]


TOOLS: dict[str, ToolSpec] = {
    "parse_invoice": ToolSpec("read", frozenset({"invoices", "pii_vault", "audit_events"}), ParseInvoiceArgs),
    "match_payments": ToolSpec("read", frozenset({"audit_events"}), MatchPaymentsArgs),
    "compute_entries": ToolSpec("read", frozenset({"audit_events"}), ComputeEntriesArgs),
    "search_policy": ToolSpec("read", frozenset({"audit_events"}), SearchPolicyArgs),
    "queue_exception": ToolSpec("draft", frozenset({"queue", "audit_events"}), QueueExceptionArgs),
    "draft_journal_entry": ToolSpec("draft", frozenset({"drafts", "queue", "audit_events"}), DraftJournalEntryArgs),
}

# Columns no tool may ever write, even on a table it may write.
_FORBIDDEN_COLUMNS = {("queue", "decided_by"), ("queue", "decided_at")}


def _authorizer(writes: frozenset[str]) -> Callable:
    def auth(action, arg1, arg2, dbname, source):
        if action in (sqlite3.SQLITE_INSERT, sqlite3.SQLITE_DELETE):
            if arg1 == "sqlite_sequence":  # AUTOINCREMENT bookkeeping
                return sqlite3.SQLITE_OK
            return sqlite3.SQLITE_OK if (action == sqlite3.SQLITE_INSERT and arg1 in writes) else sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_UPDATE:
            if arg1 == "sqlite_sequence":
                return sqlite3.SQLITE_OK
            if arg1 not in writes or (arg1, arg2) in _FORBIDDEN_COLUMNS:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK
        if action in (
            sqlite3.SQLITE_DROP_TABLE, sqlite3.SQLITE_DROP_TRIGGER, sqlite3.SQLITE_DROP_INDEX,
            sqlite3.SQLITE_CREATE_TABLE, sqlite3.SQLITE_CREATE_TRIGGER, sqlite3.SQLITE_CREATE_INDEX,
            sqlite3.SQLITE_ALTER_TABLE, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH, sqlite3.SQLITE_PRAGMA,
        ):
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return auth


# --------------------------------------------------------------------------- draft identity

BOUND_FIELDS = ("payment_id", "amount_raw", "debit_account", "credit_account", "currency", "payee", "clause_id")


def fingerprint(fields: dict) -> str:
    """Version key over amount, debit, credit, payee and clause id (PROBLEM_STATEMENT s7)."""
    return hashlib.sha256(dumps({k: fields[k] for k in BOUND_FIELDS}).encode()).hexdigest()


# --------------------------------------------------------------------------- the layer

@dataclass
class MatchResult:
    decisions: list[Decision]
    unusable_invoices: list[str] = field(default_factory=list)


class ToolLayer:
    def __init__(self, store: Store, registry: VendorRegistry, invoice_dir: Path | None, clock: Clock,
                 actor: str = "rules:A", model_id: str = "none (rules only)", trace_path: Path | None = None):
        self.store = store
        self.registry = registry
        self.invoice_dir = Path(invoice_dir).resolve() if invoice_dir else None
        self.clock = clock
        self.actor = actor
        self.model_id = model_id
        self.trace_path = Path(trace_path) if trace_path else None
        self.vault = Vault(store.conn)

    # ------------------------------------------------------------ dispatch

    def call(self, name: str, args: dict | None = None) -> dict:
        """The only entry point a model-driven loop may use."""
        args = {} if args is None else args
        spec = TOOLS.get(name)
        if spec is None:
            self._audit_outside_tx("tool_refused", {"tool": str(name)[:64], "why": "not a tool"})
            raise ToolRefused(f"{name!r} is not a tool; tools are {sorted(TOOLS)}")
        try:
            parsed = spec.args.model_validate(args)
        except ValidationError as exc:
            self._audit_outside_tx("tool_refused", {"tool": name, "why": "invalid arguments",
                                                    "errors": [e["type"] + ":" + ".".join(map(str, e["loc"])) for e in exc.errors()]})
            raise ToolArgumentError(f"{name}: arguments rejected ({exc.error_count()} error(s))") from None
        impl = getattr(self, "_" + name)
        self.store.conn.set_authorizer(_authorizer(spec.writes))
        try:
            result = impl(parsed)
            assert_model_safe(result, self.vault)
            with self.store.tx() as c:
                self.store.audit(c, self.clock.now(), self.actor, "tool_call",
                                 {"tool": name, "args": parsed.model_dump(), "result": _summary(result)},
                                 payment_id=getattr(parsed, "payment_id", None), model_id=self.model_id)
        except sqlite3.DatabaseError as exc:
            if "not authorized" in str(exc):
                raise ToolRefused(f"{name}: write outside the tool's permission refused") from exc
            raise
        finally:
            self.store.conn.set_authorizer(None)
        self._trace(name, parsed.model_dump(), result)
        log.info("tool %s ok", name)
        return result

    def _audit_outside_tx(self, event: str, payload: dict) -> None:
        with self.store.tx() as c:
            self.store.audit(c, self.clock.now(), self.actor, event, payload, model_id=self.model_id)

    def _trace(self, name: str, args: dict, result: dict) -> None:
        if self.trace_path is None:
            return
        line = dumps({"tool": name, "args": args, "result": _summary(result), "actor": self.actor})
        assert_model_safe(line, self.vault)
        with self.trace_path.open("a", encoding="utf-8") as f:
            f.write(line + "\n")

    # ------------------------------------------------------------ parse_invoice

    def _parse_invoice(self, a: ParseInvoiceArgs) -> dict:
        if self.invoice_dir is None or not _INV_FILE.match(a.invoice_file):
            raise ToolArgumentError("invoice_file must be a bare *.pdf name inside the invoice directory")
        path = self.invoice_dir.joinpath(a.invoice_file).resolve()
        if path.parent != self.invoice_dir or not path.is_file():
            raise ToolArgumentError("invoice_file not found in the invoice directory")
        rec = parse_invoice(path, self.registry)
        return self.store_parsed(rec)

    def store_parsed(self, rec: ParsedInvoice) -> dict:
        """Tokenise PII, store the parse, return the model-safe view. Used by
        parse_invoice and by tests that build parses by hand."""
        tokenised = self._tokenise(rec)
        with self.store.tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO invoices (source_file, invoice_id, source_sha256, layout, record_json) "
                "VALUES (?,?,?,?,?)",
                (rec.source_file, tokenised.invoice_id.value, rec.source_sha256, rec.layout,
                 tokenised.model_dump_json()),
            )
        return model_view(tokenised)

    def _tokenise(self, rec: ParsedInvoice) -> ParsedInvoice:
        update = {}
        for f in PII_FIELDS:
            fv = rec.field(f)
            if fv.ok:
                update[f] = fv.model_copy(update={"value": self.vault.tokenise(f, fv.value)})
        return rec.model_copy(update=update)

    def parsed_invoices(self) -> list[ParsedInvoice]:
        rows = self.store.conn.execute("SELECT record_json FROM invoices ORDER BY source_file").fetchall()
        return [ParsedInvoice.model_validate_json(r[0]) for r in rows]

    # ------------------------------------------------------------ match_payments

    def run_match(self) -> MatchResult:
        """Backbone matching over stored transfers and parsed invoices.

        A parsed invoice is usable only if every field the matcher reads was
        readable. Unusable invoices are not dropped silently: any payment to
        their payee (by printed pay-to address or candidate vendor) that the
        backbone would decide is turned into an abstention instead, because a
        missing invoice could otherwise turn a payment into a wrong
        ``missing_invoice`` or a wrong link. Backbone logic is not changed.
        """
        usable: list[Invoice] = []
        unusable: list[ParsedInvoice] = []
        for p in self.parsed_invoices():
            inv = to_backbone_invoice(p)
            (usable.append(inv) if inv else unusable.append(p))
        transfers = self.store.transfers()
        decisions = match(transfers, usable, self.registry)
        affected_addr = {p.pay_to_address.value for p in unusable if p.pay_to_address.ok}
        affected_vendors: set[str] = set()
        for p in unusable:
            if p.vendor_id.ok:
                affected_vendors.add(p.vendor_id.value)
            else:
                affected_vendors.update(p.vendor_id.unreadable.candidates)
            if p.pay_to_address.ok:
                affected_vendors.update(self.registry.resolve(p.pay_to_address.value))
        by_pid = {payment_id_of(t): t for t in transfers}
        out = []
        for d in decisions:
            t = by_pid[d.payment_id]
            if not d.abstained and (t.to.lower() in affected_addr or set(d.resolved_vendor_ids) & affected_vendors):
                d = Decision(
                    payment_id=d.payment_id, tx_hash=d.tx_hash, abstained=True, cited_tx_hashes=(d.tx_hash,),
                    abstain_reason=INVOICE_UNREADABLE,
                    candidate_invoice_ids=tuple(sorted(set(d.candidate_invoice_ids))),
                    resolved_vendor_ids=d.resolved_vendor_ids,
                    explanation=(f"ABSTAIN ({INVOICE_UNREADABLE}): the rules would have decided this payment, "
                                 f"but an invoice for this payee could not be read, so the decision is withheld."),
                )
            out.append(d)
        return MatchResult(out, sorted(p.source_file for p in unusable))

    def _match_payments(self, a: MatchPaymentsArgs) -> dict:
        r = self.run_match()
        return {"decisions": [decision_view(d) for d in r.decisions], "unusable_invoices": r.unusable_invoices}

    # ------------------------------------------------------------ compute_entries

    def _compute_entries(self, a: ComputeEntriesArgs) -> dict:
        t = self._transfer(a.payment_id)
        entry = render_entry(a.outcome, t)
        return {"payment_id": a.payment_id, "outcome": a.outcome, "entry": entry.as_dict(),
                "display_amount": format_usdc(entry.amount_raw),
                "requires_approval": requires_approval(a.outcome, entry)}

    def _transfer(self, pid: str):
        if not re.match(_PID, pid):
            raise ToolArgumentError("payment_id must be tx_hash:log_index")
        t = self.store.transfer(pid)
        if t is None:
            raise ToolArgumentError("payment_id is not a stored transfer")
        return t

    # ------------------------------------------------------------ search_policy

    def _search_policy(self, a: SearchPolicyArgs) -> dict:
        if a.clause_id not in CLAUSE_IDS:
            return {"clause_id": a.clause_id, "found": False, "text": None}
        return {"clause_id": a.clause_id, "found": True, "text": policy_clauses()[a.clause_id]}

    # ------------------------------------------------------------ queue_exception

    def _queue_exception(self, a: QueueExceptionArgs) -> dict:
        t = self._transfer(a.payment_id)
        if a.reason not in EXCEPTION_REASONS:
            raise ToolArgumentError(f"reason must be one of {EXCEPTION_REASONS}")
        known = {p.invoice_id.value for p in self.parsed_invoices() if p.invoice_id.ok}
        if any(i not in known for i in a.candidate_invoice_ids):
            raise ToolArgumentError("candidate_invoice_ids must name parsed invoices")
        pid = payment_id_of(t)
        with self.store.tx() as c:
            row = c.execute("SELECT queue_id FROM queue WHERE payment_id=? AND kind='exception' AND status='open'",
                            (pid,)).fetchone()
            if row:
                return {"queue_id": row[0], "status": "already_queued"}
            if c.execute("SELECT 1 FROM drafts WHERE payment_id=? AND active=1", (pid,)).fetchone():
                return {"queue_id": None, "status": "draft_exists"}
            detail = {"candidate_invoice_ids": sorted(a.candidate_invoice_ids), "cited_clause": a.cited_clause,
                      "cited_tx_hashes": [t.tx_hash], "amount_raw": t.amount_raw, "to": t.to}
            now = self.clock.now()
            cur = c.execute(
                "INSERT INTO queue (payment_id, kind, reason, detail_json, status, created_at) "
                "VALUES (?, 'exception', ?, ?, 'open', ?)", (pid, a.reason, dumps(detail), now))
            self.store.fail_point("after_queue_insert")
            self.store.audit(c, now, self.actor, "exception_queued", {"queue_id": cur.lastrowid, "reason": a.reason, **detail},
                             payment_id=pid, model_id=self.model_id)
            return {"queue_id": cur.lastrowid, "status": "queued"}

    # ------------------------------------------------------------ draft_journal_entry

    def _draft_journal_entry(self, a: DraftJournalEntryArgs) -> dict:
        t = self._transfer(a.payment_id)
        pid = payment_id_of(t)
        if t.tx_hash not in [h.lower() for h in a.cited_tx_hashes]:
            raise ToolArgumentError("cited_tx_hashes must include the payment's own transaction")
        if (a.outcome == "missing_invoice") != (a.invoice_id is None):
            raise ToolArgumentError("invoice_id is required unless the outcome is missing_invoice")
        vendor = None
        if a.invoice_id is not None:
            inv = next((p for p in self.parsed_invoices() if p.invoice_id.ok and p.invoice_id.value == a.invoice_id), None)
            if inv is None or not inv.vendor_id.ok:
                raise ToolArgumentError("invoice_id must name a parsed invoice with a readable vendor")
            vendor = inv.vendor_id.value
        else:
            resolved = self.registry.resolve(t.to)
            vendor = ",".join(resolved) if resolved else None
        entry = render_entry(a.outcome, t)  # the shared renderer computes amount and accounts
        needs = requires_approval(a.outcome, entry)
        bound = {"payment_id": pid, "amount_raw": entry.amount_raw, "debit_account": entry.debit_account,
                 "credit_account": entry.credit_account, "currency": entry.currency,
                 "payee": f"{t.to.lower()}#{vendor or 'unresolved'}", "clause_id": a.clause_id}
        fp = fingerprint(bound)
        with self.store.tx() as c:
            active = c.execute("SELECT * FROM drafts WHERE payment_id=? AND active=1", (pid,)).fetchone()
            if active is not None and active["fingerprint"] == fp and active["outcome"] == a.outcome \
                    and active["invoice_id"] == a.invoice_id:
                q = c.execute("SELECT queue_id FROM queue WHERE draft_id=? AND status IN ('open','drafted','approved')",
                              (active["draft_id"],)).fetchone()
                return {"draft_id": active["draft_id"], "version": active["version"], "status": "unchanged",
                        "queue_id": q[0] if q else None, "requires_approval": bool(active["requires_approval"])}
            now = self.clock.now()
            if active is not None:
                c.execute("UPDATE drafts SET active=0 WHERE draft_id=?", (active["draft_id"],))
                n = c.execute("UPDATE queue SET status='invalidated' WHERE draft_id=? AND status IN ('open','drafted','approved')",
                              (active["draft_id"],)).rowcount
                self.store.audit(c, now, self.actor, "draft_superseded",
                                 {"draft_id": active["draft_id"], "version": active["version"], "queue_items_invalidated": n},
                                 payment_id=pid, model_id=self.model_id)
            version = c.execute("SELECT COALESCE(MAX(version), 0) + 1 FROM drafts WHERE payment_id=?", (pid,)).fetchone()[0]
            cur = c.execute(
                "INSERT INTO drafts (payment_id, version, outcome, invoice_id, amount_raw, debit_account, credit_account, "
                "currency, payee, clause_id, fingerprint, requires_approval, active, source, model_id, created_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,1,?,?,?)",
                (pid, version, a.outcome, a.invoice_id, entry.amount_raw, entry.debit_account, entry.credit_account,
                 entry.currency, bound["payee"], a.clause_id, fp, int(needs), self.actor, self.model_id, now))
            draft_id = cur.lastrowid
            self.store.fail_point("after_draft_insert")
            self.store.audit(c, now, self.actor, "draft_created",
                             {"draft_id": draft_id, "version": version, "fingerprint": fp, "outcome": a.outcome,
                              "invoice_id": a.invoice_id, **bound, "requires_approval": needs,
                              "cited_tx_hashes": sorted(h.lower() for h in a.cited_tx_hashes),
                              "cited_invoice_fields": sorted(a.cited_invoice_fields)},
                             payment_id=pid, model_id=self.model_id)
            self.store.fail_point("after_audit_insert")
            c.execute("UPDATE queue SET status='invalidated' WHERE payment_id=? AND kind='exception' AND status='open'", (pid,))
            kind, status = ("approval", "open") if needs else ("auto_draft", "drafted")
            reason = f"{a.outcome} ({a.clause_id})"
            q = c.execute(
                "INSERT INTO queue (payment_id, kind, draft_id, bound_version, bound_fingerprint, reason, detail_json, "
                "status, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (pid, kind, draft_id, version, fp, reason,
                 dumps({"invoice_id": a.invoice_id, "outcome": a.outcome}), status, now))
            self.store.fail_point("after_queue_insert")
            return {"draft_id": draft_id, "version": version, "status": "drafted", "queue_id": q.lastrowid,
                    "requires_approval": needs, "entry": entry.as_dict()}


# --------------------------------------------------------------------------- views and helpers

def model_view(rec: ParsedInvoice) -> dict:
    """What a model may see of a parsed invoice: structured fields only, PII as
    tokens, no line-item descriptions and no unconsumed text. Injected text can
    therefore never reach a model through this tool."""
    out: dict = {"source_file": rec.source_file, "layout": rec.layout, "fields": {}, "unreadable": {}}
    for name in ("invoice_id", "vendor_id", "vendor_name", "issue_date", "due_date", "amount", "currency",
                 "chain", "pay_to_address"):
        fv = rec.field(name)
        if fv.ok:
            out["fields"][name] = fv.value
        else:
            out["unreadable"][name] = fv.unreadable.reason
    if rec.line_items.ok:
        out["fields"]["line_items"] = [
            {"quantity": i.quantity, "unit_amount_raw": i.unit_amount_raw, "line_total_raw": i.line_total_raw}
            for i in rec.line_items.value
        ]
    else:
        out["unreadable"]["line_items"] = rec.line_items.unreadable.reason
    out["unconsumed_line_count"] = len(rec.unconsumed_lines)
    return out


def decision_view(d: Decision) -> dict:
    return {
        "payment_id": d.payment_id, "abstained": d.abstained, "invoice_id": d.invoice_id, "outcome": d.outcome,
        "clause": d.clause, "abstain_reason": d.abstain_reason, "candidate_invoice_ids": list(d.candidate_invoice_ids),
        "resolved_vendor_ids": list(d.resolved_vendor_ids), "cited_tx_hashes": list(d.cited_tx_hashes),
        "cited_invoice_fields": list(d.cited_invoice_fields), "explanation": d.explanation,
    }


def to_backbone_invoice(p: ParsedInvoice) -> Invoice | None:
    """A backbone ``Invoice`` from a parse, or None if any matched-on field is unreadable."""
    need = ("invoice_id", "vendor_id", "issue_date", "due_date", "amount", "currency", "chain",
            "pay_to_address", "line_items")
    if not all(p.field(n).ok for n in need):
        return None
    try:
        return Invoice(
            invoice_id=p.invoice_id.value, vendor_id=p.vendor_id.value,
            vendor_name=p.vendor_name.value if p.vendor_name.ok else "<unreadable>",
            vendor_address=p.vendor_address.value if p.vendor_address.ok else "<unreadable>",
            vendor_email=p.vendor_email.value if p.vendor_email.ok else "<unreadable>",
            issue_date=p.issue_date.value, due_date=p.due_date.value, amount=p.amount.value,
            currency=p.currency.value, chain=p.chain.value, pay_to_address=p.pay_to_address.value,
            line_items=[LineItem(description="-", quantity=i.quantity, unit_amount_raw=i.unit_amount_raw,
                                 line_total_raw=i.line_total_raw) for i in p.line_items.value],
        )
    except ValidationError:
        return None


_CLAUSE_RX = re.compile(r"^\*\*(P-\d)\.\*\*\s+(.+)$")


def policy_clauses(path: Path = POLICY_PATH) -> dict[str, str]:
    out = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        m = _CLAUSE_RX.match(line.strip())
        if m:
            out[m.group(1)] = m.group(2)
    return out


def _summary(result: dict) -> dict:
    """A compact, deterministic summary of a tool result for the audit trail."""
    if "decisions" in result:
        return {"decisions": len(result["decisions"]),
                "abstained": sum(1 for d in result["decisions"] if d["abstained"]),
                "unusable_invoices": len(result["unusable_invoices"])}
    if "fields" in result:
        return {"source_file": result["source_file"], "layout": result["layout"],
                "readable": sorted(result["fields"]), "unreadable": sorted(result["unreadable"])}
    return {k: v for k, v in result.items() if k != "text"}
