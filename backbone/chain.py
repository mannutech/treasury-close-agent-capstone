"""ChainReader: the only way the backbone reads transfers (PROBLEM_STATEMENT s3.1).

A real RPC reader can be swapped in later by implementing ``ChainReader``.
Event identity is ``(chain_id, tx_hash, log_index)``; a duplicate *delivery*
of the same event is dropped here (s7). A second genuine payment has a
different identity and is kept, because it is evidence of a duplicate
*payment*.
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Iterable

from data.schemas import Transfer


def event_key(t: Transfer) -> tuple[int, str, int]:
    return (t.chain_id, t.tx_hash.lower(), t.log_index)


def payment_id(t: Transfer) -> str:
    return f"{t.tx_hash}:{t.log_index}"


def dedupe_events(transfers: Iterable[Transfer]) -> list[Transfer]:
    """Drop repeated deliveries of one event. Keeps first delivery, stable order."""
    seen: set[tuple[int, str, int]] = set()
    out: list[Transfer] = []
    for t in transfers:
        key = event_key(t)
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    return out


class ChainReader(ABC):
    @abstractmethod
    def outgoing_transfers(self, treasury_address: str) -> list[Transfer]:
        """Deduplicated transfers whose ``from`` is the treasury address."""


class InMemoryChainReader(ChainReader):
    def __init__(self, transfers: Iterable[Transfer]):
        self._transfers = list(transfers)

    def outgoing_transfers(self, treasury_address: str) -> list[Transfer]:
        treasury = treasury_address.lower()
        return dedupe_events(t for t in self._transfers if t.from_.lower() == treasury)

    def all_senders(self) -> set[str]:
        return {t.from_.lower() for t in self._transfers}


class JsonChainReader(InMemoryChainReader):
    """Reads the synthetic ERC-20 Transfer log (data/out/transfers.json)."""

    def __init__(self, path: Path):
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        super().__init__(Transfer.model_validate(r) for r in raw)
