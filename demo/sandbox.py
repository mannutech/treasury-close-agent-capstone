"""Per-visitor sandboxes for the hosted demo (production/DEMO_PLAN.md, Component 2).

A sandbox is a private copy of the seeded close: the month's 120 payments, all
120 invoices, approach A's drafts and queue. Phase 2 has no uploads, so every
sandbox starts as a copy of one template database built at boot, which costs a
file copy instead of a ~1 s close (about 10 s at Render's 0.1 CPU share).

- The visitor holds only a random id (``secrets.token_urlsafe(32)``) in a cookie.
  The directory name is ``sha256(id)[:32]``, so the id never appears on disk,
  in logs or in anything sent to the gateway.
- Generations: each (re)build writes ``gen-N/close.db`` and then switches the
  ``current`` pointer. A live database file is never replaced.
- One global work slot is shared by every agent job (later also by upload
  gates and rebuilds), sized for a 512 MB, 0.1 CPU instance.
- Caps: agent runs per sandbox (kept across resets, so a reset does not re-arm
  them), a site-wide runs-per-hour cap (dropping the cookie defeats a
  per-sandbox cap), sandbox creations per IP per hour, and a maximum count.
- Eviction never touches a busy sandbox, or one used in the last 10 minutes.

State lives in memory and on the local disk. A Render free instance wipes both
when it spins down, and a visitor whose sandbox is gone simply gets a new one.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import shutil
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

SID_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")  # token_urlsafe(32)


class SandboxRefused(Exception):
    """A request the sandbox limits refuse; the message is shown to the visitor."""


@dataclass
class Limits:
    max_sandboxes: int = 40
    idle_ttl_s: int = 2 * 3600
    recent_s: int = 600                 # never evict a sandbox used this recently
    creates_per_ip_per_hour: int = 5
    runs_per_sandbox: int = 5
    site_runs_per_hour: int = 30
    uploads_per_sandbox: int = 30       # attempts, accepted or not: each costs a gate (and maybe a rebuild)


@dataclass
class Review:
    """A demo-only review of an agent auto-draft (P-7 gap, decision D4), bound to the draft."""
    draft_id: int
    version: int
    fingerprint: str
    by: str


@dataclass
class Sandbox:
    key: str                            # sha256(sid)[:32]; the directory name and the gateway's X-Sandbox-Id
    root: Path
    created: float
    last_used: float
    generation: int = 0
    runs_used: int = 0
    state: str = "idle"                 # idle | agent | uploading | resetting
    mode: str = "full"                  # full: all 120 seeded invoices | empty: payments only, upload invoices
    jobs: dict[str, str] = field(default_factory=dict)       # payment_id -> job_id, current generation
    reviews: dict[int, Review] = field(default_factory=dict)  # queue_id -> review
    uploads: list[dict] = field(default_factory=list)         # every upload attempt since the last reset

    @property
    def db(self) -> Path:
        return self.root / f"gen-{self.generation}" / "close.db"

    @property
    def jobs_dir(self) -> Path:
        return self.root / "jobs"

    @property
    def uploads_dir(self) -> Path:
        return self.root / "uploads"

    def accepted_uploads(self) -> list[dict]:
        return [u for u in self.uploads if u["status"] == "accepted"]


def sandbox_key(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()[:32]


class Sandboxes:
    def __init__(self, root: Path, template_db: Path | dict[str, Path], limits: Limits | None = None,
                 clock: Callable[[], float] = time.time):
        self.root = Path(root)
        self.templates = ({k: Path(v) for k, v in template_db.items()} if isinstance(template_db, dict)
                          else {"full": Path(template_db)})
        self.limits = limits or Limits()
        self.clock = clock
        self._boxes: dict[str, Sandbox] = {}
        self._creates: dict[str, deque] = {}
        self._site_runs: deque = deque()
        self._lock = threading.Lock()
        self.work_slot = threading.Semaphore(1)
        if self.root.exists():
            shutil.rmtree(self.root)  # sandboxes never outlive the process, as on Render
        self.root.mkdir(parents=True)

    # ------------------------------------------------------------ lookup and lifecycle

    def get(self, sid: str | None) -> Sandbox | None:
        if not sid or not SID_RE.match(sid):
            return None
        with self._lock:
            sb = self._boxes.get(sandbox_key(sid))
            if sb is not None:
                sb.last_used = self.clock()
            return sb

    def create(self, ip: str, mode: str = "full") -> tuple[str, Sandbox]:
        if mode not in self.templates:
            raise SandboxRefused("unknown sandbox kind")
        now = self.clock()
        with self._lock:
            hits = self._creates.setdefault(ip, deque())
            while hits and now - hits[0] >= 3600:
                hits.popleft()
            if len(hits) >= self.limits.creates_per_ip_per_hour:
                raise SandboxRefused("too many new sandboxes from your address this hour; try again later")
            self._evict_locked(now)
            if len(self._boxes) >= self.limits.max_sandboxes:
                raise SandboxRefused("the demo is full right now; try again in a few minutes")
            sid = secrets.token_urlsafe(32)
            key = sandbox_key(sid)
            sb = Sandbox(key=key, root=self.root / key, created=now, last_used=now, mode=mode)
            hits.append(now)
            self._boxes[key] = sb
        try:
            self._new_generation(sb)
        except Exception:
            with self._lock:
                self._boxes.pop(key, None)
            shutil.rmtree(sb.root, ignore_errors=True)
            raise
        return sid, sb

    def reset(self, sb: Sandbox, mode: str | None = None) -> None:
        """A fresh copy of the seeded close, uploads gone. Runs used are kept: a reset does not re-arm them."""
        if mode is not None and mode not in self.templates:
            raise SandboxRefused("unknown sandbox kind")
        with self._lock:
            if sb.state != "idle":
                raise SandboxRefused("your sandbox is busy (an agent run or an upload); wait for it to finish")
            sb.state = "resetting"
        try:
            sb.mode = mode or sb.mode
            sb.uploads = []
            shutil.rmtree(sb.uploads_dir, ignore_errors=True)
            self._new_generation(sb)
        finally:
            with self._lock:
                sb.state = "idle"

    def _new_generation(self, sb: Sandbox) -> None:
        old = sb.generation
        gen = old + 1
        target = sb.root / f"gen-{gen}"
        target.mkdir(parents=True)
        shutil.copyfile(self.templates[sb.mode], target / "close.db")
        sb.jobs_dir.mkdir(exist_ok=True)
        sb.uploads_dir.mkdir(exist_ok=True)
        self.adopt_generation(sb, gen)

    def adopt_generation(self, sb: Sandbox, gen: int) -> None:
        """Make ``gen-<gen>`` live by switching the pointer, then drop the old one. Never replaces a live file."""
        old = sb.generation
        (sb.root / "current.tmp").write_text(str(gen))
        (sb.root / "current.tmp").replace(sb.root / "current")  # the pointer switch
        sb.generation = gen
        sb.jobs, sb.reviews = {}, {}
        if old and old != gen:
            shutil.rmtree(sb.root / f"gen-{old}", ignore_errors=True)  # only reached by the sandbox's one worker

    def evict(self) -> int:
        with self._lock:
            return self._evict_locked(self.clock())

    def _evict_locked(self, now: float) -> int:
        gone = [k for k, sb in self._boxes.items()
                if sb.state == "idle" and now - sb.last_used >= max(self.limits.idle_ttl_s, self.limits.recent_s)]
        if len(self._boxes) - len(gone) >= self.limits.max_sandboxes:
            # Full: also evict the oldest idle sandboxes not used recently.
            spare = sorted((sb.last_used, k) for k, sb in self._boxes.items()
                           if k not in gone and sb.state == "idle" and now - sb.last_used >= self.limits.recent_s)
            need = len(self._boxes) - len(gone) - self.limits.max_sandboxes + 1
            gone += [k for _, k in spare[:need]]
        for k in gone:
            sb = self._boxes.pop(k)
            shutil.rmtree(sb.root, ignore_errors=True)
        return len(gone)

    # ------------------------------------------------------------ uploads

    def begin_upload(self, sb: Sandbox) -> None:
        """Take the global work slot for one upload (gate, then rebuild)."""
        with self._lock:
            if len(sb.uploads) >= self.limits.uploads_per_sandbox:
                raise SandboxRefused(f"this sandbox has used its {self.limits.uploads_per_sandbox} uploads; "
                                     "reset it to start again")
            if sb.state != "idle":
                raise SandboxRefused("your sandbox is busy (an agent run or an upload); wait for it to finish")
            if not self.work_slot.acquire(blocking=False):
                raise SandboxRefused("the server is busy with another visitor; try again in a minute")
            sb.state = "uploading"

    def end_upload(self, sb: Sandbox) -> None:
        with self._lock:
            sb.state = "idle"
            sb.last_used = self.clock()
        self.work_slot.release()

    def runs_left(self, sb: Sandbox) -> int:
        return max(0, self.limits.runs_per_sandbox - sb.runs_used)

    def count(self) -> int:
        with self._lock:
            return len(self._boxes)

    # ------------------------------------------------------------ agent runs

    def reserve_run(self, sb: Sandbox) -> None:
        """Take one agent run from the sandbox's and the site's allowance, and the work slot."""
        now = self.clock()
        with self._lock:
            while self._site_runs and now - self._site_runs[0] >= 3600:
                self._site_runs.popleft()
            if sb.runs_used >= self.limits.runs_per_sandbox:
                raise SandboxRefused(f"this sandbox has used its {self.limits.runs_per_sandbox} agent runs")
            if len(self._site_runs) >= self.limits.site_runs_per_hour:
                raise SandboxRefused("the demo's agent runs for this hour are used up; try again later")
            if sb.state != "idle":
                raise SandboxRefused("the agent is already running in your sandbox")
            if not self.work_slot.acquire(blocking=False):
                raise SandboxRefused("the agent is busy with another visitor; try again in a minute")
            sb.runs_used += 1
            self._site_runs.append(now)
            sb.state = "agent"

    def finish_run(self, sb: Sandbox, refund: bool) -> None:
        """Release the slot. A run that made no model call is refunded."""
        with self._lock:
            if refund:
                sb.runs_used -= 1
                if self._site_runs:
                    self._site_runs.pop()
            sb.state = "idle"
            sb.last_used = self.clock()
        self.work_slot.release()
