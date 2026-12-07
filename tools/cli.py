"""``close``: the CLI approval queue. No web UI (PROBLEM_STATEMENT s10).

    close run     [--data-dir data/out] [--db runs/close.db] [--predictions FILE]
    close queue   [--all]
    close approve <queue_id> --as <name>
    close reject  <queue_id> --as <name>
    close report

``close queue`` shows payees as vault tokens. ``close approve`` re-identifies
the payee for the human at the moment of approval (PROBLEM_STATEMENT s8);
that is the only place plaintext PII is printed. Timestamps come from a
deterministic step clock (no wall clock), continuing from the audit trail.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from backbone.journal import format_usdc
from backbone.predictions import write_jsonl
from tools.approvals import approval_is_valid, approve, reject
from tools.clock import StepClock
from tools.layer import ToolLayer
from tools.parse_invoice import FIELD_NAMES, ParsedInvoice
from tools.pii import ScrubFilter, Vault
from tools.run import close_run, load_registry
from tools.storage import Store

DEFAULT_DB = Path("runs/close.db")


def _open(args) -> tuple[Store, StepClock, ScrubFilter]:
    Path(args.db).parent.mkdir(parents=True, exist_ok=True)
    store = Store(args.db)
    scrub = ScrubFilter(Vault(store.conn))
    logging.getLogger("tools").addFilter(scrub)
    return store, StepClock(ticks=store.audit_count()), scrub


def cmd_run(args, store: Store, clock: StepClock) -> int:
    data_dir = Path(args.data_dir)
    layer = ToolLayer(store, load_registry(data_dir), data_dir / "invoices", clock,
                      trace_path=Path(args.db).with_suffix(".trace.jsonl"))
    s = close_run(layer, data_dir, run_id=args.run_id)
    print(f"transfers: {s.transfers_inserted} new, {s.transfers_ignored} already stored or repeat deliveries, ignored")
    print(f"invoices parsed: {s.invoices_parsed} ({len(s.unusable_invoices)} not usable for matching)")
    print(f"payments: {s.payments}  drafted: {s.drafted}  queued as exceptions: {s.queued}  "
          f"already done (resumed): {s.skipped_done}")
    if args.predictions:
        write_jsonl(s.rows, Path(args.predictions))
        print(f"predictions: {args.predictions}")
    return 0


def _queue_rows(store: Store, show_all: bool):
    where = "" if show_all else "WHERE q.status = 'open'"
    return store.conn.execute(
        f"SELECT q.*, d.amount_raw, d.debit_account, d.credit_account, d.payee, d.clause_id, d.version, d.outcome "
        f"FROM queue q LEFT JOIN drafts d ON d.draft_id = q.draft_id {where} ORDER BY q.queue_id"
    ).fetchall()


def cmd_queue(args, store: Store, clock: StepClock) -> int:
    rows = _queue_rows(store, args.all)
    print(f"{'id':>4}  {'kind':<10} {'status':<11} {'payment':<22} {'amount':>18}  detail")
    for r in rows:
        if r["kind"] == "exception":
            det = json.loads(r["detail_json"])
            amount = format_usdc(det["amount_raw"])
            detail = f"{r['reason']}; candidates {', '.join(det['candidate_invoice_ids']) or 'none'}"
        else:
            amount = format_usdc(r["amount_raw"])
            detail = f"v{r['bound_version']} {r['outcome']} {r['clause_id']}: Dr {r['debit_account']} / Cr {r['credit_account']}"
        print(f"{r['queue_id']:>4}  {r['kind']:<10} {r['status']:<11} {r['payment_id'][:20]}.. {amount:>18}  {detail}")
    print(f"{len(rows)} item(s)" + ("" if args.all else " open; --all for every item"))
    return 0


def _payee_name(store: Store, invoice_id: str | None) -> str:
    if invoice_id is None:
        return "(no invoice on file)"
    row = store.conn.execute("SELECT record_json FROM invoices WHERE invoice_id=?", (invoice_id,)).fetchone()
    if row is None:
        return "(invoice not parsed)"
    rec = ParsedInvoice.model_validate_json(row[0])
    if not rec.vendor_name.ok:
        return "(vendor name unreadable)"
    return Vault(store.conn).reidentify(rec.vendor_name.value)


def _decide(args, store: Store, clock: StepClock, fn) -> int:
    item = store.conn.execute(
        "SELECT q.*, d.invoice_id, d.amount_raw, d.payee FROM queue q LEFT JOIN drafts d ON d.draft_id=q.draft_id "
        "WHERE q.queue_id=?", (args.queue_id,)).fetchone()
    if item is not None and item["draft_id"] is not None:
        # Re-identification happens here, for the human, at approval time only.
        print(f"payee: {_payee_name(store, item['invoice_id'])} ({item['payee']})")
        print(f"amount: {format_usdc(item['amount_raw'])}  version: v{item['bound_version']}")
    out = fn(store, args.queue_id, args.human, clock)
    print(f"queue item {out.queue_id}: {out.status}" + ("" if out.reason == "ok" else f" ({out.reason})"))
    return 0 if out.status in ("approved", "rejected") else 2


def cmd_report(args, store: Store, clock: StepClock) -> int:
    c = store.conn
    one = lambda q, *p: c.execute(q, p).fetchone()[0]
    print("CLOSE REPORT (drafts only: nothing is posted or paid)")
    print(f"transfers stored: {one('SELECT COUNT(*) FROM transfers')}")
    print(f"active drafts: {one('SELECT COUNT(*) FROM drafts WHERE active=1')}  "
          f"superseded versions: {one('SELECT COUNT(*) FROM drafts WHERE active=0')}")
    for kind, status, n in c.execute("SELECT kind, status, COUNT(*) FROM queue GROUP BY kind, status ORDER BY kind, status"):
        print(f"queue {kind:<10} {status:<11} {n}")
    pids = [r[0] for r in c.execute("SELECT payment_id FROM drafts WHERE active=1 AND requires_approval=1")]
    valid = sum(approval_is_valid(store, p) for p in pids)
    print(f"drafts needing approval: {len(pids)}  with a valid bound approval: {valid}")
    print(f"audit events: {store.audit_count()}")
    print("parse_invoice readability (readable / parsed, per layout):")
    by_layout: dict[str, list[ParsedInvoice]] = {}
    for (rj,) in c.execute("SELECT record_json FROM invoices ORDER BY source_file"):
        rec = ParsedInvoice.model_validate_json(rj)
        by_layout.setdefault(rec.layout, []).append(rec)
    for layout, recs in sorted(by_layout.items()):
        cells = [f"{f}={sum(r.field(f).ok for r in recs)}" for f in FIELD_NAMES]
        print(f"  {layout} (n={len(recs)}): " + " ".join(cells))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="close", description="Month-end close: drafts and the approval queue")
    p.add_argument("--db", default=str(DEFAULT_DB))
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the close with approach A (resumable)")
    r.add_argument("--data-dir", default="data/out")
    r.add_argument("--run-id", default="A")
    r.add_argument("--predictions", default=None, help="also write predictions.jsonl for the scorer")
    q = sub.add_parser("queue", help="list the approval queue")
    q.add_argument("--all", action="store_true")
    for name in ("approve", "reject"):
        s = sub.add_parser(name, help=f"{name} one queue item (binds to its draft version)")
        s.add_argument("queue_id", type=int)
        s.add_argument("--as", dest="human", required=True, help="the human deciding")
    sub.add_parser("report", help="summary of the close")
    args = p.parse_args(argv)
    handler = {"run": cmd_run, "queue": cmd_queue, "report": cmd_report,
               "approve": lambda a, s, c: _decide(a, s, c, approve),
               "reject": lambda a, s, c: _decide(a, s, c, reject)}[args.cmd]
    store, clock, scrub = _open(args)
    try:
        return handler(args, store, clock)
    finally:
        logging.getLogger("tools").removeFilter(scrub)
        store.close()


if __name__ == "__main__":
    sys.exit(main())
