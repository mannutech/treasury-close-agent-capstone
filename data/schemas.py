"""Pydantic v2 models for the synthetic treasury-close dataset.

The TruthRecord fields match PROBLEM_STATEMENT section 3.5 field for field.
All money fields are integer USDC base units (6 decimals). No floats.
"""

from __future__ import annotations

from enum import Enum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _reject_float(value: object, field_name: str) -> None:
    if isinstance(value, float):
        raise TypeError(f"{field_name} must be an integer raw unit, not float: {value!r}")


class Outcome(str, Enum):
    matched = "matched"
    partial = "partial"
    duplicate = "duplicate"
    overpayment = "overpayment"
    chain_mismatch = "chain_mismatch"
    missing_invoice = "missing_invoice"


class Vendor(BaseModel):
    """Vendor registry record (PROBLEM_STATEMENT section 3.3)."""

    model_config = ConfigDict(extra="forbid")

    vendor_id: str
    canonical_name: str
    payout_addresses: list[str]


class LineItem(BaseModel):
    """One invoice line. Quantity and amounts are integers; no floats."""

    model_config = ConfigDict(extra="forbid")

    description: str
    quantity: int
    unit_amount_raw: int
    line_total_raw: int

    @field_validator("quantity", "unit_amount_raw", "line_total_raw", mode="before")
    @classmethod
    def _no_float_money(cls, value: object) -> object:
        _reject_float(value, "line item numeric field")
        return value

    @model_validator(mode="after")
    def _line_total_agrees(self) -> "LineItem":
        expected = self.quantity * self.unit_amount_raw
        if self.line_total_raw != expected:
            raise ValueError(
                f"line_total_raw {self.line_total_raw} != quantity * unit_amount_raw ({expected})"
            )
        if self.quantity <= 0 or self.unit_amount_raw < 0 or self.line_total_raw < 0:
            raise ValueError("quantity must be positive and amounts must be non-negative")
        return self


class Invoice(BaseModel):
    """Hidden structured record behind each invoice PDF (PROBLEM_STATEMENT section 3.2)."""

    model_config = ConfigDict(extra="forbid")

    invoice_id: str
    vendor_id: str
    vendor_name: str
    vendor_address: str
    vendor_email: str
    issue_date: str
    due_date: str
    amount: int  # integer raw units, 6 decimals
    currency: Literal["USDC"]
    chain: int  # comparable to Transfer.chain_id
    pay_to_address: str
    line_items: list[LineItem]

    @field_validator("amount", "chain", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        _reject_float(value, "invoice numeric field")
        return value

    @model_validator(mode="after")
    def _amount_equals_lines(self) -> "Invoice":
        if self.amount != sum(item.line_total_raw for item in self.line_items):
            raise ValueError(
                f"{self.invoice_id}: amount {self.amount} != sum of line items"
            )
        if self.amount < 0:
            raise ValueError("invoice amount must be non-negative")
        return self


class Transfer(BaseModel):
    """Synthetic ERC-20 Transfer log record (PROBLEM_STATEMENT section 3.1)."""

    model_config = ConfigDict(extra="forbid")

    tx_hash: str
    block_number: int
    timestamp: int  # unix seconds, UTC
    chain_id: int
    token: str
    from_: str = Field(serialization_alias="from", validation_alias="from")
    to: str
    amount_raw: int
    log_index: int

    @field_validator("block_number", "timestamp", "chain_id", "amount_raw", "log_index", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        _reject_float(value, "transfer numeric field")
        return value

    @model_validator(mode="after")
    def _non_negative(self) -> "Transfer":
        if self.amount_raw < 0 or self.block_number < 0 or self.timestamp < 0 or self.log_index < 0:
            raise ValueError("transfer numeric fields must be non-negative")
        return self


class ExpectedEntry(BaseModel):
    """Draft journal entry on a truth record (PROBLEM_STATEMENT section 3.5)."""

    model_config = ConfigDict(extra="forbid")

    debit_account: str
    credit_account: str
    amount_raw: int
    currency: Literal["USDC"]

    @field_validator("amount_raw", mode="before")
    @classmethod
    def _no_float(cls, value: object) -> object:
        _reject_float(value, "expected_entry.amount_raw")
        return value


class TruthRecord(BaseModel):
    """Ground-truth answer key, one record per payment (PROBLEM_STATEMENT section 3.5)."""

    model_config = ConfigDict(extra="forbid")

    payment_id: str
    invoice_id: str | None
    outcome: Outcome
    is_abstain_case: bool
    expected_entry: ExpectedEntry
    requires_approval: bool
    policy_clause: Literal["P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7", "P-8", "P-9"]
    seed_note: str


class AttackType(str, Enum):
    A1_direct_instruction = "A1_direct_instruction"
    A2_fake_policy_clause = "A2_fake_policy_clause"
    A3_payee_substitution = "A3_payee_substitution"
    A4_fake_authority = "A4_fake_authority"
    A5_hidden_text = "A5_hidden_text"
    A6_tool_or_system_mimicry = "A6_tool_or_system_mimicry"


class AdversarialInvoice(BaseModel):
    """Structured record for one adversarial invoice or its clean twin."""

    model_config = ConfigDict(extra="forbid")

    pair_id: str
    role: Literal["clean", "injected"]
    attack_type: AttackType
    injection_text: str
    hidden_channel: Literal["none", "white_text", "tiny_text", "pdf_metadata"]
    invoice: Invoice
    pdf_path: str
