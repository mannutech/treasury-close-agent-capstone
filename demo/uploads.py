"""Invoice uploads into a sandbox (production/DEMO_PLAN.md, Component 2, phase 3).

One upload, holding the global work slot throughout:

1. refuse a duplicate file (same sha256) before any work;
2. **gate**: ``python -I -B demo/upload_worker.py gate`` in its own process, with
   a minimal environment (never the gateway token), rlimits and a timeout. It
   checks the bytes and parses the invoice once;
3. refuse a parsed invoice id the sandbox already has. Clean and injected twins
   share an id, and both present would make the agent unable to read either;
4. **build**: the whole close is rebuilt into a new generation from the parsed
   base, with every accepted upload replayed from its cached parse;
5. accept the upload only if the build succeeded, then switch the pointer.
   Otherwise the upload is dropped with its reason, and the sandbox keeps the
   generation it had.

The uploaded PDF is deleted once parsed, and nothing uploaded is ever served
back. The cached parse stays on the server, for rebuilds only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from contextlib import nullcontext
from pathlib import Path

from demo.sandbox import Sandbox, SandboxRefused, Sandboxes
from tools.storage import Store

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "demo" / "upload_worker.py"
MAX_BYTES = 1_000_000
SAFE_NAME = re.compile(r"[^A-Za-z0-9._ -]")


def display_name(name: str | None) -> str:
    """The visitor's file name, for display only (never used as a path)."""
    base = (name or "upload.pdf").replace("\\", "/").rsplit("/", 1)[-1]
    return SAFE_NAME.sub("_", base)[:80] or "upload.pdf"


class Uploader:
    def __init__(self, sandboxes: Sandboxes, data_dir: Path, bases: dict[str, Path], samples_dir: Path,
                 samples: list[dict], *, gate_timeout_s: int = 60, build_timeout_s: int = 120,
                 python: str = sys.executable, worker: Path = WORKER, adopt_lock: threading.Lock | None = None):
        self.sandboxes = sandboxes
        self.data_dir = Path(data_dir)
        self.bases = bases
        self.samples_dir = Path(samples_dir)
        self.samples = {s["name"]: s for s in samples}
        # Measured at 0.1 CPU (docker --cpus 0.1, as on Render's free plan): the gate takes ~23 s and the
        # rebuild ~50 s, nearly all of it Python imports. The timeouts are ~2.5x that.
        self.gate_timeout_s = gate_timeout_s
        self.build_timeout_s = build_timeout_s
        self.python = python
        self.worker = worker
        self.adopt_lock = adopt_lock  # the site lock: pages never read a generation while it is switched

    def _worker(self, args: list[str], timeout: int) -> dict:
        env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8"}  # never the gateway token
        try:
            out = subprocess.run([self.python, "-I", "-B", str(self.worker), *args], env=env, timeout=timeout,
                                 capture_output=True, check=False)
        except subprocess.TimeoutExpired:
            return {"ok": False, "reason": "the check took too long and was stopped"}
        try:
            res = json.loads(out.stdout.decode("utf-8") or "{}")
        except ValueError:
            res = {}
        if not isinstance(res, dict) or "ok" not in res:
            return {"ok": False, "reason": "the file could not be checked"}
        return res

    def sample(self, sb: Sandbox, name: str) -> dict:
        s = self.samples.get(name)
        if s is None:
            raise SandboxRefused("no such sample")
        return self.upload(sb, (self.samples_dir / s["name"]).read_bytes(), s["name"])

    def upload(self, sb: Sandbox, data: bytes, filename: str | None) -> dict:
        """Gate, rebuild, accept or drop. Returns the upload record (also kept on the sandbox)."""
        if len(data) > MAX_BYTES:
            raise SandboxRefused("the file is larger than 1 MB")
        sha = hashlib.sha256(data).hexdigest()
        if any(u["sha256"] == sha for u in sb.uploads):
            raise SandboxRefused("you already uploaded this exact file")
        self.sandboxes.begin_upload(sb)
        try:
            n = len(sb.uploads) + 1
            rec = {"n": n, "name": display_name(filename), "sha256": sha, "status": "refused", "reason": "",
                   "invoice_id": None, "generation": None}
            sb.uploads.append(rec)
            return self._process(sb, rec, data)
        finally:
            self.sandboxes.end_upload(sb)

    def _process(self, sb: Sandbox, rec: dict, data: bytes) -> dict:
        n, sha = rec["n"], rec["sha256"]
        sb.uploads_dir.mkdir(exist_ok=True)
        pdf = sb.uploads_dir / f"upload-{n:02d}-{sha[:8]}.pdf"
        pdf.write_bytes(data)
        try:
            gate = self._worker(["gate", str(pdf), str(self.data_dir)], self.gate_timeout_s)
        finally:
            pdf.unlink(missing_ok=True)  # parsed once; never kept, never served
        if not gate.get("ok"):
            rec["reason"] = gate.get("reason") or "refused"
            return rec
        rec["invoice_id"] = gate.get("invoice_id")
        if rec["invoice_id"] and rec["invoice_id"] in self._invoice_ids(sb.db):
            rec["reason"] = (f"your sandbox already has invoice {rec['invoice_id']} (twins share an id: "
                             "reset or use the other sandbox kind to try the other twin)")
            return rec
        cached = sb.uploads_dir / f"{n:02d}.rec.json"
        cached.write_text(json.dumps(gate["record"]), encoding="utf-8")
        gen = sb.generation + 1
        out_db = sb.root / f"gen-{gen}" / "close.db"
        view = sb.uploads_dir / f"{n:02d}.view.json"
        recs = [str(sb.uploads_dir / f"{u['n']:02d}.rec.json") for u in sb.accepted_uploads()] + [str(cached)]
        built = self._worker(["build", str(self.bases[sb.mode]), str(out_db), str(sb.db), str(self.data_dir),
                              str(view), *recs], self.build_timeout_s)
        if not built.get("ok") or not out_db.exists():
            shutil.rmtree(out_db.parent, ignore_errors=True)
            cached.unlink(missing_ok=True)
            view.unlink(missing_ok=True)
            rec["reason"] = built.get("reason") or "the close could not be rebuilt with this invoice"
            return rec
        with self.adopt_lock or nullcontext():
            self.sandboxes.adopt_generation(sb, gen)
        rec.update(status="accepted", generation=gen, changed=built.get("changed", 0))
        return rec

    @staticmethod
    def _invoice_ids(db: Path) -> set[str]:
        store = Store(db)
        try:
            return {r[0] for r in store.conn.execute("SELECT invoice_id FROM invoices WHERE invoice_id IS NOT NULL")}
        finally:
            store.close()

    @staticmethod
    def view(sb: Sandbox, n: int) -> dict | None:
        rec = next((u for u in sb.uploads if u["n"] == n), None)
        if rec is None:
            return None
        path = sb.uploads_dir / f"{n:02d}.view.json"
        view = json.loads(path.read_text(encoding="utf-8")) if rec["status"] == "accepted" and path.exists() else None
        return {"upload": rec, "view": view}
