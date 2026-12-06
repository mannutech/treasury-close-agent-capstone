"""Shared deterministic journal renderer.

Every approach (A, B, C) calls ``render_entry`` to turn a *predicted* outcome
into a journal entry. No approach computes an entry amount itself, and no
model ever does arithmetic (PROBLEM_STATEMENT s5, s6). Integer base units only.

The entry records the cash that actually left the treasury, so its amount is
the transfer's ``amount_raw`` and its credit side is the treasury USDC
account. Accounts follow the frozen map in DECISIONS.md s5.3 (exact,
case-sensitive strings).
"""

from __future__ import annotations

from dataclasses import dataclass

from backbone.config import AUTO_DRAFT_LIMIT_RAW
from data.schemas import Transfer

CURRENCY = "USDC"
TREASURY_ACCOUNT = "USDC Treasury"

# Debit account per predicted outcome (DECISIONS.md s5.3). Credit is always the treasury.
DEBIT_ACCOUNT: dict[str, str] = {
    "matched": "Accounts Payable",
    "partial": "Accounts Payable",
    "chain_mismatch": "Accounts Payable",
    "overpayment": "Accounts Payable",
    "duplicate": "Accounts Payable",
    "missing_invoice": "Unapplied Payments",
}

OUTCOMES = tuple(DEBIT_ACCOUNT)


@dataclass(frozen=True)
class JournalEntry:
    debit_account: str
    credit_account: str
    amount_raw: int
    currency: str

    def as_dict(self) -> dict:
        return {
            "debit_account": self.debit_account,
            "credit_account": self.credit_account,
            "amount_raw": self.amount_raw,
            "currency": self.currency,
        }


def render_entry(outcome: str, transfer: Transfer) -> JournalEntry:
    """Render the draft entry for one payment from its predicted outcome."""
    if outcome not in DEBIT_ACCOUNT:
        raise ValueError(f"unknown outcome: {outcome!r}")
    amount = transfer.amount_raw
    if type(amount) is not int:  # bool and float both rejected
        raise TypeError(f"amount_raw must be int, got {type(amount).__name__}")
    return JournalEntry(
        debit_account=DEBIT_ACCOUNT[outcome],
        credit_account=TREASURY_ACCOUNT,
        amount_raw=amount,
        currency=CURRENCY,
    )


def requires_approval(outcome: str, entry: JournalEntry) -> bool:
    """P-8: any exception, or any entry above the P-7 limit, goes to approval."""
    return outcome != "matched" or entry.amount_raw > AUTO_DRAFT_LIMIT_RAW


def format_usdc(raw: int) -> str:
    """P-9 display: half-up to 2 decimals, thousands separators. Display only."""
    if type(raw) is not int:
        raise TypeError("format_usdc takes integer raw units")
    sign = "-" if raw < 0 else ""
    cents = (abs(raw) + 5_000) // 10_000  # 1 cent = 10_000 raw; half-up
    whole, frac = divmod(cents, 100)
    return f"{sign}{whole:,}.{frac:02d} USDC"
