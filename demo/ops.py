"""The /ops page: how the live system is doing, for an operator or an evaluator.

Public, read-only, and holding nothing personal or secret: counts, timings and
statuses, never sandbox ids, job ids, payees or keys. The model gateway is
asked for its ``/usage`` only when someone presses the button (a POST), so
crawlers cannot keep waking a sleeping free service.
"""

from __future__ import annotations

import html
import json
import os
import time
import urllib.error
import urllib.request

e = html.escape
CI_URL = "https://github.com/mannutech/treasury-close-agent-capstone/actions/workflows/ci.yml"


def _pct(xs: list[float], q: int) -> float | None:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, (len(xs) * q) // 100)] if xs else None


def run_stats(jobs: list, now: float) -> dict:
    fresh = [j for j in jobs if not j.stored]
    done = [j for j in fresh if j.status == "done"]
    durations = [j.ended - j.started for j in done if j.ended]
    by_status: dict[str, int] = {}
    for j in fresh:
        by_status[j.status] = by_status.get(j.status, 0) + 1
    escalated = sum(j.decision == "escalate" for j in done)
    return {
        "runs": len(fresh), "by_status": dict(sorted(by_status.items())),
        "last_hour": sum(now - j.started < 3600 and j.status != "switched_off" for j in fresh),
        "running": sum(j.ended is None for j in fresh),
        "model_calls": sum(j.calls or 0 for j in fresh), "tokens": sum(j.tokens or 0 for j in fresh),
        "p50_s": _pct(durations, 50), "p95_s": _pct(durations, 95),
        "escalation_rate": f"{escalated}/{len(done)}" if done else "-",
    }


def _dash(x) -> str:
    return "-" if x is None else str(x)


def _secs(x: float | None) -> str:
    return "-" if x is None else f"{x:.1f}"


def fetch_usage(url: str, token: str, timeout: float = 20) -> dict:
    req = urllib.request.Request(url.rstrip("/") + "/usage", headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except (urllib.error.URLError, OSError, ValueError) as exc:
        return {"error": type(exc).__name__}


def _kv(rows: list[tuple[str, object]]) -> str:
    return "<table class=stats>" + "".join(
        f"<tr><td>{e(k)}</td><td class=num>{e('-' if v is None else str(v))}</td></tr>" for k, v in rows) + "</table>"


def gateway_html(u: dict | None) -> str:
    if u is None:
        return ("<form method=post action='/ops/gateway'><button>Check the model gateway</button> "
                "<span class=mono>asks its /usage; wakes it if it is asleep (up to a minute)</span></form>")
    if "error" in u:
        return f"<p class='note bad'>The gateway did not answer ({e(u['error'])}).</p>"
    lat = u.get("latency_ms") or {}
    tel = u.get("telemetry") or {}
    yes = lambda k: "-" if u.get(k) is None else ("yes" if u.get(k) else "no")
    rows = [("switched on", yes("enabled")), ("API key configured", yes("key_configured")),
            ("model tokens today / limit", f"{_dash(u.get('tokens_used'))} / {_dash(u.get('tokens_limit'))}"),
            ("agent runs seen / sandboxes", f"{_dash(u.get('runs'))} / {_dash(u.get('sandboxes'))}"),
            ("smoke checks today", u.get("smoke_calls")), ("calls in flight", u.get("inflight")),
            ("latency of answered calls p50 / p95 (ms)", f"{_dash(lat.get('p50'))} / {_dash(lat.get('p95'))} (n={lat.get('n') or 0})"),
            ("Langfuse export (spans sent / failed / dropped)",
             f"{tel.get('spans_sent')} / {tel.get('spans_failed')} / {tel.get('spans_dropped')}" if tel.get("enabled") else "off: needs " + ", ".join(tel.get("missing") or ["LANGFUSE_* settings"]))]
    outcomes = "".join(f"<tr><td>{e(k)}</td><td class=num>{v}</td></tr>" for k, v in (u.get("outcomes") or {}).items())
    return (_kv(rows) + "<h3>Gateway outcomes since it started</h3><p class=mono>ok, or the policy that refused "
            "the call (auth, switch, shape, limits, budget, PII)</p><table class=stats>"
            + (outcomes or "<tr><td>no calls yet</td></tr>") + "</table>")


def ops_html(site, gateway_usage: dict | None = None) -> str:
    now = time.time()
    jobs = list(site.runner.jobs.values())
    st = run_stats(jobs, now)
    lim = site.sandboxes.limits
    tel = site.telemetry.status() if getattr(site, "telemetry", None) is not None else {"enabled": False}
    lf_url = os.environ.get("LANGFUSE_PROJECT_URL", "")
    links = [f"<a href='{e(CI_URL)}'>CI: tests and the mock A/B/C evaluation on every push</a>",
             "<a href='/results'>Recorded evaluation results (live model)</a>"]
    if lf_url.startswith("https://"):
        links.insert(0, f"<a href='{e(lf_url)}'>Langfuse: traces of every agent run and model call, "
                        f"and the recorded evaluation runs with their scores</a>")
    recent = sorted(jobs, key=lambda j: j.started, reverse=True)[:15]
    rows = "".join(
        f"<tr><td class=mono>{e(time.strftime('%H:%M:%S', time.gmtime(j.started)))}</td><td>{e(j.status)}"
        f"{' (shown again)' if j.stored else ''}</td><td>{e(j.decision or '')}</td>"
        f"<td class=num>{'' if not j.ended else f'{j.ended - j.started:.1f}'}</td>"
        f"<td class=num>{'' if j.calls is None else j.calls}</td><td class=num>{'' if j.tokens is None else j.tokens}</td></tr>"
        for j in recent)
    agent_rows = [
        ("server up for", f"{int((now - site.started) // 60)} min"),
        ("sandboxes open", site.sandboxes.count()),
        ("live agent", "configured" if site.runner.configured else "not configured"),
        ("agent runs since start", st["runs"]),
        ("runs by status", ", ".join(f"{k} {v}" for k, v in st["by_status"].items()) or "-"),
        ("runs in the last hour / site cap", f"{st['last_hour']} / {lim.site_runs_per_hour}"),
        ("running now (one at a time)", st["running"]),
        ("model calls answered / tokens", f"{st['model_calls']} / {st['tokens']}"),
        ("run time p50 / p95 (s, finished runs)", f"{_secs(st['p50_s'])} / {_secs(st['p95_s'])}"),
        ("escalated to a person / finished", st["escalation_rate"]),
    ]
    off = "off: needs " + ", ".join(tel["missing"]) if tel.get("missing") else "off (no LANGFUSE_* settings)"
    tel_rows = [("Langfuse export", "on" if tel.get("enabled") else off)]
    if tel.get("enabled"):
        tel_rows += [("content sent", tel.get("content")),
                     ("spans sent / failed / dropped / over the daily cap",
                      f"{tel.get('spans_sent')} / {tel.get('spans_failed')} / {tel.get('spans_dropped')} / {tel.get('spans_capped')}"),
                     ("last Langfuse response", tel.get("last_status"))]
    return f"""<p class=note>Operational view of this demo. It holds counts and timings only: no sandbox or
job ids, no payees, no keys. Traces of each run (agent, model calls, tools) go to Langfuse when it is
configured; the gateway also writes one metadata-only JSON log line per model call.</p>
<ul>{''.join(f'<li>{l}</li>' for l in links)}</ul>
<h2>Live agent on this server</h2>{_kv(agent_rows)}
<h2>Recent runs</h2><table><tr><th>started (UTC)</th><th>status</th><th>decision</th><th>seconds</th>
<th>model calls</th><th>tokens</th></tr>{rows or '<tr><td colspan=6>none yet</td></tr>'}</table>
<h2>Telemetry</h2>{_kv(tel_rows)}
<h2>Model gateway</h2>{gateway_html(gateway_usage)}"""
