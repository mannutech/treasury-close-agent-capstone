"""Run approach B, unchanged, on one abstained payment of a sandbox. One process per run.

    python -I /app/demo/agent_worker.py DB DATA_DIR PAYMENT_ID RUN_ID EVENTS

Started by ``demo/jobs.py`` as a script path, because ``python -I -m demo.x``
cannot import ``demo``: ``-I`` drops the working directory and ignores
PYTHONPATH. This is the only demo process that gets the gateway token, through
its environment (``GATEWAY_URL``, ``GATEWAY_TOKEN``, ``SANDBOX_KEY``,
``VISITOR_IP``, ``DEADLINE_S``). It never sees an API key.

B is built as the evaluation ran it, with the settings spelled out rather than
the class defaults (which send ``temperature=0``): ``temperature=None,
reasoning_effort="none", max_steps=8, max_tool_calls=16``, and
``max_api_retries=0`` so a failure costs one call. ``TraceClient`` records each
step to EVENTS (JSON lines, PII-filtered) and turns a terminal gateway status
into ``GatewayStop``, a ``BaseException``, which B's ``except Exception`` retry
loop does not catch.
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
if __name__ == "__main__":
    # Never import from the script's own folder; import the project from its root.
    sys.path[:] = [p for p in sys.path if p and Path(p).resolve() != HERE]
    sys.path.insert(0, str(ROOT))

EVALUATED = {"temperature": None, "reasoning_effort": "none", "max_steps": 8, "max_tool_calls": 16,
             "max_api_retries": 0}
MODEL = "gpt-6-luna"
# Gateway refusals that will not change on a retry: auth, switch, shape, caps, budget.
TERMINAL = {400, 401, 403, 404, 409, 411, 413, 422, 429, 503}
_EMAIL = re.compile(r"[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
_INVISIBLE = re.compile("[​-‏‪-‮⁠-⁤⁦-⁩﻿]")
MAX_SHOWN = 1500


class GatewayStop(BaseException):
    """A terminal gateway refusal or the run's deadline. Not an Exception, so B does not retry it."""


def display_plaintexts(vault, extra_public: str) -> list[str]:
    """Vault values to redact from the trace, minus those that are ordinary public text.

    A vault value that also occurs in the policy or the account names (for
    example "USDC") would otherwise be redacted everywhere.
    """
    return sorted({p for p in vault.plaintexts() if p and p not in extra_public}, key=len, reverse=True)


class Redactor:
    def __init__(self, plaintexts: list[str]):
        self.plaintexts = plaintexts

    def text(self, s: str) -> tuple[str, bool]:
        hit = False
        for p in self.plaintexts:
            if p in s:
                s, hit = s.replace(p, "[redacted]"), True
        s2 = _EMAIL.sub("[redacted]", s)
        return _INVISIBLE.sub("", s2), hit or s2 != s

    def obj(self, o: Any) -> Any:
        if isinstance(o, str):
            return self.text(o)[0]
        if isinstance(o, list):
            return [self.obj(x) for x in o]
        if isinstance(o, dict):
            return {k: self.obj(v) for k, v in o.items()}
        return o


class EventLog:
    def __init__(self, path: Path, redactor: Redactor, clock: Callable[[], float] = time.monotonic):
        self.path, self.redactor, self.clock, self.t0 = Path(path), redactor, clock, clock()

    def __call__(self, kind: str, **data) -> None:
        rec = {"type": kind, "ms": int((self.clock() - self.t0) * 1000), "at": round(time.time(), 3),
               **self.redactor.obj(data)}
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, sort_keys=True) + "\n")


def _short(s: str | None) -> str:
    s = s or ""
    return s if len(s) <= MAX_SHOWN else s[:MAX_SHOWN] + f" … ({len(s) - MAX_SHOWN} more characters)"


class TraceClient:
    """Wraps the chat client: records each step, counts answered calls, stops on terminal statuses."""

    def __init__(self, inner: Any, emit: Callable[..., None], deadline: float,
                 clock: Callable[[], float] = time.monotonic):
        self.inner, self.emit, self.deadline, self.clock = inner, emit, deadline, clock
        self.chat = type("Chat", (), {})()
        self.chat.completions = self
        self.calls = 0          # answered by the model (what the provider bills)
        self.attempts = 0
        self._seen = 0
        self._names: dict[str, str] = {}

    def create(self, **kwargs):
        msgs = kwargs.get("messages", [])
        for m in msgs[self._seen:]:
            role = m.get("role")
            if role == "user" and self._seen == 0 and m is msgs[1]:
                self.emit("brief", brief=json.loads(m["content"]))
            elif role == "tool":
                self.emit("tool_result", name=self._names.get(m.get("tool_call_id"), "?"),
                          content=_short(m.get("content")))
            elif role == "user":
                body = json.loads(m["content"])
                self.emit("rejected", errors=body.get("proposal_rejected", []))
        self._seen = len(msgs)
        if self.clock() > self.deadline:
            self.emit("stopped", reason="deadline")
            raise GatewayStop("deadline")
        self.attempts += 1
        try:
            raw = self.inner.chat.completions.create(**kwargs)
        except Exception as exc:
            status = getattr(exc, "status_code", None)
            body = getattr(exc, "body", None)
            if isinstance(body, dict) and isinstance(body.get("error"), dict):
                body = body["error"]
            reason = (body.get("type") if isinstance(body, dict) else None) or type(exc).__name__
            self.emit("gateway_error", status=status, reason=str(reason))
            if status in TERMINAL:
                raise GatewayStop(str(reason)) from None
            raise
        self.calls += 1
        data = raw.model_dump() if hasattr(raw, "model_dump") else raw
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}
        calls = [{"name": tc["function"]["name"], "arguments": _short(tc["function"]["arguments"])}
                 for tc in msg.get("tool_calls") or []]
        for tc in msg.get("tool_calls") or []:
            self._names[tc["id"]] = tc["function"]["name"]
        usage = data.get("usage") or {}
        self.emit("model_step", step=self.calls, model=data.get("model"), tool_calls=calls,
                  answer=None if calls else _short(msg.get("content")),
                  tokens=usage.get("total_tokens"))
        return raw


def run_one(db: Path, data_dir: Path, payment_id: str, run_id: str, client: Any, events: Path,
            deadline_s: int = 120, model: str = MODEL) -> dict:
    """Process one abstained payment with approach B. Returns the 'end' record (also written to EVENTS)."""
    import logging

    from agent.approach_b import ACTOR, ApproachB, ModelCallFailed
    from backbone.journal import DEBIT_ACCOUNT, TREASURY_ACCOUNT, format_usdc
    from tools.clock import StepClock
    from tools.layer import ToolLayer, policy_clauses
    from tools.pii import ScrubFilter, Vault
    from tools.run import load_registry
    from tools.storage import Store

    store = Store(db)
    scrub = ScrubFilter(Vault(store.conn))
    logging.getLogger("tools").addFilter(scrub)
    tracer = None
    try:
        public = "\n".join([*policy_clauses().values(), TREASURY_ACCOUNT, *DEBIT_ACCOUNT.values(), "USDC"])
        emit = EventLog(events, Redactor(display_plaintexts(Vault(store.conn), public)))
        layer = ToolLayer(store, load_registry(data_dir), Path(data_dir) / "invoices",
                          StepClock(ticks=store.audit_count()), actor=ACTOR, model_id=model)
        tracer = TraceClient(client, emit, time.monotonic() + deadline_s)
        agent = ApproachB(layer, tracer, model, **EVALUATED)
        d = agent.decisions.get(payment_id)
        if d is None or not d.abstained:
            end = {"status": "refused", "reason": "not an abstention of the rules in this sandbox", "calls": 0}
            emit("end", **end)
            return end
        emit("start", payment_id=payment_id, model=model, settings=EVALUATED)
        try:
            res = agent.process(d, run_id)
        except GatewayStop as stop:
            end = {"status": "stopped", "reason": str(stop), "calls": tracer.calls}
            emit("end", **end)
            return end
        except ModelCallFailed as exc:
            end = {"status": "failed", "reason": str(exc), "calls": tracer.calls}
            emit("end", **end)
            return end
        except Exception as exc:  # a tool-layer or PII guard refusal: report the kind, not the text
            end = {"status": "failed", "reason": type(exc).__name__, "calls": tracer.calls}
            emit("end", **end)
            return end
        if res is None:
            end = {"status": "refused", "reason": "already processed in this run", "calls": tracer.calls}
            emit("end", **end)
            return end
        p, m = res.proposal, res.metrics
        draft = store.conn.execute(
            "SELECT d.draft_id, d.version, d.outcome, d.amount_raw, d.debit_account, d.requires_approval, "
            "q.queue_id, q.kind FROM drafts d LEFT JOIN queue q ON q.draft_id=d.draft_id "
            "WHERE d.payment_id=? AND d.active=1 AND d.source=?", (payment_id, ACTOR)).fetchone()
        explanation, hit = emit.redactor.text(p.explanation or "")
        end = {"status": "done", "calls": tracer.calls, "decision": p.decision, "outcome": p.outcome,
               "invoice_id": p.invoice_id, "clause_id": p.clause_id,
               "explanation": "[withheld: it contained a protected value]" if hit else explanation,
               "agent_status": m.status, "escalation_reason": m.escalation_reason, "steps": m.steps,
               "tool_calls": m.tool_calls, "tokens": m.total_tokens, "models": m.models_returned,
               "draft": None if draft is None else {
                   "draft_id": draft["draft_id"], "version": draft["version"], "outcome": draft["outcome"],
                   "amount": format_usdc(draft["amount_raw"]), "debit": draft["debit_account"],
                   "requires_approval": bool(draft["requires_approval"]),
                   "queue_id": draft["queue_id"], "queue_kind": draft["kind"]}}
        emit("end", **end)
        return end
    finally:
        logging.getLogger("tools").removeFilter(scrub)
        store.close()


def _limit_resources(cpu_s: int) -> None:
    try:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU, (cpu_s, cpu_s))
        if sys.platform.startswith("linux"):
            resource.setrlimit(resource.RLIMIT_AS, (1 << 30, 1 << 30))
    except (ImportError, ValueError, OSError):
        pass


def main(argv: list[str]) -> int:
    db, data_dir, payment_id, run_id, events = argv
    deadline_s = int(os.environ.get("DEADLINE_S", "120"))
    _limit_resources(deadline_s)
    from openai import OpenAI

    job_id = run_id.rsplit(":", 1)[-1]
    client = OpenAI(base_url=os.environ["GATEWAY_URL"].rstrip("/") + "/v1", api_key=os.environ["GATEWAY_TOKEN"],
                    max_retries=0, timeout=75,
                    default_headers={"X-Sandbox-Id": os.environ["SANDBOX_KEY"], "X-Run-Id": job_id,
                                     "X-Visitor-IP": os.environ.get("VISITOR_IP", "unknown")})
    end = run_one(Path(db), Path(data_dir), payment_id, run_id, client, Path(events), deadline_s)
    return 0 if end["status"] == "done" else 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
