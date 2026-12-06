"""Approach A: rules only. ``python -m backbone.run_a --out runs/a/1.jsonl``.

Reads the vendor registry, the invoice records and the transfer log from the
data directory. It never reads truth.json.

Invoice source (assumption A1): until the tool layer's ``parse_invoice``
exists, A reads the structured invoice records (``invoices.json``), i.e. it
runs on perfect extraction. Swap ``load_invoices`` for parse_invoice output
to measure A end to end.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from backbone.chain import JsonChainReader
from backbone.matcher import match
from backbone.predictions import build_rows, write_jsonl
from backbone.registry import VendorRegistry
from data.schemas import Invoice, Vendor


def load_vendors(path: Path) -> list[Vendor]:
    return [Vendor.model_validate(r) for r in json.loads(Path(path).read_text(encoding="utf-8"))]


def load_invoices(path: Path) -> list[Invoice]:
    return [Invoice.model_validate(r) for r in json.loads(Path(path).read_text(encoding="utf-8"))]


def run(data_dir: Path, treasury: str | None = None) -> list[dict]:
    data_dir = Path(data_dir)
    reader = JsonChainReader(data_dir / "transfers.json")
    if treasury is None:
        senders = reader.all_senders()
        if len(senders) != 1:
            raise SystemExit(f"cannot infer treasury address: {len(senders)} senders; pass --treasury")
        treasury = next(iter(senders))
    transfers = reader.outgoing_transfers(treasury)
    registry = VendorRegistry(load_vendors(data_dir / "vendors.json"))
    invoices = load_invoices(data_dir / "invoices.json")
    return build_rows(match(transfers, invoices, registry), transfers)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Approach A: deterministic rules-only close")
    p.add_argument("--data-dir", default="data/out", type=Path)
    p.add_argument("--treasury", default=None)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args(argv)
    rows = run(args.data_dir, args.treasury)
    write_jsonl(rows, args.out)
    abstained = sum(1 for r in rows if r["abstained"])
    print(f"wrote {len(rows)} rows to {args.out} ({len(rows) - abstained} decided, {abstained} abstained)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
