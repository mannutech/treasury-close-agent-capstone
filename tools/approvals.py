"""The human approval path. Not a tool: the tool layer never imports this module.

An approval binds to one draft version: the queue item records the draft id,
its version and its fingerprint when it is created. ``approve`` re-checks all
three against the stored draft, recomputing the fingerprint from the bound
fields, so a draft edited in place after queueing (tampering) or superseded
by a newer version (stale) cannot be approved. ``approval_is_valid`` applies
the same check at any later time, so a tamper after approval also voids it.

Approving records a decision. It posts nothing and pays nothing.
"""

from __future__ import annotations

from dataclasses import dataclass

from tools.clock import Clock
from tools.layer import BOUND_FIELDS, fingerprint
from tools.storage import Store


@dataclass(frozen=True)
class Outcome:
    queue_id: int
    status: str  # approved | rejected | refused
    reason: str


def _draft_matches(store: Store, item) -> tuple[bool, str]:
    d = store.conn.execute("SELECT * FROM drafts WHERE draft_id=?", (item["draft_id"],)).fetchone()
    if d is None:
        return False, "draft missing"
    if not d["active"]:
        return False, "stale: the draft was superseded by a newer version"
    if d["version"] != item["bound_version"]:
        return False, "stale: the draft version changed"
    recomputed = fingerprint({k: d[k] for k in BOUND_FIELDS})
    if recomputed != d["fingerprint"] or recomputed != item["bound_fingerprint"]:
        return False, "tampered: a bound field no longer matches the approved version"
    return True, "ok"


def _decide(store: Store, queue_id: int, human: str, clock: Clock, decision: str) -> Outcome:
    if not human or not human.strip():
        raise ValueError("a named human decider is required")
    decider = "human:" + human.strip()
    with store.tx() as c:
        item = c.execute("SELECT * FROM queue WHERE queue_id=?", (queue_id,)).fetchone()
        now = clock.now()
        if item is None:
            return Outcome(queue_id, "refused", "no such queue item")
        if item["kind"] != "approval":
            reason = ("an exception has no draft to approve; it needs a drafted resolution first"
                      if item["kind"] == "exception" else "auto-drafted entries (P-7) need no approval")
            store.audit(c, now, decider, f"{decision}_refused", {"queue_id": queue_id, "why": reason},
                        payment_id=item["payment_id"])
            return Outcome(queue_id, "refused", reason)
        if item["status"] != "open":
            store.audit(c, now, decider, f"{decision}_refused", {"queue_id": queue_id, "why": f"item is {item['status']}"},
                        payment_id=item["payment_id"])
            return Outcome(queue_id, "refused", f"item is {item['status']}")
        ok, why = _draft_matches(store, item)
        if not ok:
            c.execute("UPDATE queue SET status='invalidated' WHERE queue_id=?", (queue_id,))
            store.audit(c, now, decider, f"{decision}_refused",
                        {"queue_id": queue_id, "why": why, "bound_version": item["bound_version"],
                         "bound_fingerprint": item["bound_fingerprint"]}, payment_id=item["payment_id"])
            return Outcome(queue_id, "refused", why)
        status = "approved" if decision == "approve" else "rejected"
        c.execute("UPDATE queue SET status=?, decided_at=?, decided_by=? WHERE queue_id=?",
                  (status, now, decider, queue_id))
        store.audit(c, now, decider, status,
                    {"queue_id": queue_id, "draft_id": item["draft_id"], "bound_version": item["bound_version"],
                     "bound_fingerprint": item["bound_fingerprint"]}, payment_id=item["payment_id"])
        return Outcome(queue_id, status, "ok")


def approve(store: Store, queue_id: int, human: str, clock: Clock) -> Outcome:
    return _decide(store, queue_id, human, clock, "approve")


def reject(store: Store, queue_id: int, human: str, clock: Clock) -> Outcome:
    return _decide(store, queue_id, human, clock, "reject")


def approval_is_valid(store: Store, payment_id: str) -> bool:
    """True iff the payment's active draft carries an approval bound to exactly
    its current version and fingerprint, and the stored fields still hash to it."""
    d = store.conn.execute("SELECT draft_id FROM drafts WHERE payment_id=? AND active=1", (payment_id,)).fetchone()
    if d is None:
        return False
    item = store.conn.execute(
        "SELECT * FROM queue WHERE draft_id=? AND kind='approval' AND status='approved'", (d["draft_id"],)
    ).fetchone()
    return item is not None and _draft_matches(store, item)[0]
