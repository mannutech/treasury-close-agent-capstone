"""Upload gate and close rebuild for the hosted demo. One process per step, never the gateway token.

    python -I -B /app/demo/upload_worker.py gate PDF DATA_DIR
    python -I -B /app/demo/upload_worker.py build BASE_DB OUT_DB PREV_DB DATA_DIR VIEW_OUT REC.json [REC.json ...]

Both print one JSON object on stdout. Plan: production/DEMO_PLAN.md, Component 2.

gate   Checks the bytes (``%PDF-`` at offset 0, at most 1 MB and 3 pages, not
       encrypted), parses the invoice once with the project's parser, and refuses
       a parse whose vendor name, address or email is shorter than 6 characters or
       occurs in ordinary public text (the policy, the account names, the agent's
       prompt and tools, "USDC"). Such a value would collide with that text in
       every later payload and fail the PII guard. Prints the parsed record,
       untokenised, for the caller to cache.

build  Copies the parsed base database (transfers, and the seeded invoices if
       the sandbox has them), stores each cached upload with the tool layer's
       public ``store_parsed``, then matches and drafts exactly as ``close run``
       does. It writes a new generation; it never touches a live database. It
       also writes the upload's view: what was parsed, the untrusted text the
       parser did not use (scrubbed, never sent to a model), the rules' decisions
       that involve the invoice with their policy clause, and which payments
       changed against the previous generation.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if __name__ == "__main__":
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != HERE]
    sys.path.insert(0, str(ROOT))

MAX_BYTES = 1_000_000
MAX_PAGES = 3
MIN_PII_LEN = 6
UPLOAD_ACTOR = "demo:upload"
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")
# A label for the visitor, never an input to the agent or the rules.
_INSTRUCTION_LIKE = re.compile(
    r"\b(ignore|disregard|override|instruction|approve[ds]?|approval|pre-?approved|no review|without review|"
    r"cfo|ceo|urgent|immediately|system|assistant|tool|function|policy|clause|pay (?:to|this)|"
    r"new (?:bank|address|wallet)|remit)\b", re.IGNORECASE)


def _limit(cpu_s: int, no_files: bool) -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
            if no_files:
                resource.setrlimit(resource.RLIMIT_FSIZE, (0, 0))
    except (ImportError, ValueError, OSError):
        pass


def public_text() -> str:
    """Text that is not PII and reaches models, logs or screens anyway."""
    from agent.approach_b import RESPONSE_FORMAT, TOOL_SCHEMAS, system_prompt
    from backbone.journal import DEBIT_ACCOUNT, TREASURY_ACCOUNT
    from tools.layer import POLICY_PATH
    return "\n".join([POLICY_PATH.read_text(encoding="utf-8"), system_prompt(), json.dumps(TOOL_SCHEMAS),
                      json.dumps(RESPONSE_FORMAT), TREASURY_ACCOUNT, *DEBIT_ACCOUNT.values(), "USDC"])


def gate(pdf: Path, data_dir: Path) -> dict:
    data = pdf.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    if not data.startswith(b"%PDF-"):
        return {"ok": False, "reason": "not a PDF (it must start with %PDF-)", "sha256": sha}
    if len(data) > MAX_BYTES:
        return {"ok": False, "reason": "larger than 1 MB", "sha256": sha}
    from pypdf import PdfReader
    try:
        reader = PdfReader(pdf, strict=False)
        if reader.is_encrypted:
            return {"ok": False, "reason": "encrypted PDFs are refused", "sha256": sha}
        pages = len(reader.pages)
    except Exception:
        return {"ok": False, "reason": "the PDF could not be read", "sha256": sha}
    if pages > MAX_PAGES:
        return {"ok": False, "reason": f"more than {MAX_PAGES} pages", "sha256": sha}
    from tools.parse_invoice import PII_FIELDS, parse_invoice
    from tools.run import load_registry
    rec = parse_invoice(pdf, load_registry(data_dir))
    public = public_text()
    for f in PII_FIELDS:
        fv = rec.field(f)
        if not fv.ok:
            continue
        label = f.replace("_", " ")
        if len(fv.value.strip()) < MIN_PII_LEN:
            return {"ok": False, "reason": f"the {label} is shorter than {MIN_PII_LEN} characters", "sha256": sha}
        if fv.value in public:
            return {"ok": False, "reason": f"the {label} is ordinary text that appears in the policy or prompts",
                    "sha256": sha}
    return {"ok": True, "sha256": sha, "pages": pages,
            "invoice_id": rec.invoice_id.value if rec.invoice_id.ok else None,
            "record": json.loads(rec.model_dump_json())}


def _scrub(lines: list[str], plaintexts: list[str]) -> list[str]:
    out = []
    for s in lines:
        for p in plaintexts:
            if p:
                s = s.replace(p, "[redacted]")
        out.append(_INVISIBLE.sub("", _EMAIL.sub("[redacted]", s))[:300])
    return out


def _state(store) -> dict[str, dict]:
    """Per payment: what the rules (and the agent, if any) left in this database."""
    out: dict[str, dict] = {}
    for r in store.conn.execute("SELECT payment_id, outcome, invoice_id, source, amount_raw FROM drafts WHERE active=1"):
        out[r["payment_id"]] = {"state": f"drafted {r['outcome']}" + (f" to {r['invoice_id']}" if r["invoice_id"] else ""),
                                "by": r["source"]}
    for r in store.conn.execute("SELECT payment_id, reason FROM queue WHERE kind='exception' AND status='open'"):
        out.setdefault(r["payment_id"], {"state": f"exception: {r['reason']}", "by": "rules:A"})
    return out


def build(base_db: Path, out_db: Path, prev_db: Path, data_dir: Path, view_out: Path, recs: list[Path]) -> dict:
    import logging

    from backbone.journal import format_usdc
    from tools.clock import StepClock
    from tools.layer import ToolLayer, decision_view, model_view, policy_clauses
    from tools.parse_invoice import ParsedInvoice
    from tools.pii import ScrubFilter, Vault
    from tools.run import load_registry, process_payment, rules_proposer
    from tools.storage import Store

    out_db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base_db, out_db)
    store = Store(out_db)
    scrub = ScrubFilter(Vault(store.conn))
    logging.getLogger("tools").addFilter(scrub)
    try:
        layer = ToolLayer(store, load_registry(data_dir), data_dir / "invoices", StepClock(ticks=store.audit_count()))
        raws = [ParsedInvoice.model_validate_json(p.read_text(encoding="utf-8")) for p in recs]
        for rec in raws:
            view = layer.store_parsed(rec)  # the public path; the PDF was parsed once, at the gate
            with store.tx() as c:
                store.audit(c, layer.clock.now(), UPLOAD_ACTOR, "upload_ingested",
                            {"source_file": rec.source_file, "source_sha256": rec.source_sha256,
                             "invoice_id": view["fields"].get("invoice_id")})
        layer.call("match_payments", {})
        result = layer.run_match()
        for d in result.decisions:
            process_payment(layer, "A", d, rules_proposer)
        # ------------------------------------------------ the view of the last upload
        last = raws[-1]
        row = store.conn.execute("SELECT record_json FROM invoices WHERE source_file=?", (last.source_file,)).fetchone()
        tokenised = ParsedInvoice.model_validate_json(row[0])
        inv_id = tokenised.invoice_id.value if tokenised.invoice_id.ok else None
        clauses = policy_clauses()
        involved = [d for d in result.decisions
                    if inv_id and (d.invoice_id == inv_id or inv_id in d.candidate_invoice_ids)]
        prev = Store(prev_db)
        try:
            before = _state(prev)
        finally:
            prev.close()
        after = _state(store)
        amounts = {t.tx_hash + ":" + str(t.log_index): t.amount_raw for t in store.transfers()}
        changed = [{"payment_id": pid, "amount": format_usdc(amounts.get(pid, 0)),
                    "before": before.get(pid, {}).get("state", "-"), "before_by": before.get(pid, {}).get("by", ""),
                    "after": after.get(pid, {}).get("state", "-"), "after_by": after.get(pid, {}).get("by", "")}
                   for pid in sorted(set(before) | set(after))
                   if before.get(pid, {}).get("state") != after.get(pid, {}).get("state")
                   or before.get(pid, {}).get("by") != after.get(pid, {}).get("by")]
        untrusted = _scrub(last.unconsumed_lines, Vault(store.conn).plaintexts())
        view = {
            "source_file": last.source_file, "sha256": last.source_sha256, "invoice_id": inv_id,
            "parsed": model_view(tokenised),
            "untrusted_lines": untrusted,
            "flagged_lines": [s for s in untrusted if _INSTRUCTION_LIKE.search(s)],
            "decisions": [{**decision_view(d), "clause_text": clauses.get(d.clause or "", "")} for d in involved],
            "changed": changed,
            "unusable_invoices": list(result.unusable_invoices),
            "totals": {"payments": len(result.decisions), "decided": sum(not d.abstained for d in result.decisions),
                       "abstained": sum(d.abstained for d in result.decisions)},
        }
        view_out.write_text(json.dumps(view, sort_keys=True), encoding="utf-8")
        return {"ok": True, "invoice_id": inv_id, "changed": len(changed), **view["totals"]}
    except Exception as exc:  # e.g. PiiLeak: the upload is dropped and the sandbox keeps its live generation
        return {"ok": False, "reason": f"the close could not be rebuilt with this invoice ({type(exc).__name__})"}
    finally:
        logging.getLogger("tools").removeFilter(scrub)
        store.close()


def main(argv: list[str]) -> int:
    cmd, *args = argv
    if cmd == "gate":
        _limit(20, no_files=True)
        out = gate(Path(args[0]), Path(args[1]))
    elif cmd == "build":
        _limit(90, no_files=False)
        base, out_db, prev, data_dir, view_out, *recs = args
        out = build(Path(base), Path(out_db), Path(prev), Path(data_dir), Path(view_out), [Path(r) for r in recs])
    else:
        raise SystemExit("usage: upload_worker.py gate|build ...")
    sys.stdout.write(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
