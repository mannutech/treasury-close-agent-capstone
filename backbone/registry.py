"""Vendor registry: payee resolution and near-duplicate payee detection.

Payees resolve through the registry's payout addresses, never through free
text on an invoice (PROBLEM_STATEMENT s3.3).
"""

from __future__ import annotations

import re
from typing import Iterable

from backbone.config import (
    LEGAL_SUFFIX_TOKENS,
    NEAR_DUPLICATE_MAX_EDITS,
    NEAR_DUPLICATE_MIN_LENGTH,
)
from data.schemas import Vendor


def normalise_name(name: str) -> str:
    tokens = re.findall(r"[a-z0-9]+", name.lower())
    kept = [tok for tok in tokens if tok not in LEGAL_SUFFIX_TOKENS]
    return "".join(kept)


def edit_distance(a: str, b: str, cap: int) -> int:
    """Levenshtein distance, returning ``cap + 1`` as soon as it exceeds ``cap``."""
    if abs(len(a) - len(b)) > cap:
        return cap + 1
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        cur = [i]
        row_min = i
        for j, cb in enumerate(b, start=1):
            cost = 0 if ca == cb else 1
            val = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            cur.append(val)
            row_min = min(row_min, val)
        if row_min > cap:
            return cap + 1
        prev = cur
    return prev[-1]


def names_near_duplicate(a: str, b: str) -> bool:
    na, nb = normalise_name(a), normalise_name(b)
    if min(len(na), len(nb)) < NEAR_DUPLICATE_MIN_LENGTH:
        return na == nb
    return edit_distance(na, nb, NEAR_DUPLICATE_MAX_EDITS) <= NEAR_DUPLICATE_MAX_EDITS


class VendorRegistry:
    def __init__(self, vendors: Iterable[Vendor]):
        self.vendors: dict[str, Vendor] = {}
        self._by_address: dict[str, set[str]] = {}
        for v in vendors:
            if v.vendor_id in self.vendors:
                raise ValueError(f"duplicate vendor_id in registry: {v.vendor_id}")
            self.vendors[v.vendor_id] = v
            for addr in v.payout_addresses:
                self._by_address.setdefault(addr.lower(), set()).add(v.vendor_id)
        ids = sorted(self.vendors)
        self._siblings: dict[str, frozenset[str]] = {vid: frozenset() for vid in ids}
        for i, a in enumerate(ids):
            for b in ids[i + 1 :]:
                if names_near_duplicate(self.vendors[a].canonical_name, self.vendors[b].canonical_name):
                    self._siblings[a] = self._siblings[a] | {b}
                    self._siblings[b] = self._siblings[b] | {a}

    def resolve(self, address: str) -> tuple[str, ...]:
        """Vendor ids whose registered payout addresses include ``address`` (sorted)."""
        return tuple(sorted(self._by_address.get(address.lower(), ())))

    def near_duplicates(self, vendor_id: str) -> frozenset[str]:
        """Other vendor ids whose canonical name is a near-duplicate of this one."""
        return self._siblings.get(vendor_id, frozenset())
