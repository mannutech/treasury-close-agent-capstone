"""The hosted demo: a private sandbox of the month-end close per visitor, with the live agent.

Outside the capstone's scope (PROBLEM_STATEMENT s10 says "no web UI"). It
changes nothing in agent/, backbone/, tools/ or eval/. Plan:
production/DEMO_PLAN.md, Phase 2.

    python -m demo.app                    # http://localhost:8000
    PORT=10000 python -m demo.app         # hosts set PORT

At boot it generates the synthetic data from the fixed seed and runs approach A
once into a template database. A visitor who clicks "Open my sandbox" gets a
private copy (a random id in an HttpOnly cookie). In it they can approve or
reject drafts, and run approach B live on any of the rules' abstentions through
the LLM gateway (``GATEWAY_URL``, ``GATEWAY_TOKEN``), the only holder of the
model key. Without those settings, or while the gateway is switched off, the
agent is shown as unavailable and nothing is spent.

Stdlib only (http.server). Every value shown is HTML-escaped; there is no
JavaScript (the CSP forbids scripts), and the agent trace page refreshes itself
with a meta refresh. Every POST must come from this site (Origin check). One
lock serialises the web process's own database work; agent runs happen in a
separate process.
"""

from __future__ import annotations

import html
import io
import os
import re
import shutil
import threading
import time
from contextlib import redirect_stdout
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from backbone.journal import format_usdc
from data.generate import main as generate_main
from demo import ops, views
from demo.jobs import AgentRunner, abstentions, read_events
from demo.sandbox import Limits, Sandbox, SandboxRefused, Sandboxes
from gateway.otel import Exporter, LangfuseConfig
from tools.clock import StepClock
from tools.layer import ToolLayer
from tools.pii import ScrubFilter, Vault
from tools.run import close_run, load_registry
from tools.storage import Store

ROOT = Path(__file__).resolve().parent.parent
FINAL_REPORT = ROOT / "runs" / "final" / "final_report.md"
COOKIE = "sbx"
MAX_NAME = views.MAX_NAME


def build_template(workdir: Path) -> tuple[Path, Path, dict]:
    """Generate the seeded data and run approach A once. Returns (data_dir, template_db, summary)."""
    workdir = Path(workdir)
    if workdir.exists():
        shutil.rmtree(workdir)
    workdir.mkdir(parents=True)
    data_dir, db = workdir / "data", workdir / "template.db"
    with redirect_stdout(io.StringIO()):
        generate_main(["--out", str(data_dir)])
    store = Store(db)
    scrub = ScrubFilter(Vault(store.conn))
    import logging
    logging.getLogger("tools").addFilter(scrub)
    try:
        layer = ToolLayer(store, load_registry(data_dir), data_dir / "invoices", StepClock(ticks=store.audit_count()))
        s = close_run(layer, data_dir, run_id="A")
        return data_dir, db, {"payments": s.payments, "drafted": s.drafted, "queued": s.queued}
    finally:
        logging.getLogger("tools").removeFilter(scrub)
        store.close()


class Site:
    """Everything one demo process owns."""

    def __init__(self, workdir: Path, *, gateway_url: str = "", gateway_token: str = "",
                 origins: tuple[str, ...] = (), secure_cookie: bool = False, limits: Limits | None = None,
                 runner_kw: dict | None = None, telemetry: Exporter | None = None):
        self.started = time.time()
        self.workdir = Path(workdir)
        self.gateway_url, self._gateway_token = gateway_url, gateway_token
        self.telemetry = telemetry if telemetry is not None else Exporter(LangfuseConfig(), "treasury-close-demo")
        self.data_dir, self.template_db, self.boot = build_template(self.workdir / "base")
        self.sandboxes = Sandboxes(self.workdir / "sandboxes", self.template_db, limits)
        self.runner = AgentRunner(self.sandboxes, self.data_dir, gateway_url, gateway_token,
                                  **{"telemetry": self.telemetry, **(runner_kw or {})})
        self.origins = set(origins)
        self.secure_cookie = secure_cookie
        self.lock = threading.Lock()


# ---------------------------------------------------------------------- HTML

e = html.escape

CSS = """
body{font:15px/1.5 system-ui,sans-serif;max-width:1100px;margin:0 auto;padding:16px;color:#1d1d1f}
nav a{margin-right:16px} h1{font-size:22px} h2{font-size:18px;margin-top:28px}
table{border-collapse:collapse;width:100%;margin:8px 0;font-size:13px}
th,td{border-bottom:1px solid #ddd;padding:4px 6px;text-align:left;vertical-align:top}
th{background:#f4f4f6} code,.mono{font-family:ui-monospace,monospace;font-size:12px}
.note{background:#f4f4f6;padding:8px 12px;border-radius:6px}
.ok{color:#0a7d32} .bad{color:#b3261e} .num{text-align:right;white-space:nowrap}
form.inline{display:inline} input[type=text]{width:140px}
.stats td{font-size:15px} pre{background:#f4f4f6;padding:10px;overflow:auto;white-space:pre-wrap}
.badge{background:#3b4cca;color:#fff;border-radius:4px;padding:0 5px;font-size:11px;margin-left:4px}
.step{border-left:3px solid #ccd;padding:2px 10px;margin:8px 0}
"""

NAV = ('<nav><a href="/">Overview</a><a href="/queue">Approval queue</a><a href="/agent">Live agent</a>'
       '<a href="/report">Close report</a><a href="/results">Evaluation results</a><a href="/ops">Ops</a></nav>')


def page(title: str, body: str, refresh: int | None = None) -> bytes:
    meta = f"<meta http-equiv=refresh content={int(refresh)}>" if refresh else ""
    return (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'>{meta}<title>{e(title)}</title>"
            f"<style>{CSS}</style></head><body>{NAV}<h1>{e(title)}</h1>{body}</body></html>").encode()


def _inline_md(s: str) -> str:
    s = e(s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    return re.sub(r"\*\*([^*]+)\*\*", r"<b>\1</b>", s)


def render_markdown(md: str) -> str:
    """Just enough Markdown for the final report: headings, tables, bullets, paragraphs."""
    out: list[str] = []
    lines = md.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.startswith("#"):
            level = min(len(line) - len(line.lstrip("#")) + 1, 4)
            out.append(f"<h{level}>{_inline_md(line.lstrip('#').strip())}</h{level}>")
        elif line.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                if not all(set(c) <= set("-: ") for c in cells):
                    rows.append(cells)
                i += 1
            head, *rest = rows or [[]]
            out.append("<table><tr>" + "".join(f"<th>{_inline_md(c)}</th>" for c in head) + "</tr>"
                       + "".join("<tr>" + "".join(f"<td>{_inline_md(c)}</td>" for c in r) + "</tr>" for r in rest)
                       + "</table>")
            continue
        elif line.startswith("- "):
            items = []
            while i < len(lines) and lines[i].startswith("- "):
                items.append(f"<li>{_inline_md(lines[i][2:])}</li>")
                i += 1
            out.append("<ul>" + "".join(items) + "</ul>")
            continue
        elif line.strip():
            out.append(f"<p>{_inline_md(line)}</p>")
        i += 1
    return "\n".join(out)




def landing_html(notice: str = "") -> str:
    return f"""{notice}
<p class=note>A month-end close for a stablecoin treasury, on <b>synthetic data</b>: 120 USDC
payments out, 120 vendor invoices as PDFs. The rules (approach A) match each payment to an
invoice, draft the journal entry, and send anything ambiguous to a person. On those
abstentions you can run the <b>AI agent (approach B) live</b>: it reads the evidence through
read-only tools and proposes an entry or escalates. <b>Nothing is posted or paid</b>: every
entry is a draft, and approval is a named human's, bound to the exact draft version.</p>
<p>You get a private sandbox: your own copy of the close, which nobody else sees. It lasts while
you use it and is deleted after two hours idle, or when the server sleeps.</p>
<form method=post action="/sandbox"><button>Open my sandbox</button></form>
<p>Or read the <a href="/results">evaluation results</a> of the rules, the agent and a single prompt.</p>"""


def overview_html(site: "Site", sb: Sandbox, s: dict, flash: str = "") -> str:
    q = s["queue"]
    rows = [("Transfers (USDC payments out)", s["transfers"]),
            ("Journal entries drafted by the rules", s["drafts"]),
            ("Journal entries drafted by the agent", s["agent_drafts"]),
            ("Drafts waiting for approval", q.get("approval_open", 0)),
            ("Approved / rejected", f"{q.get('approval_approved', 0)} / {q.get('approval_rejected', 0)}"),
            ("Exceptions for a person (the rules' abstentions)", q.get("exception_open", 0)),
            ("Audit events", s["audit"])]
    stats = "".join(f"<tr><td>{e(k)}</td><td class=num>{e(str(v))}</td></tr>" for k, v in rows)
    agent = (f"You have <b>{site.sandboxes.runs_left(sb)}</b> agent run(s) left."
             if site.runner.configured else "The live agent is not configured on this server.")
    return f"""{flash}
<p class=note>Your private sandbox (generation {sb.generation}). The rules decided most payments and
abstained on the rest; those are the exceptions. {agent} Open <a href="/agent">Live agent</a> to run
approach B on one, then see its draft in the <a href="/queue">approval queue</a>.</p>
<table class=stats>{stats}</table>
<form method=post action="/sandbox/reset"><button>Reset my sandbox</button>
<span class=mono> a fresh copy of the close; agent runs already used stay used</span></form>"""


def queue_html(items: list[dict], show_all: bool, flash: str = "") -> str:
    toggle = ('<a href="/queue">show open only</a>' if show_all else '<a href="/queue?all=1">show every item</a>')
    rows = []
    for it in items:
        name_input = (f"<input type=text name=name required maxlength={MAX_NAME} placeholder='your name'>")
        if it["kind"] == "approval" and it["status"] == "open":
            action = "".join(
                f"<form class=inline method=post action='/decide'><input type=hidden name=id value={it['id']}>"
                f"<input type=hidden name=decision value={d}>{name_input} <button>{d}</button></form><br>"
                for d in ("approve", "reject"))
        elif it["needs_review"] and it["reviewed_by"]:
            action = f"reviewed by {e(it['reviewed_by'])} <span class=mono>(demo-only, bound to this version)</span>"
        elif it["needs_review"]:
            action = (f"<span class=mono>P-7 needs no approval; the demo asks for a review</span><br>"
                      f"<form class=inline method=post action='/review'><input type=hidden name=id value={it['id']}>"
                      f"{name_input} <button>record review</button></form>")
        elif it["kind"] == "exception":
            action = "<span class=mono>needs a person, or <a href='/agent'>the agent</a></span>"
        else:
            action = e(it["decided_by"] or "")
        badge = "<span class=badge>agent:B</span>" if it["agent"] else ""
        rows.append(f"<tr><td>{it['id']}</td><td>{e(it['kind'])}{badge}</td><td>{e(it['status'])}</td>"
                    f"<td class=mono title='{e(it['payment'])}'>{e(it['payment'][:18])}…</td>"
                    f"<td class=num>{e(it['amount'])}</td><td>{e(it['detail'])}</td><td>{action}</td></tr>")
    return (f"{flash}<p>{len(items)} item(s). {toggle}. Payees are hidden as vault tokens until a person "
            f"decides; the name is shown only on the decision. Drafts marked <span class=badge>agent:B</span> "
            f"were proposed by the AI agent.</p><table><tr><th>id</th><th>kind</th>"
            f"<th>status</th><th>payment</th><th>amount</th><th>detail</th><th>decide</th></tr>"
            + "".join(rows) + "</table>")


def flash_html(res: dict) -> str:
    if res["status"] in ("approved", "rejected"):
        extra = f" Payee: {e(res.get('payee', ''))}, {e(res.get('amount', ''))}." if res.get("payee") else ""
        return f"<p class='note ok'>Queue item {res['queue_id']}: {e(res['status'])}.{extra}</p>"
    if res["status"] == "reviewed":
        return f"<p class='note ok'>Queue item {res['queue_id']}: review recorded by {e(res['by'])}.</p>"
    return f"<p class='note bad'>Refused: {e(res['reason'])}</p>"


def agent_html(site: "Site", sb: Sandbox, flash: str = "") -> str:
    items = abstentions(sb.db)
    can_run = site.runner.configured and site.sandboxes.runs_left(sb) > 0 and sb.state == "idle"
    rows = []
    for a in items:
        job_id = sb.jobs.get(a["payment_id"])
        if a["agent"] and not a["agent"].startswith("interrupted") and job_id:
            action = f"<a href='/agent/job/{job_id}'>view the run</a>"
        elif a["agent"] and not a["agent"].startswith("interrupted"):
            action = ""
        elif can_run:
            action = (f"<form class=inline method=post action='/agent/run'><input type=hidden name=payment "
                      f"value='{e(a['payment_id'])}'><button>Run agent</button></form>")
            if job_id:
                action += f" <a href='/agent/job/{job_id}'>last attempt</a>"
        else:
            action = f"<a href='/agent/job/{job_id}'>last attempt</a>" if job_id else ""
        rows.append(f"<tr><td class=mono title='{e(a['payment_id'])}'>{e(a['payment_id'][:18])}…</td>"
                    f"<td class=num>{e(format_usdc(a['amount_raw']))}</td><td>{e(a['reason'])}</td>"
                    f"<td class=mono>{e(', '.join(a['candidates']) or 'none')}</td><td>{e(a['agent'])}</td>"
                    f"<td>{action}</td></tr>")
    if not site.runner.configured:
        status = "<p class='note bad'>The live agent is not configured on this server.</p>"
    else:
        busy = " The agent is running in your sandbox now." if sb.state == "agent" else ""
        status = (f"<p class=note>Agent runs left in your sandbox: <b>{site.sandboxes.runs_left(sb)}</b> of "
                  f"{site.sandboxes.limits.runs_per_sandbox}.{busy} One run handles one payment and makes a few "
                  f"model calls through the LLM gateway. If the gateway is switched off, the run is not counted.</p>")
    return f"""{flash}{status}
<p>Approach B is a bounded agent: at most 8 model steps and 16 calls to <b>read-only</b> tools
(the payment, the payee's invoices, related payments, a deterministic comparison, the policy).
It never does arithmetic and never decides a match by itself: amounts and accounts come from the
same code as the rules, and its proposal is validated before anything is drafted. It can only
draft or escalate; a person approves. Settings as evaluated: <code>gpt-6-luna</code>,
<code>reasoning_effort="none"</code>, no temperature.</p>
<h2>The rules' abstentions ({len(items)})</h2>
<table><tr><th>payment</th><th>amount</th><th>why the rules abstained</th><th>candidates</th>
<th>agent</th><th></th></tr>{''.join(rows)}</table>"""


def _event_html(ev: dict) -> str:
    t, ms = ev.get("type"), ev.get("ms", 0)
    at = f"<span class=mono>{ms / 1000:.1f} s</span> "
    if t == "waking":
        return f"<div class=step>{at}{e(ev.get('detail', ''))}</div>"
    if t == "start":
        return f"<div class=step>{at}started: model <code>{e(str(ev.get('model')))}</code>, settings <code>{e(str(ev.get('settings')))}</code></div>"
    if t == "brief":
        return f"<div class=step>{at}<b>brief to the agent</b><pre>{e(str(ev.get('brief')))}</pre></div>"
    if t == "model_step":
        if ev.get("tool_calls"):
            calls = "".join(f"<li><code>{e(c['name'])}</code> <span class=mono>{e(c['arguments'])}</span></li>"
                            for c in ev["tool_calls"])
            return f"<div class=step>{at}<b>step {ev.get('step')}</b>: the model asks for<ul>{calls}</ul></div>"
        return f"<div class=step>{at}<b>step {ev.get('step')}</b>: the model answers<pre>{e(str(ev.get('answer')))}</pre></div>"
    if t == "tool_result":
        return f"<div class=step>{at}tool <code>{e(str(ev.get('name')))}</code> returns<pre>{e(str(ev.get('content')))}</pre></div>"
    if t == "rejected":
        return (f"<div class=step>{at}<b>proposal rejected by validation</b>, sent back to the model:"
                f"<pre>{e(str(ev.get('errors')))}</pre></div>")
    if t == "gateway_error":
        return f"<div class=step>{at}<span class=bad>gateway refused: {e(str(ev.get('status')))} {e(str(ev.get('reason')))}</span></div>"
    if t == "stopped":
        return f"<div class=step>{at}<span class=bad>stopped: {e(str(ev.get('reason')))}</span></div>"
    if t == "end":
        return _end_html(ev)
    return ""


def _end_html(ev: dict) -> str:
    st = ev.get("status")
    if st != "done":
        counted = " This run was not counted." if ev.get("calls") == 0 else ""
        return f"<p class='note bad'>Run ended: {e(str(st))}. {e(str(ev.get('reason', '')))}{counted}</p>"
    d = ev.get("draft")
    if ev.get("decision") == "escalate" or d is None:
        what = (f"<b>Escalated to a person</b> ({e(str(ev.get('escalation_reason') or 'model escalated'))}). "
                f"The payment stays in the exception queue.")
    else:
        if d["requires_approval"]:
            nxt = "It waits for a named person in the <a href='/queue'>approval queue</a>."
        else:
            nxt = ("Under P-7 a matched entry of 10,000 USDC or less needs no approval; the demo still "
                   "shows it in the <a href='/queue'>queue</a> as awaiting a person's review.")
        what = (f"<b>Drafted</b> <span class=badge>agent:B</span> {e(d['outcome'])} under "
                f"{e(str(ev.get('clause_id')))}, invoice {e(str(ev.get('invoice_id')))}: Dr {e(d['debit'])} "
                f"{e(d['amount'])}, draft {d['draft_id']} v{d['version']}. {nxt}")
    return (f"<p class='note ok'>{what}</p><p>Explanation: {e(str(ev.get('explanation', '')))}</p>"
            f"<p class=mono>{ev.get('steps')} model step(s), {ev.get('tool_calls')} tool call(s), "
            f"{ev.get('tokens')} tokens, model {e(', '.join(ev.get('models') or []))}</p>")


def job_html(job, events: list[dict]) -> str:
    done = job.ended is not None or any(ev.get("type") == "end" for ev in events)
    head = (f"<p class=note>Payment <span class=mono>{e(job.payment_id)}</span>. "
            + ("Shown again from your earlier run; nothing was spent. " if job.stored else "")
            + ("" if done else "Running; this page refreshes every 2 seconds. ")
            + "The agent sees vault tokens, never names, addresses or emails.</p>")
    return head + "".join(_event_html(ev) for ev in events) + "<p><a href='/agent'>back to the abstentions</a></p>"


def make_handler(site: Site):
    class Handler(BaseHTTPRequestHandler):
        _head_only = False

        def log_message(self, fmt, *args):  # keep request lines (and cookies) out of the logs
            pass

        def _send(self, body: bytes, status: int = 200, ctype: str = "text/html; charset=utf-8",
                  cookie: str | None = None) -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy",
                             "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; frame-ancestors 'none'")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()
            if not self._head_only:
                self.wfile.write(body)

        def _redirect(self, to: str, cookie: str | None = None) -> None:
            self.send_response(303)
            self.send_header("Location", to)
            self.send_header("Content-Length", "0")
            if cookie:
                self.send_header("Set-Cookie", cookie)
            self.end_headers()

        def _sid(self) -> str | None:
            try:
                c = SimpleCookie(self.headers.get("Cookie", ""))
            except CookieError:
                return None
            return c[COOKIE].value if COOKIE in c else None

        def _ip(self) -> str:
            # Render's proxy sets X-Forwarded-For. The left entry can be forged, so it only keys
            # soft per-IP limits; the site-wide caps are the bound that matters.
            fwd = self.headers.get("X-Forwarded-For", "")
            ip = fwd.split(",")[0].strip() if fwd else self.client_address[0]
            return re.sub(r"[^0-9A-Fa-f:.]", "", ip)[:45] or "unknown"

        def _cookie(self, sid: str) -> str:
            return (f"{COOKIE}={sid}; Path=/; HttpOnly; SameSite=Lax; Max-Age={site.sandboxes.limits.idle_ttl_s}"
                    + ("; Secure" if site.secure_cookie else ""))

        def do_GET(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            if url.path == "/healthz":
                return self._send(b"ok", ctype="text/plain")
            if url.path == "/ops":
                return self._send(page("Operations", ops.ops_html(site)))
            if url.path == "/results":
                body = (render_markdown(FINAL_REPORT.read_text()) if FINAL_REPORT.exists()
                        else "<p>runs/final/final_report.md is not in this build.</p>")
                return self._send(page("Evaluation results (recorded)", body))
            sid = self._sid()
            sb = site.sandboxes.get(sid)
            if sb is None:
                if url.path in ("/", "/queue", "/report", "/agent") or url.path.startswith("/agent/job/"):
                    notice = ("<p class='note bad'>Your earlier sandbox has expired (or the server restarted). "
                              "Open a new one.</p>" if sid else "")
                    return self._send(page("Month-end close demo", landing_html(notice)))
                return self._send(page("Not found", "<p>No such page.</p>"), 404)
            with site.lock:
                if url.path == "/":
                    flash = "<p class='note ok'>Sandbox ready.</p>" if "new" in qs else (
                        "<p class='note ok'>Sandbox reset: a fresh copy of the close.</p>" if "reset" in qs else "")
                    return self._send(page("Month-end close demo", overview_html(site, sb, views.summary(sb.db), flash)))
                if url.path == "/queue":
                    show_all = qs.get("all") == ["1"]
                    return self._send(page("Approval queue", queue_html(views.queue(sb.db, show_all, sb.reviews), show_all)))
                if url.path == "/report":
                    return self._send(page("Close report", f"<pre>{e(views.report_text(sb.db))}</pre>"))
                if url.path == "/agent":
                    return self._send(page("Live agent (approach B)", agent_html(site, sb)))
                if url.path.startswith("/agent/job/"):
                    job = site.runner.job(url.path.rsplit("/", 1)[-1])
                    if job is None or job.sandbox != sb.key:
                        return self._send(page("Not found", "<p>No such run in your sandbox.</p>"), 404)
                    events = read_events(job.events)
                    done = job.ended is not None or any(ev.get("type") == "end" for ev in events)
                    return self._send(page("Agent run", job_html(job, events), refresh=None if done else 2))
            self._send(page("Not found", "<p>No such page.</p>"), 404)

        def do_HEAD(self):
            # Uptime checkers often send HEAD; answer it like GET, headers only.
            self._head_only = True
            self.do_GET()

        def do_POST(self):
            path = urlparse(self.path).path
            if self.headers.get("Origin", "") not in site.origins:
                return self._send(page("Refused", "<p>Requests must come from this site's own pages.</p>"), 403)
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            field = lambda k: form.get(k, [""])[0]
            if path == "/ops/gateway":
                usage = (ops.fetch_usage(site.gateway_url, site._gateway_token) if site.runner.configured
                         else {"error": "the live agent is not configured on this server"})
                return self._send(page("Operations", ops.ops_html(site, usage)))
            if path == "/sandbox":
                try:
                    with site.lock:
                        sid, _ = site.sandboxes.create(self._ip())
                except SandboxRefused as r:
                    return self._send(page("Month-end close demo",
                                           landing_html(f"<p class='note bad'>{e(str(r))}</p>")), 429)
                return self._redirect("/?new=1", cookie=self._cookie(sid))
            sb = site.sandboxes.get(self._sid())
            if sb is None:
                return self._send(page("Month-end close demo", landing_html(
                    "<p class='note bad'>You have no sandbox (it may have expired). Open a new one.</p>")), 409)
            with site.lock:
                if path == "/sandbox/reset":
                    try:
                        site.sandboxes.reset(sb)
                    except SandboxRefused as r:
                        return self._send(page("Month-end close demo", overview_html(
                            site, sb, views.summary(sb.db), f"<p class='note bad'>{e(str(r))}</p>")), 409)
                    return self._redirect("/?reset=1")
                if path in ("/decide", "/review"):
                    try:
                        qid = int(field("id"))
                    except ValueError:
                        return self._send(page("Bad request", "<p>Bad queue id.</p>"), 400)
                    if sb.state != "idle":
                        res = {"status": "refused", "reason": "the agent is running in your sandbox; wait for it"}
                    elif path == "/review":
                        res = views.review(sb, qid, field("name"))
                    else:
                        decision = field("decision")
                        if decision not in ("approve", "reject"):
                            return self._send(page("Bad request", "<p>Bad decision.</p>"), 400)
                        res = views.decide(sb.db, qid, field("name"), decision)
                    # Rendered directly, not redirected: the payee name never goes into a URL.
                    return self._send(page("Approval queue", queue_html(views.queue(sb.db, False, sb.reviews), False,
                                                                       flash_html(res))))
                if path == "/agent/run":
                    try:
                        job = site.runner.start(sb, field("payment"), self._ip())
                    except SandboxRefused as r:
                        return self._send(page("Live agent (approach B)",
                                               agent_html(site, sb, f"<p class='note bad'>{e(str(r))}</p>")), 429)
                    return self._redirect(f"/agent/job/{job.id}")
            self._send(page("Not found", "<p>No such page.</p>"), 404)

    return Handler


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    workdir = Path(os.environ.get("DEMO_WORKDIR", ROOT / "runs" / "demo"))
    public = os.environ.get("PUBLIC_ORIGIN", "")
    origins = tuple(o.strip().rstrip("/") for o in public.split(",") if o.strip()) or (
        f"http://localhost:{port}", f"http://127.0.0.1:{port}")
    site = Site(workdir, gateway_url=os.environ.get("GATEWAY_URL", ""),
                gateway_token=os.environ.get("GATEWAY_TOKEN", ""), origins=origins,
                secure_cookie=all(o.startswith("https://") for o in origins),
                telemetry=Exporter(LangfuseConfig.from_env(), "treasury-close-demo"))
    print("template close:", site.boot, "| live agent:", "configured" if site.runner.configured else "off",
          "| origins:", ", ".join(origins), "| langfuse:", "on" if site.telemetry.enabled else "off", flush=True)
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(site))
    print(f"serving on http://localhost:{port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
