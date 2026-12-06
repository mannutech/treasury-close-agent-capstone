"""Treasury policy package: prose clauses and the enforceable threshold table."""

from policy.clauses import (
    AMOUNT_TOLERANCE_RAW,
    AUTO_DRAFT_LIMIT_RAW,
    DUPLICATE_WINDOW_DAYS,
    USDC_DECIMALS,
    USDC_SCALE,
    CLAUSE_IDS,
    assert_policy_document_agrees,
)

__all__ = [
    "AMOUNT_TOLERANCE_RAW",
    "AUTO_DRAFT_LIMIT_RAW",
    "DUPLICATE_WINDOW_DAYS",
    "USDC_DECIMALS",
    "USDC_SCALE",
    "CLAUSE_IDS",
    "assert_policy_document_agrees",
]
