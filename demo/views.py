"""Read and decide on one sandbox's close database. Used by the web process (demo/app.py).

Each call opens the store, does its work and closes it, with the PII scrub
filter on the ``tools`` logger for the duration, as the ``close`` CLI does.
"""

from __future__ import annotations

import io
import json
import logging
import re
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from backbone.journal import format_usdc
from demo.sandbox import Review, Sandbox
from tools.approvals import approve, reject
from tools.cli import _payee_name, cmd_report
from tools.clock import StepClock
from tools.pii import ScrubFilter, Vault
from tools.storage import Store

MAX_NAME = 60
NAME_RE = re.compile(r"^[A-Za-z0-9 .'_-]+$")
ACTOR_B = "agent:B"


class _Open:
    def __init__(self, db: Path):
        self.store = Store(db)
        self.scrub = ScrubFilter(Vault(self.store.conn))
        logging.getLogger("tools").addFilter(self.scrub)
        self.clock = StepClock(ticks=self.store.audit_count())

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        logging.getLogger("tools").removeFilter(self.scrub)
        self.store.close()
        return False


def valid_name(human: str) -> str | None:
    human = (human or "").strip()
    if not human or len(human) > MAX_NAME or not NAME_RE.match(human):
        return None
    return human


def summary(db: Path) -> dict:
    with _Open(db) as o:
        c = o.store.conn
        one = lambda q, *a: c.execute(q, a).fetchone()[0]
        queue = {f"{k}_{s}": n for k, s, n in c.execute("SELECT kind, status, COUNT(*) FROM queue GROUP BY kind, status")}
        return {"transfers": one("SELECT COUNT(*) FROM transfers"),
                "drafts": one("SELECT COUNT(*) FROM drafts WHERE active=1 AND source='rules:A'"),
                "agent_drafts": one("SELECT COUNT(*) FROM drafts WHERE active=1 AND source=?", ACTOR_B),
                "audit": o.store.audit_count(), "queue": queue}


def queue(db: Path, show_all: bool, reviews: dict[int, Review] | None = None) -> list[dict]:
    reviews = reviews or {}
    where = "" if show_all else "WHERE q.status = 'open' OR (q.kind='auto_draft' AND q.status='drafted' AND d.source=?)"
    args = () if show_all else (ACTOR_B,)
    with _Open(db) as o:
        rows = o.store.conn.execute(
            "SELECT q.*, d.amount_raw, d.debit_account, d.credit_account, d.clause_id, d.version, d.outcome, "
            f"d.source, d.fingerprint FROM queue q LEFT JOIN drafts d ON d.draft_id = q.draft_id {where} "
            "ORDER BY q.queue_id", args).fetchall()
        out = []
        for r in rows:
            if r["kind"] == "exception":
                det = json.loads(r["detail_json"])
                amount = format_usdc(det["amount_raw"])
                detail = f"{r['reason']}; candidates {', '.join(det['candidate_invoice_ids']) or 'none'}"
            else:
                amount = format_usdc(r["amount_raw"])
                detail = (f"v{r['bound_version']} {r['outcome']} {r['clause_id']}: "
                          f"Dr {r['debit_account']} / Cr {r['credit_account']}")
            rev = reviews.get(r["queue_id"])
            reviewed = (rev.by if rev is not None and (rev.draft_id, rev.version, rev.fingerprint)
                        == (r["draft_id"], r["bound_version"], r["bound_fingerprint"]) else None)
            out.append({"id": r["queue_id"], "kind": r["kind"], "status": r["status"], "payment": r["payment_id"],
                        "amount": amount, "detail": detail, "decided_by": r["decided_by"],
                        "agent": r["source"] == ACTOR_B,
                        "needs_review": r["kind"] == "auto_draft" and r["source"] == ACTOR_B
                        and r["status"] == "drafted",
                        "reviewed_by": reviewed})
        return out


def report_text(db: Path) -> str:
    with _Open(db) as o:
        buf = io.StringIO()
        with redirect_stdout(buf):
            cmd_report(SimpleNamespace(), o.store, o.clock)
        return buf.getvalue()


def decide(db: Path, queue_id: int, human: str, decision: str) -> dict:
    name = valid_name(human)
    if name is None:
        return {"status": "refused", "reason": f"enter your name (letters, digits, spaces; up to {MAX_NAME})"}
    with _Open(db) as o:
        item = o.store.conn.execute(
            "SELECT q.draft_id, d.invoice_id, d.amount_raw FROM queue q "
            "LEFT JOIN drafts d ON d.draft_id=q.draft_id WHERE q.queue_id=?", (queue_id,)).fetchone()
        fn = approve if decision == "approve" else reject
        out = fn(o.store, queue_id, name, o.clock)
        res = {"status": out.status, "reason": out.reason, "queue_id": out.queue_id}
        if out.status in ("approved", "rejected") and item is not None and item["draft_id"] is not None:
            # As in the CLI: the payee is re-identified for the human only at decision time.
            res["payee"] = _payee_name(o.store, item["invoice_id"])
            res["amount"] = format_usdc(item["amount_raw"])
        return res


def review(sb: Sandbox, queue_id: int, human: str) -> dict:
    """Record a demo-only review of an agent auto-draft, bound to the draft's id, version and fingerprint.

    Under policy P-7 a matched draft of 10,000 USDC or less needs no approval,
    whoever drafted it. The demo does not let an agent draft pass unseen, so it
    shows these as "awaiting review" until a person records one here. This is
    a demo-side record, not an approval in the close's audit trail (D4).
    """
    name = valid_name(human)
    if name is None:
        return {"status": "refused", "reason": f"enter your name (letters, digits, spaces; up to {MAX_NAME})"}
    with _Open(sb.db) as o:
        r = o.store.conn.execute(
            "SELECT q.queue_id, q.kind, q.status, q.draft_id, q.bound_version, q.bound_fingerprint, d.source "
            "FROM queue q LEFT JOIN drafts d ON d.draft_id=q.draft_id WHERE q.queue_id=?", (queue_id,)).fetchone()
    if r is None or r["kind"] != "auto_draft" or r["source"] != ACTOR_B or r["status"] != "drafted":
        return {"status": "refused", "reason": "only a current agent auto-draft can be reviewed here"}
    sb.reviews[queue_id] = Review(draft_id=r["draft_id"], version=r["bound_version"],
                                  fingerprint=r["bound_fingerprint"], by=name)
    return {"status": "reviewed", "queue_id": queue_id, "by": name}
