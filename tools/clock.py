"""Injected clocks for audit timestamps. Nothing in tools/ reads the wall clock.

``StepClock`` is deterministic: it starts at a fixed instant and advances one
step per call, so the same sequence of commands writes byte-identical audit
rows (AGENTS.md rule 8).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Protocol

# The close period ends 31 Oct 2026; audit time starts just after it.
DEFAULT_EPOCH = datetime(2026, 11, 1, tzinfo=timezone.utc)


class Clock(Protocol):
    def now(self) -> str: ...


class StepClock:
    def __init__(self, start: datetime = DEFAULT_EPOCH, step_seconds: int = 1, ticks: int = 0):
        if start.tzinfo is None:
            raise ValueError("clock start must be timezone-aware")
        self._start = start
        self._step = timedelta(seconds=step_seconds)
        self._ticks = ticks

    def now(self) -> str:
        t = self._start + self._step * self._ticks
        self._ticks += 1
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")
