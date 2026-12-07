"""SQLite storage for the close: transfers, parsed invoices, PII vault, drafts,
the approval queue, the audit trail and run checkpoints.

Invariants enforced by the schema itself (not only by the code that writes it):

- transfers are keyed on ``(chain_id, tx_hash, log_index)``; a second delivery
  of the same event is ignored (PROBLEM_STATEMENT s7);
- at most one *active* draft per payment (partial unique index);
- at most one open queue item per (payment, kind);
- the fields a draft version is bound over are immutable once written
  (trigger); a change is a new version, never an edit;
- a queue item can only be approved or rejected with a ``human:`` decider
  (trigger), and the tool layer's SQLite authorizer forbids tools from writing
  that column at all;
- money columns must hold SQLite integers (CHECK on ``typeof``).

Every multi-row write goes through ``Store.tx()``: one ``BEGIN IMMEDIATE`` ...
``COMMIT``, rolled back on any exception, including a simulated crash.
"""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Iterator

from data.schemas import Transfer

SCHEMA = """
CREATE TABLE IF NOT EXISTS transfers (
    chain_id     INTEGER NOT NULL,
    tx_hash      TEXT    NOT NULL,
    log_index    INTEGER NOT NULL,
    block_number INTEGER NOT NULL,
    timestamp    INTEGER NOT NULL,
    token        TEXT    NOT NULL,
    from_addr    TEXT    NOT NULL,
    to_addr      TEXT    NOT NULL,
    amount_raw   INTEGER NOT NULL CHECK (typeof(amount_raw) = 'integer' AND amount_raw >= 0),
    PRIMARY KEY (chain_id, tx_hash, log_index)
);

CREATE TABLE IF NOT EXISTS invoices (
    source_file   TEXT PRIMARY KEY,
    invoice_id    TEXT,
    source_sha256 TEXT NOT NULL,
    layout        TEXT NOT NULL,
    record_json   TEXT NOT NULL            -- PII already replaced by vault tokens
);

CREATE TABLE IF NOT EXISTS pii_vault (
    token TEXT PRIMARY KEY,
    kind  TEXT NOT NULL,
    value TEXT NOT NULL,
    UNIQUE (kind, value)
);

CREATE TABLE IF NOT EXISTS drafts (
    draft_id          INTEGER PRIMARY KEY,
    payment_id        TEXT    NOT NULL,
    version           INTEGER NOT NULL CHECK (version >= 1),
    outcome           TEXT    NOT NULL,
    invoice_id        TEXT,
    amount_raw        INTEGER NOT NULL CHECK (typeof(amount_raw) = 'integer'),
    debit_account     TEXT    NOT NULL,
    credit_account    TEXT    NOT NULL,
    currency          TEXT    NOT NULL,
    payee             TEXT    NOT NULL,
    clause_id         TEXT    NOT NULL,
    fingerprint       TEXT    NOT NULL,
    requires_approval INTEGER NOT NULL,
    active            INTEGER NOT NULL CHECK (active IN (0, 1)),
    source            TEXT    NOT NULL,     -- 'rules:A', 'agent:B', ...
    model_id          TEXT    NOT NULL,
    created_at        TEXT    NOT NULL,
    UNIQUE (payment_id, version)
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_draft ON drafts (payment_id) WHERE active = 1;

CREATE TRIGGER IF NOT EXISTS draft_bound_fields_immutable
BEFORE UPDATE OF payment_id, version, outcome, invoice_id, amount_raw, debit_account,
                 credit_account, currency, payee, clause_id, fingerprint ON drafts
BEGIN
    SELECT RAISE(ABORT, 'draft versions are immutable; write a new version');
END;

CREATE TABLE IF NOT EXISTS queue (
    queue_id          INTEGER PRIMARY KEY,
    payment_id        TEXT NOT NULL,
    kind              TEXT NOT NULL CHECK (kind IN ('approval', 'exception', 'auto_draft')),
    draft_id          INTEGER REFERENCES drafts (draft_id),
    bound_version     INTEGER,
    bound_fingerprint TEXT,
    reason            TEXT NOT NULL,
    detail_json       TEXT NOT NULL,
    status            TEXT NOT NULL CHECK (status IN ('open', 'drafted', 'approved', 'rejected', 'invalidated')),
    created_at        TEXT NOT NULL,
    decided_at        TEXT,
    decided_by        TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS one_open_item ON queue (payment_id, kind) WHERE status IN ('open', 'drafted');

CREATE TRIGGER IF NOT EXISTS queue_decision_is_human
BEFORE UPDATE OF status ON queue
WHEN NEW.status IN ('approved', 'rejected')
     AND (NEW.decided_by IS NULL OR substr(NEW.decided_by, 1, 6) != 'human:')
BEGIN
    SELECT RAISE(ABORT, 'only a human decider can approve or reject');
END;

CREATE TABLE IF NOT EXISTS audit_events (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,
    at           TEXT NOT NULL,
    actor        TEXT NOT NULL,
    event        TEXT NOT NULL,
    payment_id   TEXT,
    model_id     TEXT,
    payload_json TEXT NOT NULL              -- tokenised; never raw PII
);

CREATE TABLE IF NOT EXISTS checkpoints (
    run_id     TEXT NOT NULL,
    payment_id TEXT NOT NULL,
    status     TEXT NOT NULL,
    PRIMARY KEY (run_id, payment_id)
);
"""


class SimulatedCrash(RuntimeError):
    """Raised at a named fail point to test crash-resume. Never raised in normal runs."""


def dumps(obj) -> str:
    """Canonical JSON: sorted keys, no whitespace. Deterministic bytes."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class Store:
    def __init__(self, path: Path | str):
        self.path = str(path)
        self.conn = sqlite3.connect(self.path, isolation_level=None)  # explicit transactions only
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self.fail_points: set[str] = set()
        self._in_tx = False

    def close(self) -> None:
        self.conn.close()

    # ------------------------------------------------------------ transactions

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        if self._in_tx:  # nested use joins the outer transaction
            yield self.conn
            return
        self.conn.execute("BEGIN IMMEDIATE")
        self._in_tx = True
        try:
            yield self.conn
            self.fail_point("before_commit")
            self.conn.execute("COMMIT")
        except BaseException:
            self.conn.execute("ROLLBACK")
            raise
        finally:
            self._in_tx = False

    def fail_point(self, name: str) -> None:
        if name in self.fail_points:
            raise SimulatedCrash(name)

    # ------------------------------------------------------------ transfers

    def ingest_transfers(self, transfers: Iterable[Transfer]) -> tuple[int, int]:
        """Insert transfers; repeated deliveries of one event are ignored. -> (inserted, ignored)."""
        inserted = ignored = 0
        with self.tx() as c:
            for t in transfers:
                cur = c.execute(
                    "INSERT OR IGNORE INTO transfers VALUES (?,?,?,?,?,?,?,?,?)",
                    (t.chain_id, t.tx_hash.lower(), t.log_index, t.block_number, t.timestamp,
                     t.token.lower(), t.from_.lower(), t.to.lower(), t.amount_raw),
                )
                if cur.rowcount == 1:
                    inserted += 1
                else:
                    ignored += 1
        return inserted, ignored

    def transfers(self) -> list[Transfer]:
        rows = self.conn.execute(
            "SELECT * FROM transfers ORDER BY timestamp, block_number, log_index, tx_hash"
        ).fetchall()
        return [
            Transfer.model_validate({
                "tx_hash": r["tx_hash"], "block_number": r["block_number"], "timestamp": r["timestamp"],
                "chain_id": r["chain_id"], "token": r["token"], "from": r["from_addr"], "to": r["to_addr"],
                "amount_raw": r["amount_raw"], "log_index": r["log_index"],
            })
            for r in rows
        ]

    def transfer(self, payment_id: str) -> Transfer | None:
        tx_hash, _, log_index = payment_id.rpartition(":")
        if not tx_hash or not log_index.isdigit():
            return None
        for t in self.transfers():
            if t.tx_hash == tx_hash.lower() and t.log_index == int(log_index):
                return t
        return None

    # ------------------------------------------------------------ audit

    def audit(self, c: sqlite3.Connection, at: str, actor: str, event: str, payload: dict,
              payment_id: str | None = None, model_id: str | None = None) -> int:
        cur = c.execute(
            "INSERT INTO audit_events (at, actor, event, payment_id, model_id, payload_json) VALUES (?,?,?,?,?,?)",
            (at, actor, event, payment_id, model_id, dumps(payload)),
        )
        return cur.lastrowid

    def audit_count(self) -> int:
        return self.conn.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0]

    # ------------------------------------------------------------ checkpoints

    def checkpoint_done(self, run_id: str, payment_id: str) -> bool:
        r = self.conn.execute(
            "SELECT status FROM checkpoints WHERE run_id=? AND payment_id=?", (run_id, payment_id)
        ).fetchone()
        return r is not None and r["status"] == "done"

    def mark_checkpoint(self, run_id: str, payment_id: str) -> None:
        self.conn.execute(
            "INSERT OR REPLACE INTO checkpoints (run_id, payment_id, status) VALUES (?,?, 'done')",
            (run_id, payment_id),
        )
