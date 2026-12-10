"""Regenerate gateway/pins.json from approach B. Dev-time only: not in the gateway image.

    .venv/bin/python -m gateway.make_pins          # writes gateway/pins.json
    .venv/bin/python -m gateway.make_pins --check  # exit 1 if pins.json is stale

The pins are what B sends (with the evaluated settings: no temperature,
reasoning_effort "none"), so the gateway accepts B unchanged and little else.
"""

from __future__ import annotations

import json
import sys

from agent.approach_b import RESPONSE_FORMAT, TOOL_SCHEMAS, smoke_check, system_prompt
from gateway.app import PINS_PATH, digest, smoke_shape


class _Recorder:
    def __init__(self):
        self.calls: list[dict] = []
        self.chat = type("Chat", (), {})()
        self.chat.completions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        raise RuntimeError("recorded")  # smoke_check catches this and moves on


def compute() -> dict:
    rec = _Recorder()
    smoke_check(rec, "gpt-6-luna", temperature=None, reasoning_effort="none")
    return {
        "b": {"tools": digest(TOOL_SCHEMAS), "response_format": digest(RESPONSE_FORMAT),
              "system": digest(system_prompt()),
              "tool_names": sorted(t["function"]["name"] for t in TOOL_SCHEMAS)},
        "smoke": sorted(digest(smoke_shape(c)) for c in rec.calls),
    }


def main(argv: list[str]) -> int:
    pins = compute()
    text = json.dumps(pins, indent=2, sort_keys=True) + "\n"
    if "--check" in argv:
        ok = PINS_PATH.exists() and PINS_PATH.read_text() == text
        print("pins up to date" if ok else "pins are stale: run python -m gateway.make_pins")
        return 0 if ok else 1
    PINS_PATH.write_text(text)
    print(f"wrote {PINS_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
