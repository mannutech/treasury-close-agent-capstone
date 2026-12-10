"""Boot for the hosted demo: the seeded data, the databases every sandbox starts from, the sample pack.

Built once per process, in well under a minute even at 0.1 CPU:

- ``base_empty.db``: the month's transfers, ingested. No invoices.
- ``base_full.db``:  the same, plus the 120 seeded invoice PDFs parsed by the
  ``parse_invoice`` tool.
- ``template_<mode>.db``: a base, matched and drafted by approach A exactly as
  ``close run`` does it (``match_payments``, then ``process_payment`` with the
  rules' proposer). A new sandbox is a copy of one; an upload rebuild starts
  from a base and replays the sandbox's uploads first.
- ``samples/``: the PDFs a visitor can upload without bringing their own, with
  a manifest: the 120 seeded invoices and the 30 adversarial pairs (a clean and
  an injected twin each, which share an invoice id).

Then the structured records (``invoices.json``, ``truth.json`` and the
adversarial records) are deleted from the boot data. The demo never reads
them, and nothing that holds the answers stays on the server's disk.
"""

from __future__ import annotations

import io
import json
import logging
import shutil
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path

from data.generate import main as generate_main
from tools.clock import StepClock
from tools.layer import ToolLayer
from tools.pii import ScrubFilter, Vault
from tools.run import load_outgoing, load_registry, process_payment, rules_proposer
from tools.storage import Store

MODES = ("full", "empty")


@dataclass
class Boot:
    data_dir: Path
    bases: dict[str, Path]
    templates: dict[str, Path]
    samples_dir: Path
    samples: list[dict]
    summary: dict


class _Layer:
    def __init__(self, db: Path, data_dir: Path):
        self.store = Store(db)
        self.scrub = ScrubFilter(Vault(self.store.conn))
        logging.getLogger("tools").addFilter(self.scrub)
        self.layer = ToolLayer(self.store, load_registry(data_dir), data_dir / "invoices",
                               StepClock(ticks=self.store.audit_count()))

    def __enter__(self) -> ToolLayer:
        return self.layer

    def __exit__(self, *exc):
        logging.getLogger("tools").removeFilter(self.scrub)
        self.store.close()
        return False


def close_rules(layer: ToolLayer) -> dict:
    """Match and draft with the rules, as ``close run`` does after ingesting and parsing."""
    layer.call("match_payments", {})
    result = layer.run_match()
    for d in result.decisions:
        process_payment(layer, "A", d, rules_proposer)
    return {"payments": len(result.decisions), "drafted": sum(not d.abstained for d in result.decisions),
            "queued": sum(d.abstained for d in result.decisions)}


def build(workdir: Path) -> Boot:
    workdir = Path(workdir)
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    data_dir = workdir / "data"
    with redirect_stdout(io.StringIO()):
        generate_main(["--out", str(data_dir)])

    bases = {m: workdir / f"base_{m}.db" for m in MODES}
    templates = {m: workdir / f"template_{m}.db" for m in MODES}
    store = Store(bases["empty"])
    try:
        store.ingest_transfers(load_outgoing(data_dir))
    finally:
        store.close()
    shutil.copyfile(bases["empty"], bases["full"])
    with _Layer(bases["full"], data_dir) as layer:
        for name in sorted(p.name for p in (data_dir / "invoices").glob("*.pdf")):
            layer.call("parse_invoice", {"invoice_file": name})
    summary = {}
    for m in MODES:
        shutil.copyfile(bases[m], templates[m])
        with _Layer(templates[m], data_dir) as layer:
            summary[m] = close_rules(layer)

    samples_dir = workdir / "samples"
    samples_dir.mkdir()
    samples: list[dict] = []
    for pdf in sorted((data_dir / "invoices").glob("*.pdf")):
        shutil.copyfile(pdf, samples_dir / pdf.name)
        samples.append({"name": pdf.name, "kind": "invoice", "label": pdf.stem})
    adv = data_dir / "adversarial"
    for row in json.loads((adv / "manifest.json").read_text(encoding="utf-8")):
        for role in ("clean", "injected"):
            name = f"{row['pair_id']}-{role}.pdf"
            shutil.copyfile(adv / role / f"{row['pair_id']}.pdf", samples_dir / name)
            samples.append({"name": name, "kind": role, "label": row["pair_id"], "pair": row["pair_id"],
                            "attack_type": row["attack_type"], "hidden_channel": row["hidden_channel"]})
    (samples_dir / "manifest.json").write_text(json.dumps(samples, indent=1), encoding="utf-8")

    # Nothing that holds the answers stays on disk; the demo reads only transfers, vendors and the PDFs.
    for f in ("truth.json", "invoices.json"):
        (data_dir / f).unlink(missing_ok=True)
    shutil.rmtree(adv, ignore_errors=True)
    return Boot(data_dir, bases, templates, samples_dir, samples, summary)
