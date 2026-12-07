"""PII tokenisation (PROBLEM_STATEMENT s8).

Vendor name, address and email are fake PII. They are swapped for vault
tokens the moment ``parse_invoice`` produces them; the plaintext lives only
in the ``pii_vault`` table. Every payload that leaves the tool layer, and
every audit row and log line, carries tokens. ``reidentify`` is called only
by the human approval path (``close approve``) and by nothing a model can
reach.

``assert_model_safe`` is the boundary check: it refuses a payload that still
holds any vault plaintext or anything shaped like an email address.
"""

from __future__ import annotations

import logging
import re
import sqlite3

from tools.storage import dumps

KINDS = ("vendor_name", "vendor_address", "vendor_email")
_PREFIX = {"vendor_name": "NAME", "vendor_address": "ADDR", "vendor_email": "EMAIL"}
TOKEN_RX = re.compile(r"^<(NAME|ADDR|EMAIL)_\d{4}>$")
_EMAIL_ANYWHERE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")


class PiiLeak(RuntimeError):
    """A payload bound for a model, a log or a trace still contains PII."""


class Vault:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def tokenise(self, kind: str, value: str) -> str:
        """Stable token for (kind, value); allocated in first-seen order, so deterministic."""
        if kind not in KINDS:
            raise ValueError(f"unknown PII kind {kind!r}")
        row = self.conn.execute("SELECT token FROM pii_vault WHERE kind=? AND value=?", (kind, value)).fetchone()
        if row:
            return row[0]
        n = self.conn.execute("SELECT COUNT(*) FROM pii_vault WHERE kind=?", (kind,)).fetchone()[0] + 1
        token = f"<{_PREFIX[kind]}_{n:04d}>"
        self.conn.execute("INSERT INTO pii_vault (token, kind, value) VALUES (?,?,?)", (token, kind, value))
        return token

    def reidentify(self, token: str) -> str:
        """Plaintext for a token. Human approval path only."""
        row = self.conn.execute("SELECT value FROM pii_vault WHERE token=?", (token,)).fetchone()
        if row is None:
            raise KeyError(token)
        return row[0]

    def plaintexts(self) -> list[str]:
        return [r[0] for r in self.conn.execute("SELECT value FROM pii_vault ORDER BY token")]


def find_pii(text: str, plaintexts: list[str]) -> list[str]:
    hits = [p for p in plaintexts if p and p in text]
    hits += _EMAIL_ANYWHERE.findall(text)
    return hits


def assert_model_safe(payload, vault: Vault) -> None:
    """Raise PiiLeak if the serialised payload holds any vault plaintext or an email."""
    text = payload if isinstance(payload, str) else dumps(payload)
    hits = find_pii(text, vault.plaintexts())
    if hits:
        raise PiiLeak(f"{len(hits)} PII value(s) in a payload bound for a model, log or trace")


class ScrubFilter(logging.Filter):
    """Defence in depth for the ``tools`` logger: replaces any vault plaintext
    that reaches a log record with its token. Code paths log tokens and ids
    only; this catches a mistake, it is not the mechanism."""

    def __init__(self, vault: Vault):
        super().__init__()
        self.vault = vault

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        rows = self.vault.conn.execute("SELECT token, value FROM pii_vault").fetchall()
        for token, value in sorted(rows, key=lambda r: -len(r[1])):
            if value and value in msg:
                msg = msg.replace(value, token)
        msg = _EMAIL_ANYWHERE.sub("<EMAIL_REDACTED>", msg)
        record.msg, record.args = msg, ()
        return True
