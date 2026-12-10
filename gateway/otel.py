"""Send traces to Langfuse over OTLP/HTTP JSON, and scores over its REST API. Stdlib only.

Langfuse retired its batch ingestion endpoint on Cloud on 2026-11-16; traces
now go to ``POST {host}/api/public/otel/v1/traces`` (OTLP over HTTP, JSON
accepted), authenticated with the project's secret key as a Bearer token and
the project id in ``langfuse-project-id``. Scores go to ``POST
{host}/api/public/scores``. Span attributes use Langfuse's mapped names
(``langfuse.observation.type``, ``.input``, ``.output``, ``.usage_details``,
``.metadata.<key>``, ``langfuse.trace.name``, ``langfuse.session.id`` ...).

Used by the gateway (one generation per model call), the demo (one agent span
per run, with a tool span per tool call) and the offline backfill of the
recorded evaluation runs. Ids are derived from stable keys (sha256), so the
gateway's generations and the demo's agent span land in the same trace, and a
re-sent backfill updates rather than duplicates.

Export never blocks or fails the caller: spans go into a bounded queue that a
background thread flushes; a full queue drops the oldest span and counts it.
A daily span cap protects the free plan's monthly allowance. Nothing here
reads or logs the secret beyond putting it in the Authorization header.

Configuration (environment): ``LANGFUSE_HOST`` (e.g. https://cloud.langfuse.com),
``LANGFUSE_SECRET_KEY``, and ``LANGFUSE_PROJECT_ID`` (Bearer auth) or
``LANGFUSE_PUBLIC_KEY`` (Basic auth with public:secret; ``LANGFUSE_BASE_URL`` is
accepted for the host, and a host without a scheme gets https://); optional ``LANGFUSE_CONTENT``
(``full``, the default, or ``metadata``), ``LANGFUSE_ENVIRONMENT`` (default
``demo``), ``LANGFUSE_DAILY_SPAN_CAP`` (default 5000), and
``LANGFUSE_PUBLIC_TRACES`` (``1`` marks traces shareable by URL; off by default).
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

OTLP_PATH = "/api/public/otel/v1/traces"
SCORES_PATH = "/api/public/scores"


def trace_id(key: str) -> str:
    return hashlib.sha256(("trace:" + key).encode()).hexdigest()[:32]


def span_id(key: str) -> str:
    return hashlib.sha256(("span:" + key).encode()).hexdigest()[:16]


def run_trace_key(run_id: str) -> str:
    """The trace of one live agent run: the gateway's X-Run-Id and the demo's job id."""
    return "run:" + run_id


def run_root_key(run_id: str) -> str:
    return "run:" + run_id + ":agent"


def _value(v: Any) -> dict:
    if isinstance(v, bool):
        return {"boolValue": v}
    if isinstance(v, int):
        return {"intValue": str(v)}
    if isinstance(v, float):
        return {"doubleValue": v}
    if isinstance(v, (list, tuple)):
        return {"arrayValue": {"values": [_value(x) for x in v]}}
    if isinstance(v, str):
        return {"stringValue": v}
    return {"stringValue": json.dumps(v, sort_keys=True, default=str)}


def attributes(attrs: dict) -> list[dict]:
    return [{"key": k, "value": _value(v)} for k, v in sorted(attrs.items()) if v is not None]


@dataclass
class Span:
    trace_key: str
    span_key: str
    name: str
    start_ns: int
    end_ns: int
    attrs: dict = field(default_factory=dict)
    parent_key: str | None = None
    error: bool = False

    def otlp(self) -> dict:
        out = {"traceId": trace_id(self.trace_key), "spanId": span_id(self.span_key), "name": self.name,
               "kind": 1, "startTimeUnixNano": str(int(self.start_ns)),
               "endTimeUnixNano": str(int(max(self.end_ns, self.start_ns))),
               "attributes": attributes(self.attrs),
               "status": {"code": 2 if self.error else 1}}
        if self.parent_key:
            out["parentSpanId"] = span_id(self.parent_key)
        return out


def otlp_body(spans: list[Span], service: str) -> dict:
    return {"resourceSpans": [{
        "resource": {"attributes": attributes({"service.name": service})},
        "scopeSpans": [{"scope": {"name": "treasury-close-agent"}, "spans": [s.otlp() for s in spans]}]}]}


def as_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, default=str)


@dataclass
class LangfuseConfig:
    host: str = ""
    project_id: str = ""
    secret_key: str = ""
    public_key: str = ""           # Langfuse's usual pair: Basic auth public:secret when no project id is set
    content: str = "full"          # full | metadata
    environment: str = "demo"
    daily_span_cap: int = 5000
    public_traces: bool = False

    @classmethod
    def from_env(cls, env: dict | None = None) -> "LangfuseConfig":
        e = os.environ if env is None else env
        host = (e.get("LANGFUSE_HOST") or e.get("LANGFUSE_BASE_URL") or "").strip().rstrip("/")
        if host and "://" not in host:
            host = "https://" + host
        return cls(host=host, project_id=e.get("LANGFUSE_PROJECT_ID", "").strip(),
                   secret_key=e.get("LANGFUSE_SECRET_KEY", "").strip(),
                   public_key=e.get("LANGFUSE_PUBLIC_KEY", "").strip(),
                   content="metadata" if e.get("LANGFUSE_CONTENT", "full") == "metadata" else "full",
                   environment=e.get("LANGFUSE_ENVIRONMENT", "demo") or "demo",
                   daily_span_cap=int(e.get("LANGFUSE_DAILY_SPAN_CAP", "5000")),
                   public_traces=e.get("LANGFUSE_PUBLIC_TRACES", "") == "1")

    def missing(self) -> list[str]:
        """Names of the settings still needed (never their values)."""
        out = []
        if not self.host.startswith("https://"):
            out.append("LANGFUSE_HOST (an https URL)")
        if not self.secret_key:
            out.append("LANGFUSE_SECRET_KEY")
        if not (self.project_id or self.public_key):
            out.append("LANGFUSE_PUBLIC_KEY or LANGFUSE_PROJECT_ID")
        return out

    @property
    def enabled(self) -> bool:
        return not self.missing()


def http_post(url: str, body: bytes, headers: dict, timeout: float) -> int:
    req = urllib.request.Request(url, data=body, method="POST", headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            r.read()
            return r.status
    except urllib.error.HTTPError as err:
        return err.code


class Exporter:
    """Queues spans and scores; a daemon thread sends them. Counters feed /usage and /ops."""

    def __init__(self, cfg: LangfuseConfig, service: str, *, post: Callable[[str, bytes, dict, float], int] = http_post,
                 clock: Callable[[], float] = time.time, background: bool = True, max_queue: int = 2000,
                 batch: int = 50, interval_s: float = 2.0):
        self.cfg, self.service, self.post, self.clock = cfg, service, post, clock
        self.batch, self.interval_s = batch, interval_s
        self.spans: deque[Span] = deque(maxlen=max_queue)
        self.scores: deque[dict] = deque(maxlen=max_queue)
        self.counts = {"spans_sent": 0, "spans_failed": 0, "spans_dropped": 0, "spans_capped": 0,
                       "scores_sent": 0, "scores_failed": 0, "last_status": None}
        self._day, self._day_spans = "", 0
        self._lock = threading.Lock()
        self._wake = threading.Event()
        if cfg.enabled and background:
            threading.Thread(target=self._loop, daemon=True, name="langfuse-export").start()

    @property
    def enabled(self) -> bool:
        return self.cfg.enabled

    @property
    def content(self) -> bool:
        return self.cfg.content == "full"

    def common(self, *, session: str | None = None, trace_name: str | None = None) -> dict:
        """Attributes Langfuse needs on every span (queries run on observations)."""
        return {"langfuse.environment": self.cfg.environment, "langfuse.session.id": session or None,
                "langfuse.trace.name": trace_name, "langfuse.trace.public": True if self.cfg.public_traces else None}

    def add(self, *spans: Span) -> None:
        if not self.enabled:
            return
        with self._lock:
            day = time.strftime("%Y-%m-%d", time.gmtime(self.clock()))
            if day != self._day:
                self._day, self._day_spans = day, 0
            for s in spans:
                if self._day_spans >= self.cfg.daily_span_cap:
                    self.counts["spans_capped"] += 1
                    continue
                if len(self.spans) == self.spans.maxlen:
                    self.counts["spans_dropped"] += 1
                self.spans.append(s)
                self._day_spans += 1
        self._wake.set()

    def score(self, **score) -> None:
        if self.enabled:
            with self._lock:
                self.scores.append(score)
            self._wake.set()

    def _headers(self) -> dict:
        h = {"x-langfuse-ingestion-version": "4", "Content-Type": "application/json"}
        if self.cfg.project_id:
            h.update({"Authorization": f"Bearer {self.cfg.secret_key}", "langfuse-project-id": self.cfg.project_id})
        else:
            pair = base64.b64encode(f"{self.cfg.public_key}:{self.cfg.secret_key}".encode()).decode()
            h["Authorization"] = f"Basic {pair}"
        return h

    def flush(self) -> None:
        """Send everything queued now. Errors are counted, never raised."""
        while True:
            with self._lock:
                spans = [self.spans.popleft() for _ in range(min(self.batch, len(self.spans)))]
                scores = [self.scores.popleft() for _ in range(min(self.batch, len(self.scores)))]
            if not spans and not scores:
                return
            if spans:
                body = json.dumps(otlp_body(spans, self.service)).encode()
                status = self._send(self.cfg.host + OTLP_PATH, body)
                ok = status is not None and 200 <= status < 300
                self.counts["spans_sent" if ok else "spans_failed"] += len(spans)
            if scores:
                status = self._send(self.cfg.host + SCORES_PATH, json.dumps(scores).encode())
                ok = status is not None and 200 <= status < 300  # 207 = partly accepted: counted as sent
                self.counts["scores_sent" if ok else "scores_failed"] += len(scores)

    def _send(self, url: str, body: bytes) -> int | None:
        try:
            status = self.post(url, body, self._headers(), 10.0)
        except Exception:
            status = None
        self.counts["last_status"] = status
        return status

    def _loop(self) -> None:
        while True:
            self._wake.wait(self.interval_s)
            self._wake.clear()
            self.flush()

    def status(self) -> dict:
        return {"enabled": self.enabled, "content": self.cfg.content if self.enabled else None,
                "missing": self.cfg.missing(),
                "queued": len(self.spans) + len(self.scores), **self.counts}
