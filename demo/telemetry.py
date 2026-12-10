"""Turn a finished live agent run into Langfuse spans (demo side).

The gateway exports one generation per model call under trace ``run:<job id>``
with parent ``run:<job id>:agent``. This module exports that parent, the agent
run itself, plus one tool span per tool call and an event for each validation
rejection, gateway refusal or stop, all from the run's event log
(``jobs/<id>.jsonl``), which the worker has already filtered for PII. So
Langfuse shows the whole run as one tree: agent, then model calls and tools.

The web process holds the Langfuse key; the agent worker never does.
"""

from __future__ import annotations

from gateway.otel import Exporter, Span, as_json, run_root_key, run_trace_key


def run_spans(exp: Exporter, job, sandbox_key: str, events: list[dict]) -> list[Span]:
    trace, root = run_trace_key(job.id), run_root_key(job.id)
    base = exp.common(session=sandbox_key, trace_name="agent run")
    start_ns = int(job.started * 1e9)
    end_ns = int((job.ended or job.started) * 1e9)
    at = lambda ev: int(ev["at"] * 1e9) if isinstance(ev.get("at"), (int, float)) else start_ns + int(ev.get("ms", 0)) * 1_000_000
    end = next((ev for ev in reversed(events) if ev.get("type") == "end"), {})
    brief = next((ev.get("brief") for ev in events if ev.get("type") == "brief"), None)
    status = end.get("status", job.status)
    root_attrs = {**base, "langfuse.observation.type": "agent",
                  "langfuse.observation.level": "DEFAULT" if status == "done" else "WARNING",
                  "langfuse.observation.status_message": status,
                  "langfuse.trace.tags": ["live", "approach-B"],
                  "langfuse.trace.metadata.payment_id": job.payment_id,
                  "langfuse.observation.metadata.status": status,
                  "langfuse.observation.metadata.decision": end.get("decision"),
                  "langfuse.observation.metadata.outcome": end.get("outcome"),
                  "langfuse.observation.metadata.escalation_reason": end.get("escalation_reason"),
                  "langfuse.observation.metadata.model_calls": end.get("calls"),
                  "langfuse.observation.metadata.steps": end.get("steps"),
                  "langfuse.observation.metadata.tool_calls": end.get("tool_calls"),
                  "langfuse.observation.metadata.tokens": end.get("tokens"),
                  "langfuse.observation.metadata.sandbox_generation": job.generation}
    if exp.content:
        root_attrs["langfuse.observation.input"] = as_json(brief) if brief is not None else None
        root_attrs["langfuse.observation.output"] = as_json(
            {k: end.get(k) for k in ("status", "decision", "outcome", "invoice_id", "clause_id", "explanation",
                                     "escalation_reason", "reason", "draft") if k in end})
    spans = [Span(trace, root, "agent run", start_ns, end_ns, root_attrs, error=status == "failed")]
    pending: list[tuple[dict, int]] = []  # tool calls asked for, waiting for their results (in order)
    for i, ev in enumerate(events):
        t = ev.get("type")
        if t == "model_step":
            pending.extend((c, at(ev)) for c in ev.get("tool_calls") or [])
        elif t == "tool_result":
            call, t0 = pending.pop(0) if pending else ({"name": ev.get("name"), "arguments": None}, at(ev))
            attrs = {**base, "langfuse.observation.type": "tool"}
            if exp.content:
                attrs["langfuse.observation.input"] = call.get("arguments")
                attrs["langfuse.observation.output"] = ev.get("content")
            spans.append(Span(trace, f"{root}:tool:{i}", str(ev.get("name") or call.get("name")), t0, at(ev), attrs,
                              parent_key=root))
        elif t in ("rejected", "gateway_error", "stopped"):
            attrs = {**base, "langfuse.observation.type": "event",
                     "langfuse.observation.level": "WARNING",
                     "langfuse.observation.status_message": str(ev.get("reason") or ev.get("status") or t)}
            if exp.content and t == "rejected":
                attrs["langfuse.observation.output"] = as_json(ev.get("errors"))
            name = {"rejected": "proposal rejected", "gateway_error": "gateway refused", "stopped": "run stopped"}[t]
            spans.append(Span(trace, f"{root}:event:{i}", name, at(ev), at(ev), attrs, parent_key=root))
    return spans


def export_run(exp: Exporter | None, job, sandbox_key: str, events: list[dict]) -> None:
    if exp is None or not exp.enabled:
        return
    try:
        exp.add(*run_spans(exp, job, sandbox_key, events))
    except Exception:
        pass  # telemetry never breaks a run
