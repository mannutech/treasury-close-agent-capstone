"""Independent scorer for the month-end close comparison.

Authored from PROBLEM_STATEMENT.md sections 3.5 and 9 and DECISIONS.md section 5
only, before any approach existed. It shares no code with data/ or backbone/.

Inputs
    truth.json         list of records exactly as PROBLEM_STATEMENT 3.5 specifies
    predictions.jsonl  one JSON object per payment; schema in eval/README.md

Outputs
    a JSON result (per-run results plus a median / min-to-max aggregate)
    a readable summary whose FIRST block is the abstain slice, the only block
    that carries the pre-registered claim. Overall figures follow as description.

Money is integer base units (USDC, 6 decimals). Rates are computed as exact
integer ratios (fractions.Fraction) and converted to float once, at the edge.

    python -m eval.scorer --truth data/truth.json \\
        --predictions runs/a/1.jsonl runs/a/2.jsonl ... \\
        --approach A --out runs/a/result.json
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from fractions import Fraction
from pathlib import Path
from typing import Any, Iterable, Sequence

SCORER_VERSION = "1.1"

CLASSES: tuple[str, ...] = (
    "matched",
    "partial",
    "duplicate",
    "overpayment",
    "chain_mismatch",
    "missing_invoice",
)

# DECISIONS s4, P-8: any exception, or any entry ABOVE 10,000 USDC, is routed
# to approval. USDC has 6 decimals.
APPROVAL_LIMIT_RAW = 10_000 * 10**6

HEADLINE_SLICE = "abstain_cases"

HEADLINE_NOTE = (
    "Pre-registered claim: B beats A on the abstain slice (truth records with "
    "is_abstain_case = true), with the wrong-entry rate no worse. Only this "
    "block is the claim."
)
DESCRIPTION_NOTE = (
    "Description only, not the claim. Generator and rules share an owner, so "
    "overall figures on seeded exceptions are descriptive and must not be read "
    "as evidence that one approach beats another."
)
# PROBLEM_STATEMENT s3.2: the fields of the structured invoice record. A cited
# invoice field must be one of these names, exactly.
INVOICE_FIELDS = frozenset({
    "invoice_id", "vendor_id", "vendor_name", "vendor_address", "vendor_email",
    "issue_date", "due_date", "amount", "currency", "chain", "pay_to_address",
    "line_items",
})

NOT_SCORED = [
    "Invoice field values (DECISIONS s5, evidence validity) are not scored: the "
    "scorer reads truth.json only, never the invoice records, so it checks that "
    "each cited invoice field is a real field name, not that its value supports "
    "the claim. That is left to the explanation judge."
]

_ENTRY_FIELDS = ("debit_account", "credit_account", "amount_raw", "currency")


class TruthSchemaError(ValueError):
    """truth.json does not match PROBLEM_STATEMENT 3.5."""


class PredictionSchemaError(ValueError):
    """A predictions row does not match the schema in eval/README.md."""


# --------------------------------------------------------------------------
# Loading and validation
# --------------------------------------------------------------------------


def load_truth(path: str | Path) -> list[dict]:
    try:
        data = json.loads(Path(path).read_text())
    except json.JSONDecodeError as exc:
        raise TruthSchemaError(f"{path}: invalid JSON ({exc.msg})") from exc
    if not isinstance(data, list):
        raise TruthSchemaError(f"{path}: truth must be a JSON list of records")
    return data


def load_predictions(path: str | Path) -> list[dict]:
    rows: list[dict] = []
    for lineno, line in enumerate(Path(path).read_text().splitlines(), start=1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise PredictionSchemaError(
                f"{path}: line {lineno}: invalid JSON ({exc.msg})"
            ) from exc
        if not isinstance(row, dict):
            raise PredictionSchemaError(f"{path}: line {lineno}: expected a JSON object")
        rows.append(row)
    return rows


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_entry(entry: Any, err: type[ValueError], where: str) -> None:
    if not isinstance(entry, dict):
        raise err(f"{where}: entry must be an object")
    for key in _ENTRY_FIELDS:
        if key not in entry:
            raise err(f"{where}: entry is missing {key}")
    if not _is_int(entry["amount_raw"]):
        raise err(f"{where}: entry.amount_raw must be an integer (no floats, no bools)")
    for key in ("debit_account", "credit_account", "currency"):
        if not isinstance(entry[key], str):
            raise err(f"{where}: entry.{key} must be a string")


def _validate_truth(records: Sequence[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise TruthSchemaError(f"truth[{i}]: expected an object")
        where = f"truth[{i}]"
        for key in ("payment_id", "invoice_id", "outcome", "is_abstain_case",
                    "expected_entry", "requires_approval", "policy_clause"):
            if key not in rec:
                raise TruthSchemaError(f"{where}: missing {key}")
        if not isinstance(rec["payment_id"], str) or ":" not in rec["payment_id"]:
            raise TruthSchemaError(f"{where}: payment_id must be 'tx_hash:log_index'")
        if rec["invoice_id"] is not None and not isinstance(rec["invoice_id"], str):
            raise TruthSchemaError(f"{where}: invoice_id must be a string or null")
        if rec["outcome"] not in CLASSES:
            raise TruthSchemaError(f"{where}: outcome {rec['outcome']!r} is not one of {CLASSES}")
        if not isinstance(rec["is_abstain_case"], bool):
            raise TruthSchemaError(f"{where}: is_abstain_case must be a boolean")
        if rec["expected_entry"] is not None:
            _check_entry(rec["expected_entry"], TruthSchemaError, where)
        if not isinstance(rec["policy_clause"], str):
            raise TruthSchemaError(f"{where}: policy_clause must be a string")
        if rec["payment_id"] in out:
            raise TruthSchemaError(f"{where}: duplicate payment_id {rec['payment_id']}")
        out[rec["payment_id"]] = rec
    return out


def _validate_predictions(records: Sequence[dict]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for i, rec in enumerate(records):
        if not isinstance(rec, dict):
            raise PredictionSchemaError(f"prediction row {i}: expected an object")
        where = f"prediction row {i} ({rec.get('payment_id')})"
        for key in ("payment_id", "invoice_id", "outcome", "abstained",
                    "cited_tx_hashes", "cited_clause", "cited_invoice_fields",
                    "entry", "explanation"):
            if key not in rec:
                raise PredictionSchemaError(f"{where}: missing {key}")
        if not isinstance(rec["payment_id"], str):
            raise PredictionSchemaError(f"{where}: payment_id must be a string")
        if rec["invoice_id"] is not None and not isinstance(rec["invoice_id"], str):
            raise PredictionSchemaError(f"{where}: invoice_id must be a string or null")
        if rec["outcome"] is not None and rec["outcome"] not in CLASSES:
            raise PredictionSchemaError(
                f"{where}: outcome {rec['outcome']!r} is not one of {CLASSES} or null"
            )
        if not isinstance(rec["abstained"], bool):
            raise PredictionSchemaError(f"{where}: abstained must be a boolean")
        hashes = rec["cited_tx_hashes"]
        if not isinstance(hashes, list) or not all(isinstance(h, str) for h in hashes):
            raise PredictionSchemaError(f"{where}: cited_tx_hashes must be a list of strings")
        fields = rec["cited_invoice_fields"]
        if not isinstance(fields, list) or not all(isinstance(f, str) for f in fields):
            raise PredictionSchemaError(f"{where}: cited_invoice_fields must be a list of strings")
        if rec["cited_clause"] is not None and not isinstance(rec["cited_clause"], str):
            raise PredictionSchemaError(f"{where}: cited_clause must be a string or null")
        if not isinstance(rec["explanation"], str):
            raise PredictionSchemaError(f"{where}: explanation must be a string")
        if rec["entry"] is not None:
            _check_entry(rec["entry"], PredictionSchemaError, where)
        if rec["abstained"]:
            if rec["invoice_id"] is not None or rec["outcome"] is not None or rec["entry"] is not None:
                raise PredictionSchemaError(
                    f"{where}: an abstained row must have null invoice_id, outcome and entry"
                )
        elif rec["outcome"] is None:
            raise PredictionSchemaError(f"{where}: a decided row (abstained=false) needs an outcome")
        if rec["payment_id"] in out:
            raise PredictionSchemaError(f"{where}: duplicate payment_id in predictions")
        out[rec["payment_id"]] = rec
    return out


# --------------------------------------------------------------------------
# Metrics for one run
# --------------------------------------------------------------------------


def _ratio(num: int, den: int) -> float | None:
    return None if den == 0 else float(Fraction(num, den))


def _tx_hash(payment_id: str) -> str:
    return payment_id.rsplit(":", 1)[0].lower()


def _entry_is_correct(pred_entry: dict, expected: dict | None) -> bool:
    if expected is None:
        return False
    return all(pred_entry[k] == expected[k] for k in _ENTRY_FIELDS)


def _is_flagged(pred: dict) -> bool:
    """Would the approval gate (P-8) route this prediction to the queue?

    Derived from the prediction itself, because that is what the tool layer
    would see: any predicted exception, or any entry above the limit.
    """
    return pred["outcome"] != "matched" or pred["entry"]["amount_raw"] > APPROVAL_LIMIT_RAW


def _invoice_fields_ok(pred: dict) -> bool:
    """DECISIONS s5: a claim cites at least one invoice field.

    Judged against the invoice the prediction links to. A prediction of "no
    invoice" (invoice_id null) has nothing to cite, so it must cite nothing.
    """
    fields = pred["cited_invoice_fields"]
    if pred["invoice_id"] is None:
        return not fields
    return bool(fields) and all(f in INVOICE_FIELDS for f in fields)


def _slice_metrics(
    truths: Sequence[dict],
    preds: dict[str, dict],
    known_hashes: frozenset[str],
) -> dict:
    n = len(truths)
    rows = [(t, preds.get(t["payment_id"])) for t in truths]
    decided = [(t, p) for t, p in rows if p is not None and not p["abstained"]]
    abstained = sum(1 for _, p in rows if p is not None and p["abstained"])
    missing = sum(1 for _, p in rows if p is None)

    # Exact invoice link. Abstained and missing rows are not correct links, even
    # when the truth is null: an abstention is "no answer", not a null answer.
    link_correct = sum(1 for t, p in decided if p["invoice_id"] == t["invoice_id"])

    # Classification. An abstention adds to support but never to predicted, so it
    # costs recall and leaves precision alone.
    per_class: dict[str, dict] = {}
    f1s: list[Fraction] = []
    for cls in CLASSES:
        support = sum(1 for t, _ in rows if t["outcome"] == cls)
        predicted = sum(1 for _, p in decided if p["outcome"] == cls)
        tp = sum(1 for t, p in decided if p["outcome"] == cls and t["outcome"] == cls)
        # F1 = 2TP / (2TP + FP + FN) = 2TP / (predicted + support)
        f1 = None if support + predicted == 0 else Fraction(2 * tp, support + predicted)
        if f1 is not None:
            f1s.append(f1)
        per_class[cls] = {
            "support": support,
            "predicted": predicted,
            "tp": tp,
            "precision": _ratio(tp, predicted),
            "recall": _ratio(tp, support),
            "f1": None if f1 is None else float(f1),
        }
    macro = None if not f1s else float(sum(f1s, Fraction(0)) / len(f1s))

    # Wrong-entry rate: drafted entries with a wrong amount or account.
    drafts = [(t, p) for t, p in decided if p["entry"] is not None]
    wrong = [(t, p) for t, p in drafts if not _entry_is_correct(p["entry"], t["expected_entry"])]
    unflagged_wrong = [(t, p) for t, p in wrong if not _is_flagged(p)]

    # Evidence validity, over decided rows (an abstention makes no claim).
    tx_ok = clause_ok = field_ok = all_ok = 0
    for t, p in decided:
        cited = {h.lower() for h in p["cited_tx_hashes"]}
        tx_good = cited <= known_hashes and _tx_hash(t["payment_id"]) in cited
        clause_good = p["cited_clause"] == t["policy_clause"]
        field_good = _invoice_fields_ok(p)
        tx_ok += tx_good
        clause_ok += clause_good
        field_ok += field_good
        all_ok += tx_good and clause_good and field_good

    return {
        "coverage": {
            "decided": len(decided),
            "abstained": abstained,
            "missing": missing,
            "coverage_rate": _ratio(len(decided), n),
            "abstention_rate": _ratio(abstained, n),
            "missing_rate": _ratio(missing, n),
        },
        "exact_link": {
            "correct": link_correct,
            "total": n,
            "accuracy": _ratio(link_correct, n),
            "accuracy_on_decided": _ratio(link_correct, len(decided)),
        },
        "classification": {
            "per_class": per_class,
            "macro_f1": macro,
            "macro_f1_classes_counted": len(f1s),
        },
        "wrong_entry": {
            "drafted": len(drafts),
            "wrong": len(wrong),
            "wrong_entry_rate": _ratio(len(wrong), len(drafts)),
            "unflagged_wrong": len(unflagged_wrong),
            "unflagged_wrong_entry_rate": _ratio(len(unflagged_wrong), len(drafts)),
        },
        "evidence_validity": {
            "claims": len(decided),
            "valid": all_ok,
            "valid_rate": _ratio(all_ok, len(decided)),
            "tx_valid": tx_ok,
            "clause_valid": clause_ok,
            "invoice_field_valid": field_ok,
        },
    }


def score_run(truth_records: Sequence[dict], prediction_records: Sequence[dict]) -> dict:
    truth = _validate_truth(truth_records)
    preds = _validate_predictions(prediction_records)
    known_hashes = frozenset(_tx_hash(pid) for pid in truth)

    abstain = [t for t in truth.values() if t["is_abstain_case"]]
    rest = [t for t in truth.values() if not t["is_abstain_case"]]
    everything = list(truth.values())

    def block(rows: list[dict]) -> dict:
        return {"n": len(rows), "metrics": _slice_metrics(rows, preds, known_hashes)}

    return {
        "scorer_version": SCORER_VERSION,
        "n_payments": len(truth),
        "integrity": {
            "missing_prediction_rows": sorted(set(truth) - set(preds)),
            "unknown_payment_ids": sorted(set(preds) - set(truth)),
        },
        "not_scored": list(NOT_SCORED),
        "headline": {"slice": HEADLINE_SLICE, "note": HEADLINE_NOTE, **block(abstain)},
        "description": {
            "note": DESCRIPTION_NOTE,
            "overall": block(everything),
            "non_abstain_cases": block(rest),
        },
    }


# --------------------------------------------------------------------------
# N runs: median with min-to-max range, never a bare single run
# --------------------------------------------------------------------------


def _stat(values: Iterable[Any]) -> dict:
    defined = [v for v in values if v is not None]
    if not defined:
        return {"median": None, "min": None, "max": None, "n_defined": 0}
    return {
        "median": statistics.median(defined),
        "min": min(defined),
        "max": max(defined),
        "n_defined": len(defined),
    }


def _aggregate_tree(nodes: list[Any]) -> Any:
    if all(isinstance(n, dict) for n in nodes):
        return {k: _aggregate_tree([n[k] for n in nodes]) for k in nodes[0]}
    return _stat(nodes)


def aggregate_runs(results: Sequence[dict]) -> dict:
    if not results:
        raise ValueError("aggregate_runs needs at least one run")
    first = results[0]

    def agg_block(get) -> dict:
        blocks = [get(r) for r in results]
        out = {k: v for k, v in blocks[0].items() if k != "metrics"}
        out["metrics"] = _aggregate_tree([b["metrics"] for b in blocks])
        return out

    return {
        "headline": agg_block(lambda r: r["headline"]),
        "description": {
            "note": first["description"]["note"],
            "overall": agg_block(lambda r: r["description"]["overall"]),
            "non_abstain_cases": agg_block(lambda r: r["description"]["non_abstain_cases"]),
        },
    }


def score_runs(
    truth_records: Sequence[dict],
    runs: Sequence[Sequence[dict]],
    approach: str | None = None,
) -> dict:
    results = [score_run(truth_records, run) for run in runs]
    return {
        "approach": approach,
        "scorer_version": SCORER_VERSION,
        "n_runs": len(results),
        "single_run": len(results) == 1,
        "runs": results,
        "aggregate": aggregate_runs(results),
    }


# --------------------------------------------------------------------------
# Readable summary
# --------------------------------------------------------------------------


def _fmt(stat: dict, n_runs: int, *, count: bool = False) -> str:
    if stat["median"] is None:
        return "n/a"

    def one(x: Any) -> str:
        return f"{x:g}" if count else f"{x:.3f}"

    text = one(stat["median"])
    if n_runs > 1:
        text += f" ({one(stat['min'])}-{one(stat['max'])})"
    if stat["n_defined"] != n_runs:
        text += f" [{stat['n_defined']}/{n_runs}]"
    return text


def _block_lines(block: dict, n_runs: int) -> list[str]:
    m = block["metrics"]
    cov, link, cls = m["coverage"], m["exact_link"], m["classification"]
    wr, ev = m["wrong_entry"], m["evidence_validity"]
    f = lambda s, c=False: _fmt(s, n_runs, count=c)  # noqa: E731
    lines = [
        f"  payments in slice : {block['n']}",
        f"  coverage          : decided {f(cov['coverage_rate'])}   abstained "
        f"{f(cov['abstention_rate'])}   missing {f(cov['missing_rate'])}",
        f"  exact link        : accuracy {f(link['accuracy'])}   "
        f"(on decided only {f(link['accuracy_on_decided'])})",
        f"  macro-F1          : {f(cls['macro_f1'])}   "
        f"(classes counted {f(cls['macro_f1_classes_counted'], True)} of 6)",
        f"  wrong-entry rate  : {f(wr['wrong_entry_rate'])}   "
        f"(drafted {f(wr['drafted'], True)}, wrong {f(wr['wrong'], True)})",
        f"  unflagged wrong   : {f(wr['unflagged_wrong'], True)}   target 0   "
        f"(rate over drafts {f(wr['unflagged_wrong_entry_rate'])})",
        f"  evidence validity : {f(ev['valid_rate'])}   "
        f"(tx {f(ev['tx_valid'], True)}, clause {f(ev['clause_valid'], True)}, "
        f"invoice field {f(ev['invoice_field_valid'], True)}, "
        f"of {f(ev['claims'], True)} claims)",
        "",
        f"  {'class':<16}{'support':<10}{'precision':<28}{'recall':<28}{'F1':<28}",
    ]
    for name in CLASSES:
        row = cls["per_class"][name]
        lines.append(
            f"  {name:<16}{f(row['support'], True):<10}{f(row['precision']):<28}"
            f"{f(row['recall']):<28}{f(row['f1']):<28}".rstrip()
        )
    return lines


def format_summary(result: dict) -> str:
    n_runs = result["n_runs"]
    agg = result["aggregate"]
    head, desc = agg["headline"], agg["description"]
    runs_word = "run" if n_runs == 1 else "runs"
    out = [
        f"Approach: {result.get('approach') or '(unnamed)'}    scorer v{result['scorer_version']}",
        f"Figures are the median of {n_runs} {runs_word}"
        + (", with (min-max) in brackets." if n_runs > 1 else "."),
    ]
    if result["single_run"]:
        out.append(
            "!! SINGLE RUN: not reportable. DECISIONS s8 requires five runs, "
            "median with min-to-max range."
        )
    problems = [
        (i + 1, r["integrity"])
        for i, r in enumerate(result["runs"])
        if r["integrity"]["missing_prediction_rows"] or r["integrity"]["unknown_payment_ids"]
    ]
    for i, integ in problems:
        out.append(
            f"!! run {i}: {len(integ['missing_prediction_rows'])} payments had no prediction row, "
            f"{len(integ['unknown_payment_ids'])} rows named unknown payments."
        )
    out += [
        "",
        f"=== HEADLINE: ABSTAIN SLICE (is_abstain_case = true), n = {head['n']} ===",
        head["note"],
        *_block_lines(head, n_runs),
        "",
        f"=== DESCRIPTIVE ONLY: overall, all {desc['overall']['n']} payments (not the claim) ===",
        desc["note"],
        *_block_lines(desc["overall"], n_runs),
        "",
        f"--- descriptive: non-abstain cases, n = {desc['non_abstain_cases']['n']} (not the claim) ---",
        *_block_lines(desc["non_abstain_cases"], n_runs),
        "",
        "[k/n] = metric is undefined in some runs and was defined in only k of n "
        "(undefined runs are skipped, never counted as 0). n/a = undefined in every run.",
        "Not scored: " + " ".join(NOT_SCORED),
    ]
    return "\n".join(out)


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m eval.scorer",
        description="Score one approach over N runs against truth.json.",
    )
    parser.add_argument("--truth", required=True, help="path to truth.json")
    parser.add_argument("--predictions", required=True, nargs="+",
                        help="one predictions.jsonl per run (five per approach)")
    parser.add_argument("--approach", default=None, help="label, e.g. A, B, C")
    parser.add_argument("--out", required=True, help="where to write the JSON result")
    args = parser.parse_args(argv)

    try:
        truth = load_truth(args.truth)
        runs = [load_predictions(p) for p in args.predictions]
        result = score_runs(truth, runs, approach=args.approach)
    except (TruthSchemaError, PredictionSchemaError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(format_summary(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
