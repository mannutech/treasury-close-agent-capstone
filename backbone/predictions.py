"""Turn decisions into predictions.jsonl rows (eval/README.md schema, scorer v1.1).

Entries are rendered by the shared journal renderer from the predicted
outcome; nothing here computes an amount.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Iterable

from backbone.chain import payment_id
from backbone.journal import render_entry, requires_approval
from backbone.matcher import Decision
from data.schemas import Transfer


def to_row(d: Decision, transfer: Transfer) -> dict:
    row: dict = {
        "payment_id": d.payment_id,
        "invoice_id": None if d.abstained else d.invoice_id,
        "outcome": None if d.abstained else d.outcome,
        "abstained": d.abstained,
        "cited_tx_hashes": list(d.cited_tx_hashes),
        "cited_clause": None if d.abstained else d.clause,
        "cited_invoice_fields": [] if (d.abstained or d.invoice_id is None) else list(d.cited_invoice_fields),
        "entry": None,
        "explanation": d.explanation,
        # Extra keys, ignored by the scorer; read by approach B and the queue.
        "abstain_reason": d.abstain_reason,
        "candidate_invoice_ids": list(d.candidate_invoice_ids),
        "resolved_vendor_ids": list(d.resolved_vendor_ids),
        "requires_approval": None,
    }
    if not d.abstained:
        entry = render_entry(d.outcome, transfer)
        row["entry"] = entry.as_dict()
        row["requires_approval"] = requires_approval(d.outcome, entry)
    return row


def build_rows(decisions: Iterable[Decision], transfers: Iterable[Transfer]) -> list[dict]:
    by_pid = {payment_id(t): t for t in transfers}
    rows = [to_row(d, by_pid[d.payment_id]) for d in decisions]
    return sorted(rows, key=lambda r: r["payment_id"])


def dumps_jsonl(rows: Iterable[dict]) -> str:
    return "".join(json.dumps(r, sort_keys=True, separators=(",", ":")) + "\n" for r in rows)


def write_jsonl(rows: Iterable[dict], path: Path) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dumps_jsonl(rows), encoding="utf-8")
