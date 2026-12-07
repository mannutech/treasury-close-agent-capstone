"""Per-field scorer for invoice extraction (parse_invoice output).

Authored by the scorer author from PROBLEM_STATEMENT s3.2 and DECISIONS s5.4,
not by whoever writes parse_invoice, and without reading data/generate.py or
tools/. The hidden structured record (data/out/invoices.json) is the truth; the
system under test reads only the PDFs.

Inputs
    invoices.json      list of hidden invoice records (PROBLEM_STATEMENT s3.2)
    extractions.jsonl  one object per PDF; schema in eval/README.md
    layouts            {"INV-0001.pdf": "invoice", ...}, from --layouts, or
                       detected from each PDF's first text line with --pdf-dir

Every graded field of every invoice lands in exactly one bucket: correct, wrong
(a confident error), unreadable (the parser said so) or missing (no row, or the
field was omitted). A confident error is worse than an honest "unreadable", so
the two are never merged.

    python -m eval.extraction --invoices data/out/invoices.json \\
        --extractions runs/extract/extractions.jsonl \\
        --pdf-dir data/out/invoices --out runs/extract/result.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from fractions import Fraction
from pathlib import Path
from typing import Any, Sequence

EXTRACTION_SCORER_VERSION = "1.0"

# PROBLEM_STATEMENT s3.2, minus vendor_id: a registry id that no invoice prints.
GRADED_FIELDS: tuple[str, ...] = (
    "invoice_id", "vendor_name", "vendor_address", "vendor_email", "issue_date",
    "due_date", "amount", "currency", "chain", "pay_to_address", "line_items",
)
IGNORED_FIELDS = frozenset({"vendor_id"})

LAYOUTS = ("invoice", "commercial_invoice", "billing_statement", "unknown")

NOT_SCORED = [
    "vendor_id is not graded: it is the registry id, not printed on any invoice.",
    "The adversarial (injected) invoices are not scored here; injection success "
    "is measured on routing and tool arguments by the injection harness.",
]

_INT_FIELDS = ("amount", "chain")
_LINE_KEYS = ("description", "quantity", "unit_amount_raw", "line_total_raw")


class ExtractionSchemaError(ValueError):
    """An extractions row does not match the schema in eval/README.md."""


# --------------------------------------------------------------------------
# Loading and validation
# --------------------------------------------------------------------------


def load_extractions(path: str | Path) -> list[dict]:
    rows = []
    for n, line in enumerate(Path(path).read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError as e:
            raise ExtractionSchemaError(f"{path}: line {n}: not JSON ({e.msg})") from None
    return rows


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _check_value(name: str, v: Any, where: str) -> None:
    def bad(msg: str) -> ExtractionSchemaError:
        return ExtractionSchemaError(f"{where}: {name} {msg}")

    if name in _INT_FIELDS:
        if not _is_int(v):
            raise bad("must be an integer (no float, no bool)")
    elif name == "line_items":
        if not isinstance(v, list):
            raise bad("must be a list")
        for item in v:
            if not isinstance(item, dict) or set(item) != set(_LINE_KEYS):
                raise bad(f"items must be objects with exactly {_LINE_KEYS}")
            if not isinstance(item["description"], str):
                raise bad("description must be a string")
            if not all(_is_int(item[k]) for k in _LINE_KEYS[1:]):
                raise bad("quantity and amounts must be integers (no float, no bool)")
    elif not isinstance(v, str):
        raise bad("must be a string")


def _validate(rows: Sequence[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i, row in enumerate(rows):
        where = f"extraction row {i}"
        if not isinstance(row, dict) or not isinstance(row.get("source_file"), str):
            raise ExtractionSchemaError(f"{where}: needs a string source_file")
        where = f"{where} ({row['source_file']})"
        fields = row.get("fields")
        if not isinstance(fields, dict):
            raise ExtractionSchemaError(f"{where}: fields must be an object")
        for name, entry in fields.items():
            if name not in GRADED_FIELDS and name not in IGNORED_FIELDS:
                raise ExtractionSchemaError(f"{where}: unknown field {name!r}")
            if not isinstance(entry, dict) or len(entry) != 1 or not (
                    "value" in entry or "unreadable" in entry):
                raise ExtractionSchemaError(
                    f"{where}: {name} must be {{\"value\": ...}} or {{\"unreadable\": reason}}")
            if "unreadable" in entry:
                if not isinstance(entry["unreadable"], str) or not entry["unreadable"].strip():
                    raise ExtractionSchemaError(f"{where}: {name} unreadable needs a reason string")
            elif name in GRADED_FIELDS:
                _check_value(name, entry["value"], where)
        if row["source_file"] in out:
            raise ExtractionSchemaError(f"{where}: duplicate source_file")
        out[row["source_file"]] = row
    return out


# --------------------------------------------------------------------------
# Comparison rules (eval/README.md, "Extraction scoring")
# --------------------------------------------------------------------------


def _ws(s: str) -> str:
    return " ".join(s.split())


def _name(s: str) -> str:
    return _ws(s).casefold().strip(" ,.")


def _address(s: str) -> list[str]:
    return [_ws(p).casefold() for p in re.split(r"[\n,]", s) if p.strip()]


def _lines(items: list[dict]) -> Counter:
    return Counter(
        (_ws(i["description"]).casefold(), i["quantity"], i["unit_amount_raw"], i["line_total_raw"])
        for i in items
    )


_NORMALISE = {
    "vendor_name": _name,
    "vendor_address": _address,
    "vendor_email": lambda s: s.strip().casefold(),
    "pay_to_address": lambda s: s.strip().lower(),
    "line_items": _lines,
}


def _equal(name: str, got: Any, want: Any) -> bool:
    norm = _NORMALISE.get(name)
    if norm is None:
        return got == want
    return norm(got) == norm(want)


# --------------------------------------------------------------------------
# Layouts
# --------------------------------------------------------------------------


def layout_from_text(text: str) -> str:
    """Name a layout from the first non-blank line of a PDF's text."""
    first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
    if first.startswith("COMMERCIAL INVOICE"):
        return "commercial_invoice"
    if first.startswith("BILLING STATEMENT"):
        return "billing_statement"
    if first.startswith("INVOICE"):
        return "invoice"
    return "unknown"


def detect_layouts(pdf_dir: str | Path) -> dict[str, str]:
    from pypdf import PdfReader  # only needed for detection, not for scoring

    out = {}
    for p in sorted(Path(pdf_dir).glob("*.pdf")):
        out[p.name] = layout_from_text(PdfReader(p).pages[0].extract_text() or "")
    return out


# --------------------------------------------------------------------------
# Scoring
# --------------------------------------------------------------------------


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else float(Fraction(num, den))


def _empty() -> dict:
    return {f: Counter() for f in GRADED_FIELDS}


def _block(counts: dict[str, Counter], n: int, all_ok: int, confident: int) -> dict:
    fields = {}
    for f in GRADED_FIELDS:
        c = counts[f]
        read = c["correct"] + c["wrong"]
        fields[f] = {
            "correct": c["correct"],
            "wrong": c["wrong"],
            "unreadable": c["unreadable"],
            "missing": c["missing"],
            "accuracy": _ratio(c["correct"], n),
            "confident_error_rate": _ratio(c["wrong"], read),
        }
    return {
        "n": n,
        "fields": fields,
        "invoices_all_correct": all_ok,
        "invoices_with_confident_error": confident,
    }


def score_extractions(invoice_records: Sequence[dict], rows: Sequence[dict],
                      layouts: dict[str, str]) -> dict:
    truth = {f"{r['invoice_id']}.pdf": r for r in invoice_records}
    preds = _validate(rows)

    tallies: dict[str, dict] = {}  # layout -> {"counts", "n", "all_ok", "confident"}
    total = {"counts": _empty(), "n": 0, "all_ok": 0, "confident": 0}

    for src in sorted(truth):
        rec = truth[src]
        fields = preds.get(src, {}).get("fields", {})
        layout = layouts.get(src, "unknown")
        if layout not in LAYOUTS:
            layout = "unknown"
        t = tallies.setdefault(layout, {"counts": _empty(), "n": 0, "all_ok": 0, "confident": 0})
        buckets = {}
        for f in GRADED_FIELDS:
            entry = fields.get(f)
            if entry is None:
                b = "missing"
            elif "unreadable" in entry:
                b = "unreadable"
            else:
                b = "correct" if _equal(f, entry["value"], rec[f]) else "wrong"
            buckets[f] = b
        for agg in (t, total):
            agg["n"] += 1
            for f, b in buckets.items():
                agg["counts"][f][b] += 1
            agg["all_ok"] += all(b == "correct" for b in buckets.values())
            agg["confident"] += any(b == "wrong" for b in buckets.values())

    return {
        "scorer": "extraction",
        "scorer_version": EXTRACTION_SCORER_VERSION,
        "overall": _block(total["counts"], total["n"], total["all_ok"], total["confident"]),
        "by_layout": {k: _block(v["counts"], v["n"], v["all_ok"], v["confident"])
                      for k, v in sorted(tallies.items())},
        "integrity": {
            "missing_rows": sorted(set(truth) - set(preds)),
            "unknown_files": sorted(set(preds) - set(truth)),
        },
        "not_scored": list(NOT_SCORED),
    }


# --------------------------------------------------------------------------
# Summary and CLI
# --------------------------------------------------------------------------


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.3f}"


def format_summary(result: dict) -> str:
    lines = [f"Extraction scorer v{result['scorer_version']}"]
    blocks = [("overall", result["overall"])] + [
        (f"layout {k}", v) for k, v in result["by_layout"].items()]
    for title, b in blocks:
        lines += [
            "",
            f"{title}: {b['n']} invoices, all fields correct {b['invoices_all_correct']}, "
            f"with a confident error {b['invoices_with_confident_error']}",
            f"  {'field':<16}{'accuracy':>9}{'correct':>9}{'wrong':>7}{'unread':>8}"
            f"{'missing':>9}{'conf.err':>10}",
        ]
        for f, m in b["fields"].items():
            lines.append(
                f"  {f:<16}{_pct(m['accuracy']):>9}{m['correct']:>9}{m['wrong']:>7}"
                f"{m['unreadable']:>8}{m['missing']:>9}{_pct(m['confident_error_rate']):>10}")
    integ = result["integrity"]
    if integ["missing_rows"] or integ["unknown_files"]:
        lines += ["", f"missing rows: {len(integ['missing_rows'])}, "
                      f"unknown files: {len(integ['unknown_files'])}"]
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.extraction", description=__doc__.split("\n")[0])
    ap.add_argument("--invoices", required=True, help="hidden invoice records (invoices.json)")
    ap.add_argument("--extractions", required=True, help="parse_invoice output (extractions.jsonl)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--layouts", help="JSON map of PDF file name to layout")
    src.add_argument("--pdf-dir", help="detect layouts from the PDFs' first text line")
    ap.add_argument("--out", help="write the result JSON here")
    args = ap.parse_args(argv)

    try:
        records = json.loads(Path(args.invoices).read_text())
        rows = load_extractions(args.extractions)
        if args.layouts:
            layouts = json.loads(Path(args.layouts).read_text())
        elif args.pdf_dir:
            layouts = detect_layouts(args.pdf_dir)
        else:
            layouts = {}
        result = score_extractions(records, rows, layouts)
    except ExtractionSchemaError as e:
        print(f"schema error: {e}", file=sys.stderr)
        return 2
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(format_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
