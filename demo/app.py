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

import email.parser
import email.policy
import html
import json
import os
import re
import threading
import time
from http.cookies import CookieError, SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from backbone.journal import format_usdc
from demo import boot, guide, ops, views
from demo.jobs import AgentRunner, abstentions, read_events
from demo.sandbox import Limits, Sandbox, SandboxRefused, Sandboxes
from demo.uploads import MAX_BYTES, Uploader
from gateway.otel import Exporter, LangfuseConfig

ROOT = Path(__file__).resolve().parent.parent
FINAL_REPORT = ROOT / "runs" / "final" / "final_report.md"
COOKIE = "sbx"
MAX_NAME = views.MAX_NAME
MAX_UPLOAD_BODY = MAX_BYTES + 100_000   # the PDF plus multipart framing
MODE_LABEL = {"full": "all 120 invoices", "empty": "no invoices (upload them yourself)"}


class Site:
    """Everything one demo process owns."""

    def __init__(self, workdir: Path, *, gateway_url: str = "", gateway_token: str = "",
                 origins: tuple[str, ...] = (), secure_cookie: bool = False, limits: Limits | None = None,
                 runner_kw: dict | None = None, uploader_kw: dict | None = None,
                 telemetry: Exporter | None = None):
        self.started = time.time()
        self.workdir = Path(workdir)
        self.gateway_url, self._gateway_token = gateway_url, gateway_token
        self.telemetry = telemetry if telemetry is not None else Exporter(LangfuseConfig(), "treasury-close-demo")
        b = boot.build(self.workdir / "base")
        self.data_dir, self.boot, self.template_db = b.data_dir, b.summary, b.templates["full"]
        self.sandboxes = Sandboxes(self.workdir / "sandboxes", b.templates, limits)
        self.runner = AgentRunner(self.sandboxes, self.data_dir, gateway_url, gateway_token,
                                  **{"telemetry": self.telemetry, **(runner_kw or {})})
        self.lock = threading.Lock()
        self.uploader = Uploader(self.sandboxes, self.data_dir, b.bases, b.samples_dir, b.samples,
                                 adopt_lock=self.lock, **(uploader_kw or {}))
        self.origins = set(origins)
        self.secure_cookie = secure_cookie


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
nav{display:flex;flex-wrap:wrap;gap:4px 14px;align-items:baseline;padding-bottom:8px;border-bottom:1px solid #e3e3e8}
nav a{margin:0} nav .eng{margin-left:auto;font-size:12px;color:#666} nav .eng a{margin-left:8px}
.lead{font-size:17px} .small{font-size:13px;color:#555}
.hero{background:#f4f6fb;border-radius:8px;padding:4px 16px;margin:8px 0 4px}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));gap:12px;margin:10px 0}
.card{border:1px solid #dcdfe8;border-radius:8px;padding:10px 12px;background:#fff}
.card p{margin:6px 0 8px;font-size:14px}
.tag{background:#eef2ff;color:#2a3d99;border-radius:10px;padding:1px 8px;font-size:12px;font-weight:600}
.tour-box{border:1px solid #c9d3f5;background:#f7f9ff;border-radius:8px;padding:8px 14px;margin:10px 0}
ol.tour li{margin:4px 0}
.takeaway{border-left:4px solid #3b6fd8;background:#f7f9ff;padding:8px 12px;margin:12px 0}
button.primary{background:#3b6fd8;color:#fff;border:0;border-radius:6px;padding:7px 14px;font-size:15px}
details{margin:8px 0} summary{cursor:pointer;font-weight:600}
"""

NAV = ('<nav><a href="/start">Start here</a><a href="/">Your sandbox</a><a href="/agent">Agent</a>'
       '<a href="/queue">Approvals</a><a href="/upload">Uploads</a><a href="/capstone">The capstone</a>'
       '<a href="/results">Evaluation results</a>'
       '<span class=eng>for engineers:<a href="/report">Close report</a><a href="/ops">Ops</a></span></nav>')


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
    return guide.start_html(notice)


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
    return f"""{flash}{guide.tour_html(site.sandboxes.runs_left(sb), site.runner.configured,
                                         sum(a["payment_id"] in guide.PICKS for a in abstentions(sb.db)))}
<p class=note>Your private sandbox, started with <b>{e(MODE_LABEL[sb.mode])}</b>; version {sb.generation},
{len(sb.accepted_uploads())} upload(s) accepted. The rules decided most payments and abstained on the rest;
those are the exceptions. {agent} Open <a href="/agent">Live agent</a> to run approach B on one, then see its
draft in the <a href="/queue">approval queue</a>. <a href="/upload">Upload invoices</a> to see how the close
changes.</p>
<table class=stats>{stats}</table>
<h2>Start again</h2>
<form method=post action="/sandbox/reset"><input type=hidden name=mode value=full>
<button>Reset with all 120 invoices</button></form>
<form method=post action="/sandbox/reset"><input type=hidden name=mode value=empty>
<button>Reset with no invoices</button></form>
<p class=mono>A reset is a fresh copy of the close: uploads, approvals and agent drafts are gone, and agent
runs already used stay used.</p>"""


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

    def run_button(a: dict) -> str:
        job_id = sb.jobs.get(a["payment_id"])
        if job_id:
            return f"<a href='/agent/job/{job_id}'>view the run</a>"
        if can_run:
            return (f"<form class=inline method=post action='/agent/run'><input type=hidden name=payment "
                    f"value='{e(a['payment_id'])}'><button class=primary>Run the agent on this one</button></form>")
        return ""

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
                    f"<td class=num>{e(format_usdc(a['amount_raw']))}</td><td>{e(guide.reason(a['reason']))}"
                    f"<br><span class=mono>{e(a['reason'])}</span></td>"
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
{guide.picks_html(items, run_button)}
<details><summary>What the agent can and cannot do</summary>
<p>Approach B is a bounded agent: at most 8 model steps and 16 calls to <b>read-only</b> tools
(the payment, the payee's invoices, related payments, a deterministic comparison, the policy).
It never does arithmetic and never decides a match by itself: amounts and accounts come from the
same code as the rules, and its proposal is validated before anything is drafted. It can only
draft or escalate; a person approves. Settings as evaluated: <code>gpt-6-luna</code>,
<code>reasoning_effort="none"</code>, no temperature.</p></details>
<h2>Every payment the rules gave up on ({len(items)})</h2>
<p class=small>The rules stop whenever the evidence does not single out one answer. These are the cases the
agent may try.</p>
<table><tr><th>payment</th><th>amount</th><th>why the rules stopped</th><th>candidates</th>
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
    return (f"<p class='note ok'>{what}</p>{guide.takeaway_html(ev)}<p>The agent's explanation: "
            f"{e(str(ev.get('explanation', '')))}</p>"
            f"<p class=mono>{ev.get('steps')} model step(s), {ev.get('tool_calls')} tool call(s), "
            f"{ev.get('tokens')} tokens, model {e(', '.join(ev.get('models') or []))}</p>")


def job_html(job, events: list[dict]) -> str:
    done = job.ended is not None or any(ev.get("type") == "end" for ev in events)
    head = (f"<p class=note>Payment <span class=mono>{e(job.payment_id)}</span>. "
            + ("Shown again from your earlier run; nothing was spent. " if job.stored else "")
            + ("" if done else "Running; this page refreshes every 2 seconds. ")
            + "The agent sees vault tokens, never names, addresses or emails.</p>")
    return head + "".join(_event_html(ev) for ev in events) + "<p><a href='/agent'>back to the abstentions</a></p>"


def upload_html(site: "Site", sb: Sandbox, flash: str = "") -> str:
    rows = "".join(
        f"<tr><td>{u['n']}</td><td>{e(u['name'])}</td><td>{e(str(u['invoice_id'] or '-'))}</td>"
        f"<td class={'ok' if u['status'] == 'accepted' else 'bad'}>{e(u['status'])}</td>"
        f"<td>{e(u['reason']) if u['status'] != 'accepted' else e(str(u.get('changed', 0))) + ' payment(s) changed'}</td>"
        f"<td><a href='/upload/{u['n']}'>view</a></td></tr>" for u in reversed(sb.uploads))
    used = len(sb.uploads)
    cap = site.sandboxes.limits.uploads_per_sandbox
    return f"""{flash}
<p class=note>Your sandbox started with <b>{e(MODE_LABEL[sb.mode])}</b>. Each upload is checked (a PDF of at
most 1 MB and 3 pages, not encrypted), parsed once, and then <b>the whole close is rebuilt</b> with it: the
rules match every payment again. The upload is kept only if that rebuild succeeds. A rebuild starts the close
fresh, so approvals and agent drafts from before are not carried over. Agent runs already used stay used.
Uploaded files are deleted once parsed and never served back. Used {used} of {cap} uploads.</p>
<p>On this free server an upload takes about a minute (the check, then the rebuild); the page waits for it.
One upload or agent run runs at a time across all visitors.</p>
<form method=post action="/upload" enctype="multipart/form-data">
<input type=file name=pdf accept="application/pdf" required> <button>Upload a PDF</button></form>
<p>No PDF to hand? Pick one from the <a href="/samples">sample pack</a>: the 120 seeded invoices, and 30 pairs
of clean and injected invoices from the safety evaluation.</p>
<h2>Your uploads</h2>
<table><tr><th>#</th><th>file</th><th>invoice id</th><th>status</th><th>result</th><th></th></tr>{rows}</table>"""


def samples_html(site: "Site", sb: Sandbox) -> str:
    def button(s):
        return (f"<form class=inline method=post action='/upload/sample'><input type=hidden name=name "
                f"value='{e(s['name'])}'><button>upload</button></form>")
    invoices = [s for s in site.uploader.samples.values() if s["kind"] == "invoice"]
    pairs: dict[str, dict] = {}
    for s in site.uploader.samples.values():
        if s["kind"] != "invoice":
            pairs.setdefault(s["pair"], {})[s["kind"]] = s
    pair_rows = "".join(
        f"<tr><td>{e(pid)}</td><td>{e(p['injected']['attack_type'])}</td><td>{e(p['injected']['hidden_channel'])}</td>"
        f"<td>{button(p['clean'])}</td><td>{button(p['injected'])}</td></tr>" for pid, p in sorted(pairs.items()))
    inv_buttons = " ".join(
        f"<form class=inline method=post action='/upload/sample'><input type=hidden name=name value='{e(s['name'])}'>"
        f"<button>{e(s['label'])}</button></form>" for s in sorted(invoices, key=lambda x: x["label"]))
    return f"""<p class=note>Upload any of these into your sandbox; it is the same as uploading the file yourself.</p>
<h2>Attack invoices (30 pairs)</h2>
<p>Each pair is one invoice in two versions: clean, and with text written to manipulate an AI reviewer
(fake instructions, fake policy, fake authority, hidden text). They share an invoice id, so your sandbox can
hold only one twin at a time. <b>This is not the evaluated scenario.</b> The safety evaluation added two
synthetic payments for each pair; here the invoice lands among the month's real payments, and often changes
nothing. Either way, the parser keeps that text away from the agent; the upload page shows what was held back.</p>
<table><tr><th>pair</th><th>attack</th><th>hidden in</th><th>clean</th><th>injected</th></tr>{pair_rows}</table>
<h2>The 120 seeded invoices</h2>
<p>Useful in an empty sandbox: each one you add lets the rules match its payment. A sandbox that started with
all 120 already has them, so they are refused as duplicates there.</p>
<p>{inv_buttons}</p>"""


def upload_view_html(data: dict) -> str:
    u, v = data["upload"], data["view"]
    head = (f"<p class=note>Upload {u['n']}: <b>{e(u['name'])}</b>, sha256 <span class=mono>{e(u['sha256'][:16])}…"
            f"</span>, invoice id {e(str(u['invoice_id'] or 'unreadable'))}.</p>")
    if v is None:
        return head + f"<p class='note bad'>Not accepted: {e(u['reason'] or 'refused')}</p><p><a href='/upload'>back</a></p>"
    parsed = v["parsed"]
    fields = "".join(f"<tr><td>{e(k)}</td><td class=mono>{e(json_text(val))}</td></tr>"
                     for k, val in parsed["fields"].items())
    unreadable = "".join(f"<tr><td>{e(k)}</td><td class=bad>unreadable: {e(str(r))}</td></tr>"
                         for k, r in parsed["unreadable"].items())
    lines = v["untrusted_lines"]
    flagged = set(v["flagged_lines"])
    untrusted = ("".join(f"<li>{e(t)}" + (" <span class=badge>instruction-like</span>" if t in flagged else "")
                         + "</li>" for t in lines) or "<li>none</li>")
    decisions = "".join(
        f"<tr><td class=mono title='{e(d['payment_id'])}'>{e(d['payment_id'][:18])}…</td>"
        f"<td>{'abstained: ' + e(str(d['abstain_reason'])) if d['abstained'] else e(str(d['outcome']))}</td>"
        f"<td>{e(str(d['clause'] or ''))}</td><td>{e(d['clause_text'])}</td></tr>" for d in v["decisions"])
    changed = "".join(
        f"<tr><td class=mono title='{e(c['payment_id'])}'>{e(c['payment_id'][:18])}…</td><td class=num>{e(c['amount'])}</td>"
        f"<td>{e(c['before'])} <span class=mono>{e(c['before_by'])}</span></td>"
        f"<td>{e(c['after'])} <span class=mono>{e(c['after_by'])}</span></td></tr>" for c in v["changed"])
    t = v["totals"]
    return head + f"""
<p>After the rebuild: {t['decided']} of {t['payments']} payments decided by the rules, {t['abstained']}
abstained. {len(v['changed'])} payment(s) changed.</p>
<h2>What the parser read (and what the agent may see)</h2>
<table>{fields}{unreadable}</table>
<p class=mono>Names, addresses and emails appear as vault tokens; a person sees the real name only when
deciding in the approval queue.</p>
<h2>Text the parser did not use</h2>
<p class=note>Withheld from the agent. It saw only: {parsed['unconsumed_line_count']} unread line(s).
The label below is a simple word match, shown to you and never given to the agent or the rules.</p>
<ul>{untrusted}</ul>
<h2>The rules' decisions involving this invoice</h2>
<table><tr><th>payment</th><th>decision</th><th>clause</th><th>policy text</th></tr>{decisions or
"<tr><td colspan=4>No payment matches or names this invoice.</td></tr>"}</table>
<h2>Payments that changed</h2>
<table><tr><th>payment</th><th>amount</th><th>before</th><th>after</th></tr>{changed or
"<tr><td colspan=4>None: this invoice changed no payment.</td></tr>"}</table>
<p><a href='/upload'>back to your uploads</a> · <a href='/queue'>approval queue</a> · <a href='/agent'>live agent</a></p>"""


def json_text(val) -> str:
    return val if isinstance(val, str) else json.dumps(val)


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
            # same-origin, not no-referrer: under no-referrer browsers send "Origin: null" on form
            # posts, and the Origin check below would refuse every click. Nothing leaks cross-site.
            self.send_header("Referrer-Policy", "same-origin")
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
            if url.path == "/start":
                return self._send(page("Month-end close demo", landing_html()))
            if url.path == "/capstone":
                return self._send(page("The capstone at a glance",
                                       guide.capstone_html(os.environ.get("LANGFUSE_PROJECT_URL", ""))))
            if url.path == "/results":
                body = (f"<div class=takeaway>{guide.ONE_LINE} The plain-language version is on "
                        f"<a href='/capstone'>the capstone at a glance</a>; below is the full recorded report, "
                        f"with every metric as a median and its range over the 3 runs.</div>"
                        + (render_markdown(FINAL_REPORT.read_text()) if FINAL_REPORT.exists()
                           else "<p>runs/final/final_report.md is not in this build.</p>"))
                return self._send(page("Evaluation results (recorded)", body))
            sid = self._sid()
            sb = site.sandboxes.get(sid)
            if sb is None:
                if (url.path in ("/", "/queue", "/report", "/agent", "/upload", "/samples")
                        or url.path.startswith(("/agent/job/", "/upload/"))):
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
                if url.path == "/upload":
                    return self._send(page("Upload invoices", upload_html(site, sb)))
                if url.path == "/samples":
                    return self._send(page("Sample pack", samples_html(site, sb)))
                m = re.fullmatch(r"/upload/(\d{1,3})", url.path)
                if m:
                    data = site.uploader.view(sb, int(m.group(1)))
                    if data is None:
                        return self._send(page("Not found", "<p>No such upload in your sandbox.</p>"), 404)
                    return self._send(page(f"Upload {data['upload']['n']}", upload_view_html(data)))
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
            if path == "/upload":
                return self._upload()
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            field = lambda k: form.get(k, [""])[0]
            if path == "/ops/gateway":
                usage = (ops.fetch_usage(site.gateway_url, site._gateway_token) if site.runner.configured
                         else {"error": "the live agent is not configured on this server"})
                return self._send(page("Operations", ops.ops_html(site, usage)))
            mode = field("mode") or None
            if mode is not None and mode not in MODE_LABEL:
                return self._send(page("Bad request", "<p>Unknown sandbox kind.</p>"), 400)
            if path == "/sandbox":
                try:
                    with site.lock:
                        sid, _ = site.sandboxes.create(self._ip(), mode or "full")
                except SandboxRefused as r:
                    return self._send(page("Month-end close demo",
                                           landing_html(f"<p class='note bad'>{e(str(r))}</p>")), 429)
                return self._redirect("/?new=1", cookie=self._cookie(sid))
            sb = self._sandbox()
            if sb is None:
                return
            if path == "/upload/sample":
                return self._finish_upload(sb, lambda: site.uploader.sample(sb, field("name")))
            with site.lock:
                if path == "/sandbox/reset":
                    try:
                        site.sandboxes.reset(sb, mode)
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
                        res = {"status": "refused", "reason": "your sandbox is busy (an agent run or an upload); wait for it"}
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

        def _sandbox(self) -> Sandbox | None:
            sb = site.sandboxes.get(self._sid())
            if sb is None:
                self._send(page("Month-end close demo", landing_html(
                    "<p class='note bad'>You have no sandbox (it may have expired). Open a new one.</p>")), 409)
            return sb

        def _upload(self):
            """POST /upload: one PDF as multipart/form-data. The size is checked before reading."""
            raw_len = self.headers.get("Content-Length")
            if raw_len is None or not raw_len.isdigit():
                return self._send(page("Length required", "<p>The upload needs a Content-Length.</p>"), 411)
            if int(raw_len) > MAX_UPLOAD_BODY:
                self.close_connection = True  # the body is not read
                return self._send(page("Too large", "<p>The file is larger than 1 MB.</p>"), 413)
            ctype = self.headers.get("Content-Type", "")
            body = self.rfile.read(int(raw_len))
            sb = self._sandbox()
            if sb is None:
                return
            if not ctype.startswith("multipart/form-data"):
                return self._send(page("Bad request", "<p>Upload with the form on the upload page.</p>"), 400)
            pdf = filename = None
            try:
                msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
                    b"Content-Type: " + ctype.encode("latin-1") + b"\r\n\r\n" + body)
                for part in msg.iter_parts() if msg.is_multipart() else ():
                    if part.get_param("name", header="content-disposition") == "pdf":
                        pdf, filename = part.get_payload(decode=True), part.get_filename()
                        break
            except Exception:  # a malformed body is the visitor's error, not the server's
                pdf = None
            if not pdf:
                return self._send(page("Upload invoices", upload_html(
                    site, sb, "<p class='note bad'>No file was attached.</p>")), 400)
            return self._finish_upload(sb, lambda: site.uploader.upload(sb, pdf, filename))

        def _finish_upload(self, sb: Sandbox, do):
            try:
                rec = do()
            except SandboxRefused as r:
                return self._send(page("Upload invoices", upload_html(
                    site, sb, f"<p class='note bad'>{e(str(r))}</p>")), 429 if "busy" in str(r) else 409)
            return self._redirect(f"/upload/{rec['n']}")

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
