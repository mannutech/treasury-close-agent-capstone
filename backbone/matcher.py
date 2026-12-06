"""Deterministic matching engine: approach A, and the shared backbone for B.

Match key (PROBLEM_STATEMENT s4): amount within the P-1 tolerance, plus payee
resolved through the vendor registry, plus a date window. There is no memo or
reference on an ERC-20 Transfer, so none is used.

Where the key is unique the engine decides and classifies by the clause table.
Where it is not, it ABSTAINS with the candidate set and a reason. It never
picks one candidate out of several.

Two passes, both order-independent:

1. **Tolerance pass.** For each payment, the in-tolerance invoices of its
   resolved vendor inside the date window. Exactly one gives a tentative link.
   When several payments link to the same invoice, the earliest is the
   original and each later one within the P-4 window is a ``duplicate``.
2. **Open-invoice pass.** A payment with no in-tolerance invoice is compared
   with its vendor's invoices that pass 1 left unsettled. Exactly one gives a
   link classified by P-2/P-3/P-5; none gives ``missing_invoice`` (P-6).

All amounts are integer base units. Nothing here uses floating point.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import Iterable

from backbone.chain import payment_id
from backbone.config import (
    AMOUNT_TOLERANCE_RAW,
    AUTO_DRAFT_LIMIT_RAW,
    DUPLICATE_WINDOW_SECONDS,
    MATCH_WINDOW_GRACE_DAYS,
)
from backbone.journal import format_usdc
from backbone.registry import VendorRegistry
from data.schemas import Invoice, Transfer

# Abstain reasons. Each one has its own hand-built fixture in tests/test_backbone.py.
PAYEE_NOT_IN_REGISTRY = "payee_not_in_registry"
SHARED_PAYOUT_ADDRESS = "shared_payout_address"
NEAR_DUPLICATE_PAYEE = "near_duplicate_payee"
MULTIPLE_INVOICE_CANDIDATES = "multiple_invoice_candidates"
MULTIPLE_OPEN_INVOICES = "multiple_open_invoices"
COMPETING_PAYMENTS = "competing_payments_for_open_invoice"
REPEAT_OUTSIDE_DUPLICATE_WINDOW = "repeat_payment_outside_duplicate_window"

ABSTAIN_REASONS = (
    PAYEE_NOT_IN_REGISTRY,
    SHARED_PAYOUT_ADDRESS,
    NEAR_DUPLICATE_PAYEE,
    MULTIPLE_INVOICE_CANDIDATES,
    MULTIPLE_OPEN_INVOICES,
    COMPETING_PAYMENTS,
    REPEAT_OUTSIDE_DUPLICATE_WINDOW,
)

# Invoice fields each decision relies on (names from PROBLEM_STATEMENT s3.2).
_LINK_FIELDS = ("amount", "vendor_id", "issue_date", "due_date")


@dataclass(frozen=True)
class Decision:
    payment_id: str
    tx_hash: str
    abstained: bool
    invoice_id: str | None = None
    outcome: str | None = None
    clause: str | None = None
    cited_tx_hashes: tuple[str, ...] = ()
    cited_invoice_fields: tuple[str, ...] = ()
    abstain_reason: str | None = None
    candidate_invoice_ids: tuple[str, ...] = ()
    resolved_vendor_ids: tuple[str, ...] = ()
    explanation: str = ""


@dataclass
class _Ctx:
    registry: VendorRegistry
    invoices_by_vendor: dict[str, list[Invoice]] = field(default_factory=dict)


def payment_date(t: Transfer) -> date:
    return datetime.fromtimestamp(t.timestamp, tz=timezone.utc).date()


def in_window(inv: Invoice, t: Transfer) -> bool:
    d = payment_date(t)
    start = date.fromisoformat(inv.issue_date)
    end = date.fromisoformat(inv.due_date) + timedelta(days=MATCH_WINDOW_GRACE_DAYS)
    return start <= d <= end


def in_tolerance(inv: Invoice, t: Transfer) -> bool:
    return abs(t.amount_raw - inv.amount) <= AMOUNT_TOLERANCE_RAW


def _order_key(t: Transfer) -> tuple:
    return (t.timestamp, t.block_number, t.log_index, t.tx_hash.lower())


def _ids(invs: Iterable[Invoice]) -> tuple[str, ...]:
    return tuple(sorted({i.invoice_id for i in invs}))


def _abstain(t: Transfer, reason: str, candidates: Iterable[Invoice], vendors: tuple[str, ...], why: str) -> Decision:
    cands = _ids(candidates)
    return Decision(
        payment_id=payment_id(t),
        tx_hash=t.tx_hash,
        abstained=True,
        cited_tx_hashes=(t.tx_hash,),
        abstain_reason=reason,
        candidate_invoice_ids=cands,
        resolved_vendor_ids=vendors,
        explanation=(
            f"ABSTAIN ({reason}): payment of {format_usdc(t.amount_raw)} to {t.to}. {why} "
            f"Candidates: {', '.join(cands) if cands else 'none'}."
        ),
    )


def _classify_link(t: Transfer, inv: Invoice, vendors: tuple[str, ...]) -> Decision:
    diff = t.amount_raw - inv.amount
    base = dict(
        payment_id=payment_id(t),
        tx_hash=t.tx_hash,
        abstained=False,
        invoice_id=inv.invoice_id,
        cited_tx_hashes=(t.tx_hash,),
        candidate_invoice_ids=(inv.invoice_id,),
        resolved_vendor_ids=vendors,
    )
    paid, owed = format_usdc(t.amount_raw), format_usdc(inv.amount)
    if inv.chain != t.chain_id:
        return Decision(
            **base,
            outcome="chain_mismatch",
            clause="P-5",
            cited_invoice_fields=("chain",) + _LINK_FIELDS,
            explanation=(
                f"Linked to {inv.invoice_id} on amount, payee and window. Invoice names chain "
                f"{inv.chain}; the observed payment is on chain {t.chain_id}. P-5: a field "
                f"mismatch only, not a claim that a payment exists on another chain."
            ),
        )
    if abs(diff) <= AMOUNT_TOLERANCE_RAW:
        clause = "P-8" if t.amount_raw > AUTO_DRAFT_LIMIT_RAW else "P-7"
        return Decision(
            **base,
            outcome="matched",
            clause=clause,
            cited_invoice_fields=_LINK_FIELDS,
            explanation=(
                f"Paid {paid} against {inv.invoice_id} for {owed}, within the P-1 tolerance. "
                + ("Above 10,000 USDC, so P-8 approval applies." if clause == "P-8" else "P-7 clean match.")
            ),
        )
    if diff < 0:
        return Decision(
            **base,
            outcome="partial",
            clause="P-2",
            cited_invoice_fields=_LINK_FIELDS,
            explanation=f"Paid {paid} against {inv.invoice_id} for {owed}: short by more than the P-1 tolerance (P-2).",
        )
    return Decision(
        **base,
        outcome="overpayment",
        clause="P-3",
        cited_invoice_fields=_LINK_FIELDS,
        explanation=f"Paid {paid} against {inv.invoice_id} for {owed}: over by more than the P-1 tolerance (P-3).",
    )


def _duplicate(t: Transfer, original: Transfer, inv: Invoice, vendors: tuple[str, ...]) -> Decision:
    return Decision(
        payment_id=payment_id(t),
        tx_hash=t.tx_hash,
        abstained=False,
        invoice_id=inv.invoice_id,
        outcome="duplicate",
        clause="P-4",
        cited_tx_hashes=(t.tx_hash, original.tx_hash),
        cited_invoice_fields=_LINK_FIELDS,
        candidate_invoice_ids=(inv.invoice_id,),
        resolved_vendor_ids=vendors,
        explanation=(
            f"Second payment of {format_usdc(t.amount_raw)} for {inv.invoice_id}, already paid by "
            f"{original.tx_hash} within the P-4 window of 10 days (P-4 duplicate, cash recovery)."
        ),
    )


def _missing(t: Transfer, vendors: tuple[str, ...]) -> Decision:
    return Decision(
        payment_id=payment_id(t),
        tx_hash=t.tx_hash,
        abstained=False,
        invoice_id=None,
        outcome="missing_invoice",
        clause="P-6",
        cited_tx_hashes=(t.tx_hash,),
        resolved_vendor_ids=vendors,
        explanation=(
            f"Payment of {format_usdc(t.amount_raw)} to registered vendor {', '.join(vendors)} with no "
            f"open invoice on file in the date window (P-6)."
        ),
    )


def match(transfers: Iterable[Transfer], invoices: Iterable[Invoice], registry: VendorRegistry) -> list[Decision]:
    """Decide or abstain on every payment. Returns decisions sorted by payment_id."""
    payments = sorted(transfers, key=_order_key)
    invoices = sorted(invoices, key=lambda i: i.invoice_id)
    by_vendor: dict[str, list[Invoice]] = {}
    for inv in invoices:
        by_vendor.setdefault(inv.vendor_id, []).append(inv)

    def windowed(vendor_ids: Iterable[str], t: Transfer) -> list[Invoice]:
        return [i for vid in sorted(vendor_ids) for i in by_vendor.get(vid, []) if in_window(i, t)]

    decisions: dict[str, Decision] = {}
    pass1: dict[str, list[Transfer]] = {}  # invoice_id -> payments linking to it
    pending: list[Transfer] = []
    vendors_of: dict[str, tuple[str, ...]] = {}

    # Pass 1: tolerance.
    for t in payments:
        pid = payment_id(t)
        resolved = registry.resolve(t.to)
        vendors_of[pid] = resolved
        if not resolved:
            cands = [i for i in invoices if i.pay_to_address.lower() == t.to.lower() and in_window(i, t)]
            decisions[pid] = _abstain(
                t, PAYEE_NOT_IN_REGISTRY, cands, resolved,
                "The payout address is not in the vendor registry, so the payee cannot be resolved.",
            )
            continue
        if len(resolved) > 1:
            window = windowed(resolved, t)
            cands = [i for i in window if in_tolerance(i, t)] or window
            decisions[pid] = _abstain(
                t, SHARED_PAYOUT_ADDRESS, cands, resolved,
                f"The payout address is registered to {len(resolved)} vendors ({', '.join(resolved)}).",
            )
            continue
        vid = resolved[0]
        siblings = registry.near_duplicates(vid)
        own = [i for i in windowed([vid], t) if in_tolerance(i, t)]
        sib = [i for i in windowed(siblings, t) if in_tolerance(i, t)]
        if sib:
            decisions[pid] = _abstain(
                t, NEAR_DUPLICATE_PAYEE, own + sib, resolved,
                f"Near-duplicate registry payees ({', '.join(sorted({vid} | siblings))}) both have invoices in tolerance.",
            )
        elif len(own) > 1:
            decisions[pid] = _abstain(
                t, MULTIPLE_INVOICE_CANDIDATES, own, resolved,
                f"{len(own)} invoices from {vid} are within tolerance and the date window.",
            )
        elif len(own) == 1:
            pass1.setdefault(own[0].invoice_id, []).append(t)
        else:
            pending.append(t)

    inv_by_id = {i.invoice_id: i for i in invoices}
    settled: set[str] = set()
    for inv_id in sorted(pass1):
        inv = inv_by_id[inv_id]
        group = sorted(pass1[inv_id], key=_order_key)
        original = group[0]
        settled.add(inv_id)
        decisions[payment_id(original)] = _classify_link(original, inv, vendors_of[payment_id(original)])
        for t in group[1:]:
            pid = payment_id(t)
            if t.timestamp - original.timestamp <= DUPLICATE_WINDOW_SECONDS:
                decisions[pid] = _duplicate(t, original, inv, vendors_of[pid])
            else:
                decisions[pid] = _abstain(
                    t, REPEAT_OUTSIDE_DUPLICATE_WINDOW, [inv], vendors_of[pid],
                    f"{inv_id} was already paid by {original.tx_hash} more than 10 days earlier, outside the P-4 window.",
                )

    # Pass 2: open invoices, for payments with nothing in tolerance.
    pass2: dict[str, list[Transfer]] = {}
    for t in pending:
        pid = payment_id(t)
        vid = vendors_of[pid][0]
        siblings = registry.near_duplicates(vid)
        own = [i for i in windowed([vid], t) if i.invoice_id not in settled]
        sib = [i for i in windowed(siblings, t) if i.invoice_id not in settled]
        if sib:
            decisions[pid] = _abstain(
                t, NEAR_DUPLICATE_PAYEE, own + sib, vendors_of[pid],
                f"No invoice in tolerance; near-duplicate registry payees ({', '.join(sorted({vid} | siblings))}) have open invoices.",
            )
        elif len(own) > 1:
            decisions[pid] = _abstain(
                t, MULTIPLE_OPEN_INVOICES, own, vendors_of[pid],
                f"No invoice in tolerance and {len(own)} open invoices from {vid} in the date window.",
            )
        elif len(own) == 1:
            pass2.setdefault(own[0].invoice_id, []).append(t)
        else:
            decisions[pid] = _missing(t, vendors_of[pid])

    for inv_id in sorted(pass2):
        inv = inv_by_id[inv_id]
        group = pass2[inv_id]
        if len(group) == 1:
            t = group[0]
            decisions[payment_id(t)] = _classify_link(t, inv, vendors_of[payment_id(t)])
            continue
        for t in group:
            decisions[payment_id(t)] = _abstain(
                t, COMPETING_PAYMENTS, [inv], vendors_of[payment_id(t)],
                f"{len(group)} out-of-tolerance payments compete for the one open invoice {inv_id}.",
            )

    return [decisions[k] for k in sorted(decisions)]
