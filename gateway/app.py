"""The LLM gateway: the only process that holds the model API key.

An OpenAI-compatible pass-through (``POST /v1/chat/completions``) for exactly two
request shapes: approach B's agent loop and its two-call smoke check. Plan:
``production/DEMO_PLAN.md`` Component 1. Stdlib only, and it imports nothing
from ``agent/`` or ``tools/`` (a test enforces this), so its image holds only
this directory.

Policy order, cheapest first; a refused request never reaches the upstream and
never counts towards a limit:

1. body size (411 without a length, 413 over the cap)
2. auth: ``Authorization: Bearer`` against ``GATEWAY_TOKENS`` (comma list)
3. switch: OFF at every process start by default. Only ``POST /admin/enable``
   with ``GATEWAY_ADMIN_TOKEN`` turns it on, until the process exits, so a cold
   start cannot be used to reset the in-memory budget and keep spending.
   ``GATEWAY_START_ENABLED=1`` trades that away for availability: the gateway
   starts on whenever a key is set, so a free host waking from sleep is not
   off. The daily budget is in memory and restarts with the process, so the
   provider-side limit on the key is then the hard cap.
4. shape: the body must be one of the pinned sets (``pins.json``): B's tools,
   response format and system prompt, plus message-shape checks; or one of the
   two smoke requests, pinned exactly. ``temperature``, ``stream``, ``n`` and
   unknown keys are refused. ``max_completion_tokens`` is clamped, ``store`` is
   false.
5. identity headers (``X-Sandbox-Id``, ``X-Run-Id``, ``X-Visitor-IP``), trusted
   only after auth
6. email scan of the body (the same pattern as ``tools/pii.py``)
7. limits: per-IP rate, runs per sandbox, calls and tokens per run, tokens per
   process day (reserved before the call, trued up to ``usage`` after), and
   calls in flight
8. upstream: fixed URL, fresh headers, ``Accept-Encoding: identity``, no
   redirects, timeout. Error bodies are masked; responses are scanned for
   email addresses too.

The pins narrow what a leaked token can buy; they do not make general use
impossible (free text still fits in the brief's values and in the model's own
replies). Spend is bounded by the limits here and, for real, by a provider-side
budget on a dedicated key.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import sys
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable

from gateway.otel import Exporter, LangfuseConfig, Span, as_json, run_root_key, run_trace_key

UPSTREAM_URL = "https://api.openai.com/v1/chat/completions"
PINS_PATH = Path(__file__).with_name("pins.json")

# Same pattern as tools/pii.py _EMAIL_ANYWHERE; a test keeps them equal.
EMAIL_RE = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
SECRET_RE = re.compile(r"sk-[A-Za-z0-9_\-*]+")
BRIEF_KEYS = {"payment_id", "tx_hash", "rules_abstain_reason", "rules_candidate_invoice_ids"}
B_KEYS = {"model", "messages", "tools", "response_format", "reasoning_effort", "max_completion_tokens"}
SMOKE_KEYS = B_KEYS | {"tool_choice"}
ID_RE = re.compile(r"^[A-Za-z0-9:_.\-]{1,96}$")
MAX_MESSAGES = 160
MAX_TEXT = 8000


def canonical(obj) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def digest(obj) -> str:
    return hashlib.sha256(canonical(obj).encode("utf-8")).hexdigest()


def smoke_shape(body: dict) -> dict:
    """The part of a smoke request that is pinned exactly (everything but the model and clamps)."""
    return {k: v for k, v in body.items() if k not in ("model", "max_completion_tokens", "store")}


@dataclass
class Config:
    tokens: tuple[str, ...] = ()
    admin_token: str = ""
    api_key: str = ""
    models: tuple[str, ...] = ("gpt-6-luna",)
    reasoning_efforts: tuple[str, ...] = ("none",)
    max_completion_tokens: int = 1500
    daily_token_budget: int = 2_000_000
    runs_per_sandbox: int = 10
    run_max_calls: int = 30
    run_max_tokens: int = 80_000
    ip_calls_per_min: int = 30
    smoke_calls_per_day: int = 20
    max_body_bytes: int = 262_144
    upstream_timeout_s: int = 60
    max_inflight: int = 2
    log_salt: str = ""
    start_enabled: bool = False   # GATEWAY_START_ENABLED=1: on at start when a key is set

    @classmethod
    def from_env(cls, env: dict | None = None) -> "Config":
        e = os.environ if env is None else env
        split = lambda v: tuple(x.strip() for x in v.split(",") if x.strip())
        num = lambda k, d: int(e.get(k, d))
        return cls(
            tokens=split(e.get("GATEWAY_TOKENS", "")),
            admin_token=e.get("GATEWAY_ADMIN_TOKEN", ""),
            api_key=e.get("OPENAI_API_KEY", ""),
            models=split(e.get("MODEL_ALLOWLIST", "gpt-6-luna")),
            max_completion_tokens=num("MAX_COMPLETION_TOKENS", 1500),
            daily_token_budget=num("DAILY_TOKEN_BUDGET", 2_000_000),
            runs_per_sandbox=num("RUNS_PER_SANDBOX", 10),
            run_max_calls=num("RUN_MAX_CALLS", 30),
            run_max_tokens=num("RUN_MAX_TOKENS", 80_000),
            ip_calls_per_min=num("IP_CALLS_PER_MIN", 30),
            smoke_calls_per_day=num("SMOKE_CALLS_PER_DAY", 20),
            max_body_bytes=num("MAX_BODY_BYTES", 262_144),
            upstream_timeout_s=num("UPSTREAM_TIMEOUT_S", 60),
            max_inflight=num("MAX_INFLIGHT", 2),
            log_salt=e.get("LOG_HASH_SALT", ""),
            start_enabled=e.get("GATEWAY_START_ENABLED", "") == "1",
        )


@dataclass
class Refusal(Exception):
    status: int
    type: str
    message: str


@dataclass
class State:
    """In-memory counters. One process, one instance: they reset when it restarts."""

    enabled: bool = False
    day: str = ""
    day_tokens: int = 0
    smoke_calls: int = 0
    sandbox_runs: dict[str, set[str]] = field(default_factory=dict)
    run_calls: dict[str, int] = field(default_factory=dict)
    run_tokens: dict[str, int] = field(default_factory=dict)
    ip_hits: dict[str, deque] = field(default_factory=dict)
    inflight: int = 0
    totals: dict[str, int] = field(default_factory=dict)
    lock: threading.Lock = field(default_factory=threading.Lock)

    def roll_day(self, now: float) -> None:
        d = datetime.fromtimestamp(now, timezone.utc).strftime("%Y-%m-%d")
        if d != self.day:
            self.day, self.day_tokens, self.smoke_calls = d, 0, 0

    def count(self, outcome: str) -> None:
        self.totals[outcome] = self.totals.get(outcome, 0) + 1


def load_pins(path: Path = PINS_PATH) -> dict:
    return json.loads(path.read_text())


# ------------------------------------------------------------------ request shape

def _json_obj(text, what: str) -> dict:
    if not isinstance(text, str) or len(text) > MAX_TEXT:
        raise Refusal(400, "bad_shape", f"{what} must be a JSON string")
    try:
        obj = json.loads(text)
    except ValueError:
        raise Refusal(400, "bad_shape", f"{what} is not JSON") from None
    if not isinstance(obj, dict):
        raise Refusal(400, "bad_shape", f"{what} must be a JSON object")
    return obj


def _check_b_messages(messages: list, pins: dict, tool_names: set[str]) -> None:
    if len(messages) < 2 or len(messages) > MAX_MESSAGES:
        raise Refusal(400, "bad_shape", "unexpected message count")
    sys_msg = messages[0]
    if (not isinstance(sys_msg, dict) or set(sys_msg) != {"role", "content"} or sys_msg["role"] != "system"
            or digest(sys_msg["content"]) != pins["b"]["system"]):
        raise Refusal(400, "pin_mismatch", "system prompt is not the pinned agent prompt")
    brief_msg = messages[1]
    if not isinstance(brief_msg, dict) or brief_msg.get("role") != "user" or set(brief_msg) != {"role", "content"}:
        raise Refusal(400, "bad_shape", "second message must be the payment brief")
    brief = _json_obj(brief_msg["content"], "brief")
    if set(brief) != BRIEF_KEYS:
        raise Refusal(400, "bad_shape", "brief keys differ from the agent's brief")
    for k in ("payment_id", "tx_hash"):
        if not isinstance(brief[k], str) or len(brief[k]) > 200:
            raise Refusal(400, "bad_shape", f"brief {k} must be a short string")
    if brief["rules_abstain_reason"] is not None and (
            not isinstance(brief["rules_abstain_reason"], str) or len(brief["rules_abstain_reason"]) > 80):
        raise Refusal(400, "bad_shape", "brief rules_abstain_reason must be a short string")
    cands = brief["rules_candidate_invoice_ids"]
    if not isinstance(cands, list) or len(cands) > 50 or not all(isinstance(c, str) and len(c) <= 40 for c in cands):
        raise Refusal(400, "bad_shape", "brief candidates must be a short list of ids")
    for m in messages[2:]:
        if not isinstance(m, dict):
            raise Refusal(400, "bad_shape", "message must be an object")
        role = m.get("role")
        if role == "assistant":
            if not set(m) <= {"role", "content", "tool_calls"}:
                raise Refusal(400, "bad_shape", "unexpected assistant fields")
            content = m.get("content")
            if content is not None and (not isinstance(content, str) or len(content) > MAX_TEXT):
                raise Refusal(400, "bad_shape", "assistant content too long")
            for tc in m.get("tool_calls") or []:
                fn = tc.get("function") if isinstance(tc, dict) else None
                if (not isinstance(fn, dict) or fn.get("name") not in tool_names
                        or not isinstance(fn.get("arguments"), str) or len(fn["arguments"]) > 2000):
                    raise Refusal(400, "bad_shape", "assistant tool call is not one of the agent's tools")
        elif role == "tool":
            if set(m) != {"role", "tool_call_id", "content"} or not isinstance(m["tool_call_id"], str):
                raise Refusal(400, "bad_shape", "unexpected tool message fields")
            _json_obj(m["content"], "tool result")
        elif role == "user":
            if set(m) != {"role", "content"}:
                raise Refusal(400, "bad_shape", "unexpected user message fields")
            obj = _json_obj(m["content"], "user message")
            errs = obj.get("proposal_rejected")
            if set(obj) != {"proposal_rejected"} or not isinstance(errs, list) or not all(
                    isinstance(x, str) and len(x) <= 1000 for x in errs):
                raise Refusal(400, "bad_shape", "later user messages may only reject a proposal")
        else:
            raise Refusal(400, "bad_shape", "unexpected message role")


def classify(body: dict, cfg: Config, pins: dict) -> str:
    """Return "b" or "smoke", or raise Refusal. Also clamps the body in place."""
    if not isinstance(body, dict):
        raise Refusal(400, "bad_shape", "body must be a JSON object")
    if body.get("model") not in cfg.models:
        raise Refusal(400, "model_not_allowed", "model is not on the allowlist")
    if body.get("reasoning_effort") not in cfg.reasoning_efforts:
        raise Refusal(400, "param_not_allowed", "reasoning_effort must be pinned")
    if "max_completion_tokens" in body and not (isinstance(body["max_completion_tokens"], int)
                                                and body["max_completion_tokens"] > 0):
        raise Refusal(400, "bad_shape", "max_completion_tokens must be a positive integer")
    keys = set(body)
    if keys <= SMOKE_KEYS and digest(smoke_shape(body)) in pins["smoke"]:
        kind = "smoke"
    elif keys <= B_KEYS:
        if "tools" not in body or digest(body["tools"]) != pins["b"]["tools"]:
            raise Refusal(400, "pin_mismatch", "tools are not the agent's pinned tools")
        if "response_format" not in body or digest(body["response_format"]) != pins["b"]["response_format"]:
            raise Refusal(400, "pin_mismatch", "response_format is not the agent's pinned schema")
        messages = body.get("messages")
        if not isinstance(messages, list):
            raise Refusal(400, "bad_shape", "messages must be a list")
        _check_b_messages(messages, pins, set(pins["b"]["tool_names"]))
        kind = "b"
    else:
        extra = sorted(keys - SMOKE_KEYS)
        raise Refusal(400, "param_not_allowed", f"keys not allowed: {', '.join(extra) or 'tool_choice'}")
    body["max_completion_tokens"] = min(body.get("max_completion_tokens", cfg.max_completion_tokens),
                                        cfg.max_completion_tokens)
    body["store"] = False
    return kind


# ------------------------------------------------------------------ upstream

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def openai_upstream(api_key: str) -> Callable[[bytes, int], tuple[int, bytes]]:
    def call(body: bytes, timeout: int) -> tuple[int, bytes]:
        req = urllib.request.Request(UPSTREAM_URL, data=body, method="POST", headers={
            "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
            "Accept-Encoding": "identity"})
        try:
            with _OPENER.open(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as err:
            return err.code, err.read()
    return call


class UpstreamTimeout(Exception):
    pass


# ------------------------------------------------------------------ the gateway

class Gateway:
    def __init__(self, cfg: Config, upstream: Callable[[bytes, int], tuple[int, bytes]] | None = None,
                 pins: dict | None = None, clock: Callable[[], float] = time.time,
                 log: Callable[[str], None] | None = None, telemetry: Exporter | None = None):
        self.cfg = cfg
        self.telemetry = telemetry
        self._latencies: deque = deque(maxlen=500)
        self.pins = pins if pins is not None else load_pins()
        self.upstream = upstream if upstream is not None else (openai_upstream(cfg.api_key) if cfg.api_key else None)
        self.clock = clock
        self.state = State()
        self._log = log if log is not None else (lambda line: print(line, file=sys.stderr, flush=True))
        self._req = 0
        if cfg.start_enabled and self.upstream is not None:
            self.state.enabled = True

    # -- auth helpers
    def _bearer(self, headers) -> str:
        h = headers.get("Authorization", "")
        return h[7:].strip() if h.startswith("Bearer ") else ""

    def authed(self, headers) -> bool:
        tok = self._bearer(headers)
        return bool(tok) and any(hmac.compare_digest(tok, t) for t in self.cfg.tokens)

    def is_admin(self, headers) -> bool:
        tok = self._bearer(headers)
        return bool(self.cfg.admin_token) and bool(tok) and hmac.compare_digest(tok, self.cfg.admin_token)

    def _h(self, value: str) -> str:
        return hashlib.sha256((self.cfg.log_salt + value).encode()).hexdigest()[:12] if value else ""

    # -- admin and status
    def set_enabled(self, on: bool) -> tuple[int, dict]:
        if on and self.upstream is None:
            return 409, {"error": {"type": "no_key", "message": "no API key configured"}}
        with self.state.lock:
            self.state.enabled = on
        return 200, {"enabled": on}

    def health(self) -> dict:
        return {"ok": True, "enabled": self.state.enabled, "key_configured": self.upstream is not None}

    def usage(self) -> dict:
        s = self.state
        with s.lock:
            s.roll_day(self.clock())
            return {"enabled": s.enabled, "key_configured": self.upstream is not None,
                    "day": s.day, "tokens_used": s.day_tokens, "tokens_limit": self.cfg.daily_token_budget,
                    "smoke_calls": s.smoke_calls, "sandboxes": len(s.sandbox_runs),
                    "runs": sum(len(v) for v in s.sandbox_runs.values()), "inflight": s.inflight,
                    "outcomes": dict(sorted(s.totals.items())),
                    "latency_ms": _percentiles(sorted(self._latencies)),
                    "telemetry": self.telemetry.status() if self.telemetry is not None else {"enabled": False}}

    # -- the main call
    def handle_completion(self, raw: bytes | None, length: int | None, headers) -> tuple[int, bytes]:
        start = self.clock()
        self._req += 1
        rid = self._req
        ctx = {"sandbox": "", "run": "", "ip": "", "model": "", "returned": "", "kind": ""}
        status, outcome, usage, up_status = 500, "error", {}, None
        body, resp, authed, scanned = None, None, False, False
        try:
            if length is None:
                raise Refusal(411, "length_required", "Content-Length is required")
            if length > self.cfg.max_body_bytes:
                raise Refusal(413, "too_large", "request body too large")
            if not self.authed(headers):
                raise Refusal(401, "unauthorized", "missing or wrong gateway token")
            authed = True
            if not self.state.enabled:
                raise Refusal(503, "disabled", "the gateway is switched off")
            try:
                body = json.loads(raw or b"")
            except ValueError:
                raise Refusal(400, "bad_json", "body is not JSON") from None
            kind = classify(body, self.cfg, self.pins)
            ctx["kind"], ctx["model"] = kind, body["model"]
            sandbox = headers.get("X-Sandbox-Id", "") or ("smoke" if kind == "smoke" else "")
            run = headers.get("X-Run-Id", "") or ("smoke" if kind == "smoke" else "")
            ip = headers.get("X-Visitor-IP", "") or ("smoke" if kind == "smoke" else "")
            if not (ID_RE.match(sandbox) and ID_RE.match(run) and ID_RE.match(ip)):
                raise Refusal(400, "identity_required", "X-Sandbox-Id, X-Run-Id and X-Visitor-IP are required")
            ctx.update(sandbox=sandbox, run=run, ip=ip)
            if EMAIL_RE.search(raw.decode("utf-8", "replace")):
                raise Refusal(422, "pii_in_request", "request contains an email address")
            scanned = True
            out_body = canonical(body).encode("utf-8")
            reserve = len(out_body) // 3 + body["max_completion_tokens"]
            self._admit(kind, sandbox, run, ip, reserve)
            try:
                up_status, resp = self._call_upstream(out_body)
            except Refusal:
                self._settle(run, reserve, 0)
                raise
            except UpstreamTimeout:
                self._settle(run, reserve, reserve)  # the provider may still bill: keep the reservation
                raise Refusal(504, "upstream_timeout", "the model did not answer in time") from None
            except Exception:
                self._settle(run, reserve, reserve)
                raise Refusal(502, "upstream_unreachable", "the model service could not be reached") from None
            if up_status >= 400:
                self._settle(run, reserve, reserve if up_status >= 500 else 0)
                masked = SECRET_RE.sub("sk-***", resp.decode("utf-8", "replace"))[:2000]
                status, outcome = (up_status if up_status < 500 else 502), f"upstream_{up_status}"
                return status, json.dumps({"error": {"type": "upstream_error", "status": up_status,
                                                     "message": masked}}).encode()
            text = resp.decode("utf-8", "replace")
            try:
                parsed = json.loads(text)
                usage = parsed.get("usage") or {}
                usage = usage if isinstance(usage, dict) else {}
                ctx["returned"] = str(parsed.get("model", ""))
                actual = int(usage.get("total_tokens", reserve))
            except (ValueError, AttributeError, TypeError):
                actual = reserve
            self._settle(run, reserve, actual)
            if EMAIL_RE.search(text):
                raise Refusal(502, "pii_in_response", "the model's reply contained an email address")
            status, outcome = 200, "ok"
            return 200, resp
        except Refusal as r:
            status, outcome = r.status, r.type
            return r.status, json.dumps({"error": {"type": r.type, "message": r.message}}).encode()
        finally:
            with self.state.lock:
                self.state.count(outcome)
            usage = usage if isinstance(usage, dict) else {}
            details = usage.get("completion_tokens_details") or {}
            prompt_details = usage.get("prompt_tokens_details") or {}
            details = details if isinstance(details, dict) else {}
            prompt_details = prompt_details if isinstance(prompt_details, dict) else {}
            latency_ms = int((self.clock() - start) * 1000)
            if outcome == "ok":
                self._latencies.append(latency_ms)
            if authed and self.telemetry is not None:
                try:
                    self._export(rid, start, latency_ms, ctx, outcome, status, up_status, usage,
                                 body if scanned else None, resp if outcome == "ok" else None)
                except Exception:
                    pass  # telemetry never breaks a call
            self._log(json.dumps({
                "req": rid, "kind": ctx["kind"], "sandbox": self._h(ctx["sandbox"]), "run": self._h(ctx["run"]),
                "ip": self._h(ctx["ip"]), "model": ctx["model"], "returned": ctx["returned"], "outcome": outcome,
                "status": status, "upstream_status": up_status,
                "prompt_tokens": usage.get("prompt_tokens"), "completion_tokens": usage.get("completion_tokens"),
                "total_tokens": usage.get("total_tokens"), "cached_tokens": prompt_details.get("cached_tokens"),
                "reasoning_tokens": details.get("reasoning_tokens"),
                "latency_ms": int((self.clock() - start) * 1000)}, sort_keys=True))

    def _export(self, rid: int, start: float, latency_ms: int, ctx: dict, outcome: str, status: int,
                up_status: int | None, usage: dict, body: dict | None, resp: bytes | None) -> None:
        tel = self.telemetry
        run, kind = ctx["run"], ctx["kind"]
        live = kind == "b" and run and run != "smoke"
        trace_key = run_trace_key(run) if live else (f"smoke:{self.state.day}" if kind == "smoke" else f"gateway:{int(start)}:{rid}")
        start_ns = int(start * 1e9)
        details = usage.get("completion_tokens_details") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        attrs = {**tel.common(session=ctx["sandbox"] or None,  # the demo already sends a hash of the visitor id
                              trace_name="agent run" if live else ("smoke check" if kind == "smoke" else "gateway call")),
                 "langfuse.observation.type": "generation",
                 "langfuse.observation.model.name": ctx["returned"] or ctx["model"] or None,
                 "langfuse.user.id": self._h(ctx["ip"]) or None,
                 "langfuse.observation.level": "DEFAULT" if outcome == "ok" else ("ERROR" if status >= 500 else "WARNING"),
                 "langfuse.observation.status_message": outcome,
                 "langfuse.observation.metadata.kind": kind or None,
                 "langfuse.observation.metadata.outcome": outcome,
                 "langfuse.observation.metadata.http_status": status,
                 "langfuse.observation.metadata.upstream_status": up_status,
                 "langfuse.observation.metadata.latency_ms": latency_ms,
                 "langfuse.observation.metadata.model_requested": ctx["model"] or None}
        if usage:
            attrs["langfuse.observation.usage_details"] = as_json({
                k: v for k, v in {"input": usage.get("prompt_tokens"), "output": usage.get("completion_tokens"),
                                  "total": usage.get("total_tokens"),
                                  "input_cached_tokens": prompt_details.get("cached_tokens"),
                                  "output_reasoning_tokens": details.get("reasoning_tokens")}.items()
                if isinstance(v, int)})
        if tel.content and body is not None:
            attrs["langfuse.observation.input"] = as_json(body.get("messages"))
            attrs["langfuse.observation.model.parameters"] = as_json(
                {k: body[k] for k in ("reasoning_effort", "max_completion_tokens") if k in body})
        if tel.content and resp is not None:
            try:
                attrs["langfuse.observation.output"] = as_json((json.loads(resp).get("choices") or [{}])[0].get("message"))
            except (ValueError, AttributeError):
                pass
        tel.add(Span(trace_key=trace_key, span_key=f"gw:{trace_key}:{start_ns}:{rid}", name="chat.completions",
                     start_ns=start_ns, end_ns=start_ns + latency_ms * 1_000_000, attrs=attrs,
                     parent_key=run_root_key(run) if live else None, error=status >= 500))

    def _admit(self, kind: str, sandbox: str, run: str, ip: str, reserve: int) -> None:
        cfg, s = self.cfg, self.state
        now = self.clock()
        with s.lock:
            s.roll_day(now)
            hits = s.ip_hits.setdefault(ip, deque())
            while hits and now - hits[0] >= 60:
                hits.popleft()
            if len(hits) >= cfg.ip_calls_per_min:
                raise Refusal(429, "rate_limited", "too many calls from this visitor; wait a minute")
            if kind == "smoke":
                if s.smoke_calls >= cfg.smoke_calls_per_day:
                    raise Refusal(429, "smoke_cap", "smoke-check allowance used up")
            else:
                runs = s.sandbox_runs.setdefault(sandbox, set())
                if run not in runs and len(runs) >= cfg.runs_per_sandbox:
                    raise Refusal(429, "sandbox_run_cap", "agent runs for this sandbox used up")
                if s.run_calls.get(run, 0) >= cfg.run_max_calls:
                    raise Refusal(429, "run_call_cap", "this run made too many model calls")
                if s.run_tokens.get(run, 0) + reserve > cfg.run_max_tokens:
                    raise Refusal(429, "run_token_cap", "this run used its token allowance")
            if s.day_tokens + reserve > cfg.daily_token_budget:
                raise Refusal(429, "budget_exhausted", "the demo's model budget is used up")
            if s.inflight >= cfg.max_inflight:
                raise Refusal(429, "busy", "the model service is busy; try again shortly")
            # Admitted: only now does anything count.
            hits.append(now)
            if kind == "smoke":
                s.smoke_calls += 1
            else:
                s.sandbox_runs[sandbox].add(run)
                s.run_calls[run] = s.run_calls.get(run, 0) + 1
                s.run_tokens[run] = s.run_tokens.get(run, 0) + reserve
            s.day_tokens += reserve
            s.inflight += 1

    def _settle(self, run: str, reserve: int, actual: int) -> None:
        s = self.state
        with s.lock:
            s.inflight -= 1
            s.day_tokens += actual - reserve
            if run in s.run_tokens:
                s.run_tokens[run] += actual - reserve

    def _call_upstream(self, body: bytes) -> tuple[int, bytes]:
        if self.upstream is None:
            raise Refusal(503, "no_key", "no API key configured")
        try:
            return self.upstream(body, self.cfg.upstream_timeout_s)
        except TimeoutError:
            raise UpstreamTimeout() from None
        except urllib.error.URLError as err:
            if isinstance(err.reason, TimeoutError):
                raise UpstreamTimeout() from None
            raise


# ------------------------------------------------------------------ HTTP

def make_handler(gw: Gateway):
    class Handler(BaseHTTPRequestHandler):
        server_version = "gateway"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _send(self, status: int, payload, head_only: bool = False) -> None:
            body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _read(self) -> tuple[bytes | None, int | None]:
            raw_len = self.headers.get("Content-Length")
            if raw_len is None:
                return None, None
            try:
                n = int(raw_len)
            except ValueError:
                return None, None
            if n < 0 or n > gw.cfg.max_body_bytes:
                return None, n
            return self.rfile.read(n), n

        def do_HEAD(self):
            if self.path == "/healthz":
                return self._send(200, gw.health(), head_only=True)
            self._send(404, {"error": {"type": "not_found"}}, head_only=True)

        def do_GET(self):
            if self.path == "/healthz":
                return self._send(200, gw.health())
            if self.path == "/usage":
                if not (gw.authed(self.headers) or gw.is_admin(self.headers)):
                    return self._send(401, {"error": {"type": "unauthorized"}})
                return self._send(200, gw.usage())
            self._send(404, {"error": {"type": "not_found"}})

        def do_POST(self):
            if self.path == "/v1/chat/completions":
                raw, n = self._read()
                status, body = gw.handle_completion(raw, n, self.headers)
                if n is not None and n > gw.cfg.max_body_bytes:
                    self.close_connection = True  # the oversize body was not read
                return self._send(status, body)
            if self.path in ("/admin/enable", "/admin/disable"):
                if not gw.is_admin(self.headers):
                    return self._send(401, {"error": {"type": "unauthorized"}})
                return self._send(*gw.set_enabled(self.path == "/admin/enable"))
            self._send(404, {"error": {"type": "not_found"}})

    return Handler


def _percentiles(xs: list[int]) -> dict:
    if not xs:
        return {"n": 0, "p50": None, "p95": None}
    return {"n": len(xs), "p50": xs[(len(xs) - 1) // 2], "p95": xs[min(len(xs) - 1, (len(xs) * 95) // 100)]}


def main() -> None:
    cfg = Config.from_env()
    gw = Gateway(cfg, telemetry=Exporter(LangfuseConfig.from_env(), "treasury-close-llm-gateway"))
    port = int(os.environ.get("PORT", "8080"))
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(gw))
    print(json.dumps({"event": "start", "port": port, "enabled": gw.state.enabled,
                      "key_configured": gw.upstream is not None, "tokens": len(cfg.tokens),
                      "admin": bool(cfg.admin_token), "langfuse": gw.telemetry.enabled}), file=sys.stderr, flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
