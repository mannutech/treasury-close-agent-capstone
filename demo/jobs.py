"""Agent jobs for the hosted demo: one live approach-B run on one abstained payment.

The web process never imports ``agent/`` or ``openai`` and never holds the
gateway token in a child it does not need to. A job:

1. checks the payment is one of the rules' abstentions in the sandbox's current
   generation, and that it has no finished agent decision (a finished run is
   shown again instead of spending another);
2. takes a run from the sandbox's and the site's allowance, and the global work
   slot;
3. wakes the gateway (``/healthz``; a Render free service sleeps), which is not
   counted against the run's time; if it is switched off, the run is refunded;
4. runs ``demo/agent_worker.py`` with ``python -I`` and a minimal environment,
   with a wall timeout; the worker writes the trace to ``jobs/<id>.jsonl``;
5. refunds the run if no model call was answered, and frees the slot.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import sys
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from demo.sandbox import Sandbox, SandboxRefused, Sandboxes
from demo.telemetry import export_run
from tools.storage import Store

ROOT = Path(__file__).resolve().parent.parent
WORKER = ROOT / "demo" / "agent_worker.py"
ACTOR = "agent:B"  # agent/approach_b.py ACTOR; the web process does not import agent/
JOB_RE_CHARS = set("0123456789abcdef")


@dataclass
class Job:
    id: str
    sandbox: str
    payment_id: str
    generation: int
    events: Path
    status: str = "waking"          # waking | running | done | stopped | failed | refused | switched_off
    started: float = 0.0
    ended: float | None = None
    stored: bool = False            # shown again from an earlier run, not spent
    calls: int | None = None        # model calls answered (None: unknown)
    tokens: int | None = None
    decision: str | None = None     # resolve | escalate, when done


def fetch_health(url: str, timeout: float = 20) -> dict:
    with urllib.request.urlopen(url.rstrip("/") + "/healthz", timeout=timeout) as r:
        return json.loads(r.read())


def read_events(path: Path) -> list[dict]:
    if not path.exists():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            out.append(json.loads(line))
        except ValueError:
            continue  # a line being written
    return out


def abstentions(db: Path) -> list[dict]:
    """The rules' abstentions in this generation, with what the agent has done to each."""
    store = Store(db)
    try:
        c = store.conn
        rows = c.execute(
            "SELECT q.payment_id, q.reason, q.detail_json, q.status FROM queue q "
            "WHERE q.kind='exception' AND q.reason != 'agent_escalation' ORDER BY q.queue_id").fetchall()
        decided = {r[0] for r in c.execute(
            "SELECT payment_id FROM audit_events WHERE actor=? AND event='agent_decision'", (ACTOR,))}
        drafted = {r[0]: r[1] for r in c.execute(
            "SELECT payment_id, outcome FROM drafts WHERE active=1 AND source=?", (ACTOR,))}
        out = []
        for r in rows:
            det = json.loads(r["detail_json"])
            pid = r["payment_id"]
            agent = ("drafted " + drafted[pid] if pid in drafted and pid in decided
                     else "escalated" if pid in decided
                     else "interrupted, rerun" if pid in drafted else "")
            out.append({"payment_id": pid, "reason": r["reason"], "amount_raw": det["amount_raw"],
                        "candidates": det["candidate_invoice_ids"], "agent": agent})
        return out
    finally:
        store.close()


def has_decision(db: Path, payment_id: str) -> bool:
    store = Store(db)
    try:
        return store.conn.execute(
            "SELECT 1 FROM audit_events WHERE actor=? AND event='agent_decision' AND payment_id=?",
            (ACTOR, payment_id)).fetchone() is not None
    finally:
        store.close()


class AgentRunner:
    def __init__(self, sandboxes: Sandboxes, data_dir: Path, gateway_url: str = "", gateway_token: str = "",
                 *, wake_timeout_s: int = 90, run_timeout_s: int = 120,
                 health: Callable[[str], dict] = fetch_health, python: str = sys.executable,
                 worker: Path = WORKER, background: bool = True, telemetry=None):
        self.sandboxes = sandboxes
        self.data_dir = Path(data_dir)
        self.gateway_url = gateway_url
        self._token = gateway_token
        self.wake_timeout_s = wake_timeout_s
        self.run_timeout_s = run_timeout_s
        self.health = health
        self.python = python
        self.worker = worker
        self.background = background
        self.telemetry = telemetry
        self.jobs: dict[str, Job] = {}
        self._lock = threading.Lock()

    @property
    def configured(self) -> bool:
        return bool(self.gateway_url and self._token)

    def job(self, job_id: str) -> Job | None:
        if not job_id or len(job_id) != 16 or not set(job_id) <= JOB_RE_CHARS:
            return None
        return self.jobs.get(job_id)

    def start(self, sb: Sandbox, payment_id: str, ip: str) -> Job:
        if not self.configured:
            raise SandboxRefused("the live agent is not configured on this server")
        if payment_id not in {a["payment_id"] for a in abstentions(sb.db)}:
            raise SandboxRefused("that payment is not one of the rules' abstentions in your sandbox")
        prior = self.jobs.get(sb.jobs.get(payment_id, ""))
        if prior is not None and prior.generation == sb.generation and prior.status == "done" \
                and has_decision(sb.db, payment_id):
            prior.stored = True
            return prior  # shown again; no second spend
        if has_decision(sb.db, payment_id):
            raise SandboxRefused("the agent has already decided this payment in your sandbox")
        self.sandboxes.reserve_run(sb)
        job_id = secrets.token_hex(8)
        job = Job(id=job_id, sandbox=sb.key, payment_id=payment_id, generation=sb.generation,
                  events=sb.jobs_dir / f"{job_id}.jsonl", started=time.time())
        with self._lock:
            self.jobs[job_id] = job
            sb.jobs[payment_id] = job_id
        if self.background:
            threading.Thread(target=self._run, args=(job, sb, ip), daemon=True).start()
        else:
            self._run(job, sb, ip)
        return job

    def _note(self, job: Job, kind: str, **data) -> None:
        rec = {"type": kind, "ms": int((time.time() - job.started) * 1000), **data}
        with job.events.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")

    def _wake(self, job: Job) -> dict | None:
        self._note(job, "waking", detail="waking the model gateway (a sleeping free service takes up to a minute)")
        deadline = time.time() + self.wake_timeout_s
        while True:
            try:
                return self.health(self.gateway_url)
            except Exception:
                if time.time() >= deadline:
                    return None
                time.sleep(3)

    def _run(self, job: Job, sb: Sandbox, ip: str) -> None:
        calls = 0
        try:
            h = self._wake(job)
            if h is None:
                job.status = "failed"
                self._note(job, "end", status="failed", reason="the model gateway did not answer", calls=0)
                return
            if not h.get("enabled"):
                job.status = "switched_off"
                self._note(job, "end", status="switched_off", calls=0,
                           reason="the model gateway is switched off.")
                return
            job.status = "running"
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8",
                   "GATEWAY_URL": self.gateway_url, "GATEWAY_TOKEN": self._token, "SANDBOX_KEY": sb.key,
                   "VISITOR_IP": ip, "DEADLINE_S": str(self.run_timeout_s)}
            args = [self.python, "-I", str(self.worker), str(sb.db), str(self.data_dir), job.payment_id,
                    f"B:{job.generation}:{job.id}", str(job.events)]
            try:
                subprocess.run(args, env=env, cwd=str(sb.root), timeout=self.run_timeout_s + 15,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
            except subprocess.TimeoutExpired:
                self._note(job, "end", status="failed", reason="the run took too long and was stopped", calls=-1)
            end = next((ev for ev in reversed(read_events(job.events)) if ev.get("type") == "end"), None)
            if end is None:
                end = {"status": "failed", "reason": "the agent process ended without a result", "calls": -1}
                self._note(job, "end", **end)
            job.status = end.get("status", "failed")
            calls = end.get("calls", -1)
            job.calls = calls if isinstance(calls, int) and calls >= 0 else None
            job.tokens, job.decision = end.get("tokens"), end.get("decision")
        except Exception:
            job.status = "failed"
            calls = -1
        finally:
            job.ended = time.time()
            # Refund only a run known to have made no answered model call (-1 means unknown: no refund).
            self.sandboxes.finish_run(sb, refund=calls == 0)
            if job.status not in ("switched_off",):
                export_run(self.telemetry, job, sb.key, read_events(job.events))
