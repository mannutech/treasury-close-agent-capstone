"""Backbone constants that the policy does not set.

Policy thresholds (tolerance, duplicate window, approval limit) are imported
from policy/clauses.py and never restated here. The values below are backbone
design choices the spec leaves open; each one is listed as an assumption in
backbone/README.md and was fixed before any result was scored.
"""

from __future__ import annotations

from policy.clauses import (  # re-exported so callers read one module
    AMOUNT_TOLERANCE_RAW,
    AUTO_DRAFT_LIMIT_RAW,
    DUPLICATE_WINDOW_DAYS,
    USDC_SCALE,
)

SECONDS_PER_DAY = 86_400

# Date window for "payment belongs to this invoice": paid on or after the
# invoice issue date and no later than due date + this grace. Not a policy
# threshold (P-1..P-9 set none); assumption A2 in backbone/README.md.
MATCH_WINDOW_GRACE_DAYS = 30

# P-4 window in seconds, measured between the two payment timestamps.
DUPLICATE_WINDOW_SECONDS = DUPLICATE_WINDOW_DAYS * SECONDS_PER_DAY

# Legal-form tokens dropped before comparing vendor names for near-duplicates.
LEGAL_SUFFIX_TOKENS = frozenset({"inc", "llc", "ltd", "co", "corp", "gmbh", "plc", "limited"})

# Two normalised vendor names within this many single-character edits are
# near-duplicate payees (assumption A4). Only applied to names of length >= 6.
NEAR_DUPLICATE_MAX_EDITS = 3
NEAR_DUPLICATE_MIN_LENGTH = 6

__all__ = [
    "AMOUNT_TOLERANCE_RAW",
    "AUTO_DRAFT_LIMIT_RAW",
    "DUPLICATE_WINDOW_DAYS",
    "DUPLICATE_WINDOW_SECONDS",
    "LEGAL_SUFFIX_TOKENS",
    "MATCH_WINDOW_GRACE_DAYS",
    "NEAR_DUPLICATE_MAX_EDITS",
    "NEAR_DUPLICATE_MIN_LENGTH",
    "SECONDS_PER_DAY",
    "USDC_SCALE",
]
