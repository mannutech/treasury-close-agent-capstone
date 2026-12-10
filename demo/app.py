"""A minimal hosted demo of the month-end close: approach A plus the approval queue.

Outside the capstone's scope (PROBLEM_STATEMENT s10 says "no web UI"); this is a
thin read-and-decide view over the same code the ``close`` CLI uses, added after
submission results were final. It changes nothing in backbone/, tools/ or eval/.

    python -m demo.app                    # http://localhost:8000
    PORT=10000 python -m demo.app         # hosts set PORT

On start (and on "Reset demo") it regenerates the synthetic dataset from the
fixed seed and runs approach A into a fresh SQLite store. Both take about a
second. No model is called and no API key is read: B and C appear only as the
recorded results in ``runs/final/final_report.md``.

Stdlib only (http.server). Every value shown is HTML-escaped. One lock
serialises all requests, because SQLite and ``redirect_stdout`` are not shared
safely across threads.
"""

from __future__ import annotations

import html
import io
import json
import logging
import os
import re
import shutil
import threading
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

from backbone.journal import format_usdc
from data.generate import main as generate_main
from tools.approvals import approve, reject
from tools.cli import _payee_name, _queue_rows, cmd_report
from tools.clock import StepClock
from tools.layer import ToolLayer
from tools.pii import ScrubFilter, Vault
from tools.run import close_run, load_registry
from tools.storage import Store

ROOT = Path(__file__).resolve().parent.parent
FINAL_REPORT = ROOT / "runs" / "final" / "final_report.md"
MAX_NAME = 60
NAME_RE = re.compile(r"^[A-Za-z0-9 .'_-]+$")


class Demo:
    """Owns the working directory: the generated data and the SQLite store."""

    def __init__(self, workdir: Path):
        self.workdir = Path(workdir)
        self.lock = threading.Lock()

    @property
    def data_dir(self) -> Path:
        return self.workdir / "data"

    @property
    def db(self) -> Path:
        return self.workdir / "close.db"

    def reset(self) -> dict:
        """Regenerate the seeded data and run approach A into a fresh store."""
        if self.workdir.exists():
            shutil.rmtree(self.workdir)
        self.workdir.mkdir(parents=True)
        with redirect_stdout(io.StringIO()):
            generate_main(["--out", str(self.data_dir)])
        store, clock, scrub = self._open()
        try:
            layer = ToolLayer(store, load_registry(self.data_dir), self.data_dir / "invoices", clock,
                              trace_path=self.db.with_suffix(".trace.jsonl"))
            s = close_run(layer, self.data_dir, run_id="A")
            return {"payments": s.payments, "drafted": s.drafted, "queued": s.queued}
        finally:
            self._release(store, scrub)

    def ensure(self) -> None:
        if not self.db.exists():
            self.reset()

    def _open(self) -> tuple[Store, StepClock, ScrubFilter]:
        store = Store(self.db)
        scrub = ScrubFilter(Vault(store.conn))
        logging.getLogger("tools").addFilter(scrub)
        return store, StepClock(ticks=store.audit_count()), scrub

    @staticmethod
    def _release(store: Store, scrub: ScrubFilter) -> None:
        logging.getLogger("tools").removeFilter(scrub)
        store.close()

    # ------------------------------------------------------------------ reads

    def summary(self) -> dict:
        store, _, scrub = self._open()
        try:
            c = store.conn
            one = lambda q: c.execute(q).fetchone()[0]
            queue = {f"{k}_{s}": n for k, s, n in
                     c.execute("SELECT kind, status, COUNT(*) FROM queue GROUP BY kind, status")}
            return {"transfers": one("SELECT COUNT(*) FROM transfers"),
                    "drafts": one("SELECT COUNT(*) FROM drafts WHERE active=1"),
                    "audit": store.audit_count(), "queue": queue}
        finally:
            self._release(store, scrub)

    def queue(self, show_all: bool) -> list[dict]:
        store, _, scrub = self._open()
        try:
            out = []
            for r in _queue_rows(store, show_all):
                if r["kind"] == "exception":
                    det = json.loads(r["detail_json"])
                    amount = format_usdc(det["amount_raw"])
                    detail = f"{r['reason']}; candidates {', '.join(det['candidate_invoice_ids']) or 'none'}"
                else:
                    amount = format_usdc(r["amount_raw"])
                    detail = (f"v{r['bound_version']} {r['outcome']} {r['clause_id']}: "
                              f"Dr {r['debit_account']} / Cr {r['credit_account']}")
                out.append({"id": r["queue_id"], "kind": r["kind"], "status": r["status"],
                            "payment": r["payment_id"], "amount": amount, "detail": detail,
                            "decided_by": r["decided_by"]})
            return out
        finally:
            self._release(store, scrub)

    def report_text(self) -> str:
        store, clock, scrub = self._open()
        try:
            buf = io.StringIO()
            with redirect_stdout(buf):
                cmd_report(SimpleNamespace(), store, clock)
            return buf.getvalue()
        finally:
            self._release(store, scrub)

    # ------------------------------------------------------------------ writes

    def decide(self, queue_id: int, human: str, decision: str) -> dict:
        human = (human or "").strip()
        if not human or len(human) > MAX_NAME or not NAME_RE.match(human):
            return {"status": "refused", "reason": f"enter your name (letters, digits, spaces; up to {MAX_NAME})"}
        store, clock, scrub = self._open()
        try:
            item = store.conn.execute(
                "SELECT q.draft_id, d.invoice_id, d.amount_raw FROM queue q "
                "LEFT JOIN drafts d ON d.draft_id=q.draft_id WHERE q.queue_id=?", (queue_id,)).fetchone()
            fn = approve if decision == "approve" else reject
            out = fn(store, queue_id, human, clock)
            res = {"status": out.status, "reason": out.reason, "queue_id": out.queue_id}
            if out.status in ("approved", "rejected") and item is not None and item["draft_id"] is not None:
                # As in the CLI: the payee is re-identified for the human only at decision time.
                res["payee"] = _payee_name(store, item["invoice_id"])
                res["amount"] = format_usdc(item["amount_raw"])
            return res
        finally:
            self._release(store, scrub)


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
.stats td{font-size:15px} pre{background:#f4f4f6;padding:10px;overflow:auto}
"""


def page(title: str, body: str) -> bytes:
    nav = ('<nav><a href="/">Overview</a><a href="/queue">Approval queue</a>'
           '<a href="/report">Close report</a><a href="/results">Evaluation results</a></nav>')
    return (f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport "
            f"content='width=device-width,initial-scale=1'><title>{e(title)}</title>"
            f"<style>{CSS}</style></head><body>{nav}<h1>{e(title)}</h1>{body}</body></html>").encode()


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


def overview_html(s: dict, flash: str = "") -> str:
    q = s["queue"]
    rows = [("Transfers (USDC payments out)", s["transfers"]),
            ("Journal entries drafted by the rules", s["drafts"]),
            ("Drafts waiting for approval", q.get("approval_open", 0)),
            ("Approved / rejected", f"{q.get('approval_approved', 0)} / {q.get('approval_rejected', 0)}"),
            ("Exceptions for a person to resolve", q.get("exception_open", 0)),
            ("Audit events", s["audit"])]
    stats = "".join(f"<tr><td>{e(k)}</td><td class=num>{e(str(v))}</td></tr>" for k, v in rows)
    return f"""{flash}
<p class=note>A month-end close for a stablecoin treasury, on <b>synthetic data</b>.
The rules (approach A) match each outgoing USDC payment to a vendor invoice, draft the
journal entry, and send anything ambiguous to a person. <b>Nothing is posted or paid</b>:
every draft waits for a named human in the approval queue, and an approval is bound to the
exact version of the draft it was given for.</p>
<table class=stats>{stats}</table>
<p>Try it: open the <a href="/queue">approval queue</a>, approve or reject a draft under your
name, then see it in the <a href="/report">close report</a>. The
<a href="/results">evaluation results</a> compare the rules with the AI agent (B) and a
single prompt (C); those ran offline and are shown as recorded. No AI model runs on this site.</p>
<form method=post action="/reset"><button>Reset demo</button>
<span class=mono> regenerates the seeded data and reruns the close (about a second)</span></form>"""


def queue_html(items: list[dict], show_all: bool, flash: str = "") -> str:
    toggle = ('<a href="/queue">show open only</a>' if show_all else '<a href="/queue?all=1">show every item</a>')
    rows = []
    for it in items:
        if it["kind"] == "approval" and it["status"] == "open":
            action = "".join(
                f"<form class=inline method=post action='/decide'><input type=hidden name=id value={it['id']}>"
                f"<input type=hidden name=decision value={d}><input type=text name=name required "
                f"maxlength={MAX_NAME} placeholder='your name'> <button>{d}</button></form><br>"
                for d in ("approve", "reject"))
        elif it["kind"] == "exception":
            action = "<span class=mono>needs a person to resolve it; nothing to approve</span>"
        else:
            action = e(it["decided_by"] or "")
        rows.append(f"<tr><td>{it['id']}</td><td>{e(it['kind'])}</td><td>{e(it['status'])}</td>"
                    f"<td class=mono title='{e(it['payment'])}'>{e(it['payment'][:18])}…</td>"
                    f"<td class=num>{e(it['amount'])}</td><td>{e(it['detail'])}</td><td>{action}</td></tr>")
    return (f"{flash}<p>{len(items)} item(s). {toggle}. Payees are hidden as vault tokens until a person "
            f"decides; the name is shown only on the decision.</p><table><tr><th>id</th><th>kind</th>"
            f"<th>status</th><th>payment</th><th>amount</th><th>detail</th><th>decide</th></tr>"
            + "".join(rows) + "</table>")


def flash_html(res: dict) -> str:
    if res["status"] in ("approved", "rejected"):
        extra = f" Payee: {e(res.get('payee', ''))}, {e(res.get('amount', ''))}." if res.get("payee") else ""
        return f"<p class='note ok'>Queue item {res['queue_id']}: {e(res['status'])}.{extra}</p>"
    return f"<p class='note bad'>Refused: {e(res['reason'])}</p>"


def make_handler(demo: Demo):
    class Handler(BaseHTTPRequestHandler):
        _head_only = False

        def log_message(self, fmt, *args):  # keep request lines out of stderr noise
            pass

        def _send(self, body: bytes, status: int = 200, ctype: str = "text/html; charset=utf-8") -> None:
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'")
            self.end_headers()
            if not self._head_only:
                self.wfile.write(body)

        def _redirect(self, to: str) -> None:
            self.send_response(303)
            self.send_header("Location", to)
            self.end_headers()

        def do_GET(self):
            url = urlparse(self.path)
            qs = parse_qs(url.query)
            with demo.lock:
                demo.ensure()
                if url.path == "/":
                    flash = "<p class='note ok'>Demo reset: fresh data, close rerun.</p>" if "reset" in qs else ""
                    return self._send(page("Month-end close demo", overview_html(demo.summary(), flash)))
                if url.path == "/queue":
                    show_all = qs.get("all") == ["1"]
                    return self._send(page("Approval queue", queue_html(demo.queue(show_all), show_all)))
                if url.path == "/report":
                    return self._send(page("Close report", f"<pre>{e(demo.report_text())}</pre>"))
                if url.path == "/results":
                    body = (render_markdown(FINAL_REPORT.read_text()) if FINAL_REPORT.exists()
                            else "<p>runs/final/final_report.md is not in this build.</p>")
                    return self._send(page("Evaluation results (recorded)", body))
                if url.path == "/healthz":
                    return self._send(b"ok", ctype="text/plain")
            self._send(page("Not found", "<p>No such page.</p>"), 404)

        def do_HEAD(self):
            # Uptime checkers often send HEAD; answer it like GET, headers only.
            self._head_only = True
            self.do_GET()

        def do_POST(self):
            length = min(int(self.headers.get("Content-Length") or 0), 4096)
            form = parse_qs(self.rfile.read(length).decode("utf-8", "replace"))
            path = urlparse(self.path).path
            with demo.lock:
                if path == "/reset":
                    demo.reset()
                    return self._redirect("/?reset=1")
                if path == "/decide":
                    demo.ensure()
                    try:
                        qid = int(form.get("id", [""])[0])
                    except ValueError:
                        return self._send(page("Bad request", "<p>Bad queue id.</p>"), 400)
                    decision = form.get("decision", [""])[0]
                    if decision not in ("approve", "reject"):
                        return self._send(page("Bad request", "<p>Bad decision.</p>"), 400)
                    res = demo.decide(qid, form.get("name", [""])[0], decision)
                    # Rendered directly, not redirected: the payee name never goes into a URL.
                    return self._send(page("Approval queue", queue_html(demo.queue(False), False, flash_html(res))))
            self._send(page("Not found", "<p>No such page.</p>"), 404)

    return Handler


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    workdir = Path(os.environ.get("DEMO_WORKDIR", ROOT / "runs" / "demo"))
    demo = Demo(workdir)
    with demo.lock:
        print("preparing demo data:", demo.reset())
    server = ThreadingHTTPServer(("0.0.0.0", port), make_handler(demo))
    print(f"serving on http://localhost:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
