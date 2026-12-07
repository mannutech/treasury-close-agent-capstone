"""``close run``: the close with approach A, resumable.

Steps: ingest transfers (deduplicated by the store), parse every invoice PDF
through the ``parse_invoice`` tool, match through ``match_payments``, then for
each payment either ``draft_journal_entry`` (rules decided) or
``queue_exception`` (rules abstained). Each payment is checkpointed after its
transaction commits, so a crash resumes at the first unfinished payment; a
payment that committed but was not checkpointed is replayed and the draft
tool's idempotence leaves exactly one active draft.

Reads ``transfers.json``, ``vendors.json`` and ``invoices/*.pdf``. It never
reads ``invoices.json`` (the hidden structured record) or ``truth.json``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from backbone.chain import JsonChainReader
from backbone.matcher import Decision
from backbone.predictions import build_rows
from backbone.registry import VendorRegistry
from data.schemas import Transfer, Vendor
from tools.layer import ToolLayer
from tools.storage import Store

# A proposer turns a backbone decision into a tool call. Approach A's proposer
# is the rules: draft what was decided, queue what was not. Approach B will
# supply its own for abstentions.
Proposal = tuple[str, dict]  # (tool name, args)
Proposer = Callable[[Decision], Proposal]


def rules_proposer(d: Decision) -> Proposal:
    if d.abstained:
        return "queue_exception", {"payment_id": d.payment_id, "reason": d.abstain_reason,
                                   "candidate_invoice_ids": list(d.candidate_invoice_ids)}
    return "draft_journal_entry", {"payment_id": d.payment_id, "outcome": d.outcome, "invoice_id": d.invoice_id,
                                   "clause_id": d.clause, "cited_tx_hashes": list(d.cited_tx_hashes),
                                   "cited_invoice_fields": list(d.cited_invoice_fields)}


def load_registry(data_dir: Path) -> VendorRegistry:
    raw = json.loads((Path(data_dir) / "vendors.json").read_text(encoding="utf-8"))
    return VendorRegistry(Vendor.model_validate(r) for r in raw)


def load_outgoing(data_dir: Path, treasury: str | None = None) -> list[Transfer]:
    """Outgoing transfers through the backbone's ChainReader (PROBLEM_STATEMENT s3.1)."""
    reader = JsonChainReader(Path(data_dir) / "transfers.json")
    if treasury is None:
        senders = reader.all_senders()
        if len(senders) != 1:
            raise SystemExit(f"cannot infer treasury address: {len(senders)} senders; pass --treasury")
        treasury = next(iter(senders))
    return reader.outgoing_transfers(treasury)


@dataclass
class RunSummary:
    transfers_inserted: int
    transfers_ignored: int
    invoices_parsed: int
    unusable_invoices: list[str]
    payments: int
    drafted: int
    queued: int
    skipped_done: int
    rows: list[dict]


def process_payment(layer: ToolLayer, run_id: str, d: Decision, proposer: Proposer) -> str:
    """One payment, resumable. Returns 'skipped' if already checkpointed."""
    store = layer.store
    if store.checkpoint_done(run_id, d.payment_id):
        return "skipped"
    tool, args = proposer(d)
    layer.call(tool, args)
    store.fail_point("after_commit_before_checkpoint")
    store.mark_checkpoint(run_id, d.payment_id)
    return tool


def close_run(layer: ToolLayer, data_dir: Path, run_id: str = "A", proposer: Proposer = rules_proposer,
              treasury: str | None = None) -> RunSummary:
    data_dir = Path(data_dir)
    store = layer.store
    ins, ign = store.ingest_transfers(load_outgoing(data_dir, treasury))
    pdfs = sorted(p.name for p in (data_dir / "invoices").glob("*.pdf"))
    for name in pdfs:
        layer.call("parse_invoice", {"invoice_file": name})
    layer.call("match_payments", {})
    result = layer.run_match()  # the same decisions, as objects
    drafted = queued = skipped = 0
    for d in result.decisions:
        r = process_payment(layer, run_id, d, proposer)
        skipped += r == "skipped"
        drafted += r == "draft_journal_entry"
        queued += r == "queue_exception"
    rows = build_rows(result.decisions, store.transfers())
    return RunSummary(ins, ign, len(pdfs), result.unusable_invoices, len(result.decisions), drafted, queued,
                      skipped, rows)
