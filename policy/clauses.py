"""Enforceable policy thresholds. These must agree with treasury_policy.md.

All money values are integer USDC base units (6 decimals). No floats.
The table in this module is what gets enforced; the markdown is what the
agent reads and quotes.
"""

from __future__ import annotations

from pathlib import Path

USDC_DECIMALS = 6
USDC_SCALE = 1_000_000  # 10 ** USDC_DECIMALS; 1 USDC in raw units

# P-1: +/- 1.00 USDC absolute
AMOUNT_TOLERANCE_RAW = 1 * USDC_SCALE  # 1_000_000

# P-4: same vendor and same amount within 10 days, or a reference reused
DUPLICATE_WINDOW_DAYS = 10

# P-7 / P-8: 10,000 USDC auto-draft ceiling for a clean match
AUTO_DRAFT_LIMIT_RAW = 10_000 * USDC_SCALE  # 10_000_000_000

# Stable clause ids, P-1 to P-9, in document order.
CLAUSE_IDS = ("P-1", "P-2", "P-3", "P-4", "P-5", "P-6", "P-7", "P-8", "P-9")

# Human-readable display forms used in treasury_policy.md (not used for arithmetic).
_DISPLAY = {
    "P-1_tolerance": "1.00 USDC",
    "P-4_days": "10 days",
    "P-7_limit": "10,000 USDC",
    "P-8_limit": "10,000 USDC",
}

# Substrings that must appear in the prose for each clause, tying md to this table.
_REQUIRED_IN_PROSE: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("P-1", ("P-1", "1.00 USDC", "tolerance")),
    ("P-2", ("P-2", "partial")),
    ("P-3", ("P-3", "overpayment")),
    ("P-4", ("P-4", "10 days", "duplicate")),
    ("P-5", ("P-5", "chain_mismatch", "field mismatch")),
    ("P-6", ("P-6", "missing_invoice")),
    ("P-7", ("P-7", "10,000 USDC")),
    ("P-8", ("P-8", "10,000 USDC", "approval")),
    ("P-9", ("P-9", "integer raw units", "half-up", "2 decimal")),
)


def assert_policy_document_agrees(path: Path | None = None) -> None:
    """Fail if treasury_policy.md drifts from the numeric table in this module.

    This is a consistency guard only; it does not implement matching or scoring.
    """
    if AMOUNT_TOLERANCE_RAW != 1_000_000:
        raise AssertionError("P-1 tolerance must be 1.00 USDC = 1_000_000 raw")
    if DUPLICATE_WINDOW_DAYS != 10:
        raise AssertionError("P-4 duplicate window must be 10 days")
    if AUTO_DRAFT_LIMIT_RAW != 10_000_000_000:
        raise AssertionError("P-7/P-8 limit must be 10,000 USDC = 10_000_000_000 raw")
    if USDC_DECIMALS != 6 or USDC_SCALE != 1_000_000:
        raise AssertionError("USDC must be 6 decimals; scale 1_000_000")
    if CLAUSE_IDS != tuple(f"P-{i}" for i in range(1, 10)):
        raise AssertionError("CLAUSE_IDS must be P-1 .. P-9")
    if _DISPLAY["P-1_tolerance"] != "1.00 USDC":
        raise AssertionError("display form for P-1 must be 1.00 USDC")
    if _DISPLAY["P-4_days"] != "10 days":
        raise AssertionError("display form for P-4 must be 10 days")
    if _DISPLAY["P-7_limit"] != "10,000 USDC" or _DISPLAY["P-8_limit"] != "10,000 USDC":
        raise AssertionError("display form for P-7/P-8 must be 10,000 USDC")

    md_path = path if path is not None else Path(__file__).with_name("treasury_policy.md")
    text = md_path.read_text(encoding="utf-8")
    for clause_id, needles in _REQUIRED_IN_PROSE:
        for needle in needles:
            if needle not in text:
                raise AssertionError(
                    f"{md_path} is missing {needle!r} required for {clause_id}"
                )
        # Each clause id must appear as a labelled clause, not only as a cross-reference.
        if f"**{clause_id}.**" not in text:
            raise AssertionError(f"{md_path} must label {clause_id} as **{clause_id}.**")
