"""Export parse_invoice output for per-field grading.

    .venv/bin/python -m tools.extract --pdf-dir data/out/invoices --out runs/extract/extractions.jsonl

One JSON object per PDF, sorted by file name, canonical JSON (same input,
same bytes):

    {"source_file": "INV-0042.pdf",
     "fields": {"<field>": {"value": ...} | {"unreadable": "<reason>"}, ...}}

The interface is the scorer side's (agreed 7 Dec). Values are plaintext:
this file is for the grader, not for a model, so no vault tokens. It reads
only the PDFs and the vendor registry, never the hidden ``invoices.json``.
``vendor_id`` is not printed on the PDFs and is not exported.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from backbone.registry import VendorRegistry
from tools.parse_invoice import FIELD_NAMES, ParsedInvoice, parse_invoice
from tools.storage import dumps

EXPORTED_FIELDS = tuple(f for f in FIELD_NAMES if f != "vendor_id")


def extraction_row(rec: ParsedInvoice) -> dict:
    fields: dict = {}
    for name in EXPORTED_FIELDS:
        fv = rec.field(name)
        if not fv.ok:
            fields[name] = {"unreadable": fv.unreadable.reason}
        elif name == "line_items":
            fields[name] = {"value": [i.model_dump() for i in fv.value]}
        else:
            fields[name] = {"value": fv.value}
    return {"source_file": rec.source_file, "fields": fields}


def export(pdf_dir: Path, out: Path, registry: VendorRegistry | None = None) -> int:
    pdfs = sorted(Path(pdf_dir).glob("*.pdf"), key=lambda p: p.name)
    lines = [dumps(extraction_row(parse_invoice(p, registry))) + "\n" for p in pdfs]
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text("".join(lines), encoding="utf-8")
    return len(lines)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="tools.extract", description="Write parse_invoice output as extractions.jsonl")
    p.add_argument("--pdf-dir", default="data/out/invoices", type=Path)
    p.add_argument("--out", required=True, type=Path)
    args = p.parse_args(argv)
    n = export(args.pdf_dir, args.out)
    print(f"wrote {n} extractions to {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
