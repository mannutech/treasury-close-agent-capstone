"""The hosted demo (demo/): per-visitor sandboxes and the live agent. Offline.

A real demo server and a real gateway run on localhost. The gateway's upstream
is B's ``OfflineMockClient``, so a "live" run here is the real worker process
(``python -I demo/agent_worker.py``), the real ``openai`` client and the real
gateway policy, with a deterministic stand-in for the model.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import ThreadingHTTPServer
from pathlib import Path

from agent.approach_b import ACTOR, ApproachB, OfflineMockClient, PaymentScope
from backbone.journal import AUTO_DRAFT_LIMIT_RAW
from demo import views
from demo.agent_worker import EVALUATED, GatewayStop, Redactor, TraceClient, display_plaintexts
from demo.app import Site, make_handler, render_markdown
from demo.jobs import AgentRunner, abstentions, read_events
from demo.sandbox import Limits, SandboxRefused, Sandboxes, sandbox_key
from gateway.app import Config, Gateway
from gateway.app import make_handler as gateway_handler
from tools.clock import StepClock
from tools.layer import ToolLayer
from tools.pii import Vault
from tools.run import load_registry
from tools.storage import Store

ROOT = Path(__file__).resolve().parent.parent
ORIGIN = "http://demo.test"
TOKEN = "tok-test-1"
SITE: Site | None = None
TMP = None


def setUpModule():
    global SITE, TMP
    TMP = tempfile.TemporaryDirectory()
    # Every test client is 127.0.0.1, so the per-IP creation limit is lifted here (tested in SandboxLimitTests).
    SITE = Site(Path(TMP.name) / "work", origins=(ORIGIN,), limits=Limits(creates_per_ip_per_hour=10_000, max_sandboxes=10_000))


def tearDownModule():
    TMP.cleanup()


def fresh_sandboxes(name: str, **lim) -> Sandboxes:
    return Sandboxes(Path(TMP.name) / f"{name}-{time.monotonic_ns()}", SITE.template_db, Limits(**lim))


def agent_layer(store: Store) -> ToolLayer:
    return ToolLayer(store, load_registry(SITE.data_dir), SITE.data_dir / "invoices",
                     StepClock(ticks=store.audit_count()), actor=ACTOR, model_id="test")


class FakeGateway:
    """The real gateway on localhost, with B's offline mock as the upstream model."""

    def __init__(self, **cfg):
        self.mock = OfflineMockClient()
        self.bodies: list[dict] = []

        def upstream(body: bytes, timeout: int):
            req = json.loads(body)
            self.bodies.append(req)
            return 200, json.dumps(self.mock.create(**req)).encode()

        base = dict(tokens=(TOKEN,), admin_token="adm", api_key="sk-test", run_max_calls=10_000,
                    run_max_tokens=10**9, ip_calls_per_min=10_000, daily_token_budget=10**9)
        base.update(cfg)
        self.gw = Gateway(Config(**base), upstream=upstream, log=lambda _: None)
        self.gw.set_enabled(True)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), gateway_handler(self.gw))
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Client:
    """A browser stand-in: keeps the cookie, sends the Origin header, does not follow redirects."""

    def __init__(self, port: int, origin: str = ORIGIN):
        self.port, self.origin, self.cookie = port, origin, None

    def req(self, method: str, path: str, form: dict | None = None, origin: str | None = None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        headers = {}
        if self.cookie:
            headers["Cookie"] = self.cookie
        body = None
        if method == "POST":
            body = urllib.parse.urlencode(form or {})
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Origin"] = origin or self.origin
        conn.request(method, path, body=body, headers=headers)
        r = conn.getresponse()
        text = r.read().decode()
        set_cookie = r.getheader("Set-Cookie")
        if set_cookie:
            self.cookie = set_cookie.split(";", 1)[0]
        out = (r.status, text, dict(r.getheaders()))
        conn.close()
        return out

    def get(self, path):
        return self.req("GET", path)

    def post(self, path, origin=None, **form):
        return self.req("POST", path, form, origin)

    def open_sandbox(self) -> dict:
        status, _, headers = self.post("/sandbox")
        assert status == 303, status
        return headers

    @property
    def sid(self) -> str:
        return self.cookie.split("=", 1)[1]


def wait_job(site: Site, job_id: str, timeout: float = 60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        job = site.runner.jobs[job_id]
        if job.ended is not None:
            return job
        time.sleep(0.1)
    raise AssertionError("job did not finish")


def resolvable(db: Path) -> str:
    """An abstention the offline mock resolves: payee not in the registry, and no invoice for it."""
    store = Store(db)
    try:
        agent = ApproachB(agent_layer(store), OfflineMockClient(), **EVALUATED)
        for d in agent.decisions.values():
            if d.abstained and d.abstain_reason == "payee_not_in_registry":
                got = agent.run_tool("list_payee_invoices", {"payment_id": d.payment_id},
                                     PaymentScope.for_decision(d))
                if got.get("invoices") == []:
                    return d.payment_id
    finally:
        store.close()
    raise AssertionError("no payment the mock resolves")


class ServerMixin:
    @classmethod
    def start_server(cls, site: Site):
        cls.site = site
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(site))
        cls.port = cls.server.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def stop_server(cls):
        cls.server.shutdown()
        cls.server.server_close()


# ---------------------------------------------------------------------- pages, sandboxes, approvals

class SandboxPageTests(ServerMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start_server(SITE)

    @classmethod
    def tearDownClass(cls):
        cls.stop_server()

    def setUp(self):
        self.c = Client(self.port)
        self.c.open_sandbox()

    def open_approval_id(self, c=None) -> int:
        _, body, _ = (c or self.c).get("/queue")
        ids = re.findall(r"action='/decide'><input type=hidden name=id value=(\d+)>", body)
        self.assertTrue(ids, "no open approval items")
        return int(ids[0])

    def test_landing_without_a_sandbox_and_no_sandbox_on_get(self):
        before = SITE.sandboxes.count()
        status, body, headers = Client(self.port).get("/")
        self.assertEqual(status, 200)
        self.assertIn("Open my sandbox", body)
        self.assertNotIn("Set-Cookie", headers)
        self.assertEqual(SITE.sandboxes.count(), before, "a GET must never create a sandbox")

    def test_cookie_flags_and_the_id_is_not_on_disk(self):
        c = Client(self.port)
        cookie = c.open_sandbox()["Set-Cookie"]
        self.assertIn("HttpOnly", cookie)
        self.assertIn("SameSite=Lax", cookie)
        self.assertNotIn("Secure", cookie)  # an http origin here; https origins get Secure
        self.assertTrue((SITE.sandboxes.root / sandbox_key(c.sid)).is_dir())
        self.assertFalse((SITE.sandboxes.root / c.sid).exists())

    def test_pages_render(self):
        for path in ("/", "/queue", "/queue?all=1", "/report", "/agent", "/results", "/healthz"):
            self.assertEqual(self.c.get(path)[0], 200, path)

    def test_overview_counts_match_the_close(self):
        _, body, _ = self.c.get("/")
        self.assertIn("<td class=num>120</td>", body)  # transfers
        self.assertIn("<td class=num>57</td>", body)   # drafted by the rules
        self.assertIn("<td class=num>63</td>", body)   # the rules' abstentions

    def test_post_needs_this_sites_origin(self):
        for bad in ("http://evil.test", "null"):
            self.assertEqual(self.c.post("/sandbox/reset", origin=bad)[0], 403, bad)
        conn = http.client.HTTPConnection("127.0.0.1", self.port)
        conn.request("POST", "/sandbox", body="", headers={"Content-Length": "0"})
        self.assertEqual(conn.getresponse().status, 403, "no Origin header at all")
        conn.close()

    def test_sandboxes_are_private(self):
        other = Client(self.port)
        other.open_sandbox()
        qid = self.open_approval_id()
        _, body, _ = self.c.post("/decide", id=qid, decision="approve", name="Asha Rao")
        self.assertIn(f"Queue item {qid}: approved", body)
        _, theirs, _ = other.get("/queue")
        self.assertIn(f"name=id value={qid}>", theirs, "the item is still open in another visitor's sandbox")

    def test_approve_binds_named_human_and_shows_payee_only_then(self):
        qid = self.open_approval_id()
        status, body, headers = self.c.post("/decide", id=qid, decision="approve", name="Asha Rao")
        self.assertEqual(status, 200)
        self.assertIn("Payee:", body)
        self.assertNotIn("Location", headers)  # rendered, not redirected: nothing personal in a URL
        _, report, _ = self.c.get("/report")
        self.assertRegex(report, r"with a valid bound approval: [1-9]")
        _, body, _ = self.c.post("/decide", id=qid, decision="reject", name="Asha Rao")
        self.assertIn("Refused", body)

    def test_name_is_required_and_validated(self):
        qid = self.open_approval_id()
        for bad in ("", "   ", "<script>", "x" * 61):
            _, body, _ = self.c.post("/decide", id=qid, decision="approve", name=bad)
            self.assertIn("Refused", body, bad)
            self.assertNotIn("<script>", body.split("</nav>", 1)[1].replace("&lt;script&gt;", ""))

    def test_exception_cannot_be_approved(self):
        _, body, _ = self.c.get("/queue")
        exc = re.search(r"<tr><td>(\d+)</td><td>exception</td>", body)
        _, body, _ = self.c.post("/decide", id=exc.group(1), decision="approve", name="Ben")
        self.assertIn("no draft to approve", body)

    def test_bad_input_is_400_and_no_route_posts_or_pays(self):
        self.assertEqual(self.c.post("/decide", id="x", decision="approve", name="Ben")[0], 400)
        self.assertEqual(self.c.post("/decide", id=1, decision="post", name="Ben")[0], 400)
        for path in ("/post", "/pay", "/approve_all"):
            self.assertEqual(self.c.post(path, id=1)[0], 404, path)

    def test_reset_gives_a_fresh_generation_and_keeps_runs_used(self):
        sb = SITE.sandboxes.get(self.c.sid)
        qid = self.open_approval_id()
        self.c.post("/decide", id=qid, decision="approve", name="Ben")
        sb.runs_used = 2
        old_db = sb.db
        self.assertEqual(self.c.post("/sandbox/reset")[0], 303)
        self.assertEqual(sb.generation, 2)
        self.assertFalse(old_db.exists(), "the old generation is removed once the new one is live")
        self.assertEqual((sb.root / "current").read_text(), "2")
        self.assertEqual(sb.runs_used, 2, "a reset must not re-arm agent runs")
        _, body, _ = self.c.get("/queue")
        self.assertIn(f"name=id value={qid}>", body)

    def test_expired_sandbox_gets_a_notice(self):
        c = Client(self.port)
        c.cookie = "sbx=" + "A" * 43
        _, body, _ = c.get("/queue")
        self.assertIn("expired", body)
        self.assertEqual(c.post("/decide", id=1, decision="approve", name="Ben")[0], 409)

    def test_head_answers_without_a_body(self):
        host, port = self.server.server_address[:2]
        with socket.create_connection((host, port), timeout=5) as sock:
            sock.sendall(b"HEAD / HTTP/1.0\r\nHost: x\r\n\r\n")
            raw = b""
            while chunk := sock.recv(65536):
                raw += chunk
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.0 200"), head[:40])
        self.assertEqual(body, b"")

    def test_agent_page_says_off_when_not_configured(self):
        _, body, _ = self.c.get("/agent")
        self.assertIn("not configured", body)
        self.assertNotIn("Run agent</button>", body)
        self.assertEqual(self.c.post("/agent/run", payment="x")[0], 429)


class SandboxLimitTests(unittest.TestCase):
    def make(self, **lim):
        clock = [1000.0]
        boxes = Sandboxes(Path(TMP.name) / f"lim-{time.monotonic_ns()}", SITE.template_db, Limits(**lim),
                          clock=lambda: clock[0])
        return boxes, clock

    def test_creates_per_ip_and_full(self):
        boxes, _ = self.make(creates_per_ip_per_hour=2, max_sandboxes=3)
        boxes.create("a"), boxes.create("a")
        with self.assertRaisesRegex(SandboxRefused, "this hour"):
            boxes.create("a")
        boxes.create("b")
        with self.assertRaisesRegex(SandboxRefused, "full"):
            boxes.create("c")

    def test_eviction_spares_busy_and_recent(self):
        boxes, clock = self.make(max_sandboxes=2, idle_ttl_s=3600, recent_s=600)
        _, busy = boxes.create("a")
        _, idle = boxes.create("b")
        busy.state = "agent"
        clock[0] += 4000
        self.assertEqual(boxes.evict(), 1)
        self.assertTrue(busy.root.exists(), "a busy sandbox is never evicted")
        self.assertFalse(idle.root.exists())
        _, recent = boxes.create("c")
        clock[0] += 300
        with self.assertRaisesRegex(SandboxRefused, "full"):
            boxes.create("d")  # one busy, one used five minutes ago: nothing may go
        self.assertTrue(recent.root.exists())

    def test_run_caps_and_refund(self):
        boxes, _ = self.make(runs_per_sandbox=5, site_runs_per_hour=7)
        _, sb = boxes.create("a")
        for _ in range(5):
            boxes.reserve_run(sb)
            boxes.finish_run(sb, refund=False)
        with self.assertRaisesRegex(SandboxRefused, "5 agent runs"):
            boxes.reserve_run(sb)  # the 6th
        _, sb2 = boxes.create("b")
        boxes.reserve_run(sb2)
        boxes.finish_run(sb2, refund=True)
        self.assertEqual(sb2.runs_used, 0)
        for _ in range(2):
            boxes.reserve_run(sb2)
            boxes.finish_run(sb2, refund=False)
        with self.assertRaisesRegex(SandboxRefused, "this hour"):
            boxes.reserve_run(sb2)  # site-wide: 5 + 2 used

    def test_one_global_work_slot(self):
        boxes, _ = self.make()
        _, a = boxes.create("a")
        _, b = boxes.create("b")
        boxes.reserve_run(a)
        with self.assertRaisesRegex(SandboxRefused, "busy"):
            boxes.reserve_run(b)
        self.assertEqual(b.runs_used, 0, "a refused run is not counted")
        with self.assertRaisesRegex(SandboxRefused, "running"):
            boxes.reset(a)
        boxes.finish_run(a, refund=False)
        boxes.reserve_run(b)

    def test_bad_sid_is_ignored(self):
        boxes, _ = self.make()
        for sid in (None, "", "../../etc", "x" * 43 + "/"):
            self.assertIsNone(boxes.get(sid))


# ---------------------------------------------------------------------- the live agent

class LiveAgentTests(ServerMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gw = FakeGateway()
        site = Site.__new__(Site)  # shares the module's template; no second boot
        site.workdir, site.data_dir, site.template_db = SITE.workdir, SITE.data_dir, SITE.template_db
        site.sandboxes = fresh_sandboxes("live", creates_per_ip_per_hour=10_000)
        site.runner = AgentRunner(site.sandboxes, SITE.data_dir, cls.gw.url, TOKEN)
        site.origins, site.secure_cookie, site.lock = {ORIGIN}, False, threading.Lock()
        cls.start_server(site)

    @classmethod
    def tearDownClass(cls):
        cls.stop_server()
        cls.gw.close()

    def setUp(self):
        self.c = Client(self.port)
        self.c.open_sandbox()
        self.sb = self.site.sandboxes.get(self.c.sid)

    def run_agent(self, pid):
        status, _, headers = self.c.post("/agent/run", payment=pid)
        self.assertEqual(status, 303)
        return wait_job(self.site, headers["Location"].rsplit("/", 1)[-1])

    def test_resolve_through_the_worker_and_gateway(self):
        pid = resolvable(self.sb.db)
        n_before = len(self.gw.bodies)
        job = self.run_agent(pid)
        self.assertEqual(job.status, "done", read_events(job.events))
        end = read_events(job.events)[-1]
        self.assertEqual((end["decision"], end["outcome"]), ("resolve", "missing_invoice"))
        self.assertTrue(end["draft"]["requires_approval"])
        sent = self.gw.bodies[n_before:]
        self.assertTrue(sent)
        for body in sent:  # B's evaluated settings on the wire, never a temperature
            self.assertNotIn("temperature", body)
            self.assertEqual(body["reasoning_effort"], "none")
        _, trace, _ = self.c.get(f"/agent/job/{job.id}")
        self.assertIn("list_payee_invoices", trace)
        self.assertIn("Drafted", trace)
        self.assertNotIn("http-equiv=refresh", trace)
        _, q, _ = self.c.get("/queue")
        self.assertIn("approval<span class=badge>agent:B</span>", q)
        self.assertEqual(self.site.sandboxes.runs_left(self.sb), 4)

    def test_rerun_shows_the_stored_trace_without_spending(self):
        pid = resolvable(self.sb.db)
        first = self.run_agent(pid)
        calls = len(self.gw.bodies)
        _, _, headers = self.c.post("/agent/run", payment=pid)
        self.assertEqual(headers["Location"], f"/agent/job/{first.id}")
        self.assertEqual(len(self.gw.bodies), calls)
        self.assertEqual(self.site.sandboxes.runs_left(self.sb), 4)
        _, body, _ = self.c.get(f"/agent/job/{first.id}")
        self.assertIn("nothing was spent", body)

    def test_escalation_and_a_payment_the_rules_decided_is_refused(self):
        pid = next(a["payment_id"] for a in abstentions(self.sb.db) if a["reason"] == "multiple_invoice_candidates")
        job = self.run_agent(pid)
        self.assertEqual(read_events(job.events)[-1]["decision"], "escalate")
        store = Store(self.sb.db)
        decided = store.conn.execute("SELECT payment_id FROM drafts WHERE source='rules:A' LIMIT 1").fetchone()[0]
        store.close()
        status, body, _ = self.c.post("/agent/run", payment=decided)
        self.assertEqual(status, 429)
        self.assertIn("not one of the rules", body)

    def test_jobs_are_private_to_their_sandbox(self):
        job = self.run_agent(abstentions(self.sb.db)[0]["payment_id"])
        other = Client(self.port)
        other.open_sandbox()
        self.assertEqual(other.get(f"/agent/job/{job.id}")[0], 404)
        self.assertEqual(other.get("/agent/job/../../etc")[0], 404)

    def test_switched_off_gateway_is_not_counted(self):
        self.gw.gw.set_enabled(False)
        try:
            job = self.run_agent(abstentions(self.sb.db)[1]["payment_id"])
        finally:
            self.gw.gw.set_enabled(True)
        self.assertEqual(job.status, "switched_off")
        self.assertEqual(self.site.sandboxes.runs_left(self.sb), 5)
        self.assertEqual(self.sb.state, "idle")

    def test_decisions_wait_while_the_agent_runs(self):
        self.sb.state = "agent"
        try:
            _, body, _ = self.c.post("/decide", id=1, decision="approve", name="Ben")
            self.assertIn("the agent is running", body)
            self.assertEqual(self.c.post("/sandbox/reset")[0], 409)
        finally:
            self.sb.state = "idle"


class WorkerTests(unittest.TestCase):
    """The worker's own guards, without HTTP."""

    def test_worker_environment_is_minimal_and_isolated(self):
        probe = Path(TMP.name) / "probe.py"
        probe.write_text("import json,os,sys\nopen(sys.argv[5],'a').write(json.dumps({'type':'end','status':'done',"
                         "'calls':1,'env':sorted(os.environ),'isolated':sys.flags.isolated})+'\\n')\n")
        boxes = fresh_sandboxes("env")
        _, sb = boxes.create("e")
        runner = AgentRunner(boxes, SITE.data_dir, "http://gw.test", TOKEN, worker=probe, background=False,
                             health=lambda url: {"enabled": True})
        os.environ["OPENAI_API_KEY"] = "sk-must-not-pass"
        try:
            job = runner.start(sb, abstentions(sb.db)[0]["payment_id"], "9.9.9.9")
        finally:
            del os.environ["OPENAI_API_KEY"]
        end = read_events(job.events)[-1]
        end["env"] = [k for k in end["env"] if not k.startswith("__CF_")]  # added by macOS to every process
        self.assertEqual(end["env"], sorted(["DEADLINE_S", "GATEWAY_TOKEN", "GATEWAY_URL", "LANG", "PATH",
                                             "SANDBOX_KEY", "VISITOR_IP"]))
        self.assertEqual(end["isolated"], 1, "the worker runs with python -I")

    def test_worker_script_imports_the_project_under_isolation(self):
        out = subprocess.run([sys.executable, "-I", str(ROOT / "demo" / "agent_worker.py"), "a", "b"],
                             capture_output=True, text=True, cwd="/")
        self.assertNotIn("ModuleNotFoundError", out.stderr)
        self.assertIn("ValueError", out.stderr)  # the wrong argument count, reached after the imports

    def test_terminal_gateway_status_makes_exactly_one_call(self):
        class Refusing:
            def __init__(self):
                self.chat = type("C", (), {})()
                self.chat.completions = self
                self.n = 0

            def create(self, **kw):
                self.n += 1
                err = Exception("refused")
                err.status_code, err.body = 429, {"error": {"type": "budget_exhausted"}}
                raise err

        inner, events = Refusing(), []
        tc = TraceClient(inner, lambda kind, **d: events.append((kind, d)), time.monotonic() + 60)
        boxes = fresh_sandboxes("term")
        store = Store(boxes.create("t")[1].db)
        try:
            # Even with B's retries on, a terminal status stops at once.
            agent = ApproachB(agent_layer(store), tc, max_api_retries=2, temperature=None, reasoning_effort="none",
                              sleep=lambda s: None)
            d = next(x for x in agent.decisions.values() if x.abstained)
            with self.assertRaises(GatewayStop):
                agent.process(d, "B:1:test")
            self.assertEqual(inner.n, 1)
            self.assertIsNone(store.conn.execute(
                "SELECT 1 FROM audit_events WHERE event='agent_decision'").fetchone(), "nothing recorded")
        finally:
            store.close()
        self.assertIn(("gateway_error", {"status": 429, "reason": "budget_exhausted"}), events)

    def test_deadline_stops_before_calling(self):
        inner = OfflineMockClient()
        tc = TraceClient(inner, lambda *a, **k: None, deadline=time.monotonic() - 1)
        with self.assertRaises(GatewayStop):
            tc.create(messages=[{"role": "system", "content": "s"}, {"role": "user", "content": "{}"}])
        self.assertEqual(inner.calls, 0)

    def test_redaction_keeps_public_words(self):
        boxes = fresh_sandboxes("red")
        store = Store(boxes.create("r")[1].db)
        try:
            vault = Vault(store.conn)
            name = next(p for p in vault.plaintexts() if len(p) > 6)
            vault.tokenise("vendor_name", "USDC")  # a vault value that is also an ordinary word
            r = Redactor(display_plaintexts(vault, "Pay in USDC from the USDC Treasury"))
        finally:
            store.close()
        out, hit = r.text(f"pay {name} 5 USDC, mail a@b.example\u202e")
        self.assertTrue(hit)
        self.assertNotIn(name, out)
        self.assertNotIn("a@b.example", out)
        self.assertNotIn("\u202e", out)
        self.assertIn("USDC", out)


class ReviewTests(unittest.TestCase):
    """P-7 gap (D4): agent auto-drafts show as awaiting review, bound to the draft version."""

    def test_review_is_bound_to_the_draft(self):
        boxes = fresh_sandboxes("rev")
        _, sb = boxes.create("r")
        store = Store(sb.db)
        drafted = None
        try:
            layer = agent_layer(store)
            for d in layer.run_match().decisions:
                if not d.abstained or store.transfer(d.payment_id).amount_raw > AUTO_DRAFT_LIMIT_RAW:
                    continue
                for inv in d.candidate_invoice_ids:
                    try:
                        drafted = layer.call("draft_journal_entry", {
                            "payment_id": d.payment_id, "outcome": "matched", "invoice_id": inv, "clause_id": "P-1",
                            "cited_tx_hashes": [d.tx_hash], "cited_invoice_fields": ["invoice_id"]})
                        break
                    except Exception:
                        continue
                if drafted:
                    break
        finally:
            store.close()
        self.assertIsNotNone(drafted, "no agent auto-draft could be made")
        qid = drafted["queue_id"]
        item = lambda: next(i for i in views.queue(sb.db, False, sb.reviews) if i["id"] == qid)
        self.assertTrue(item()["agent"] and item()["needs_review"])
        self.assertIsNone(item()["reviewed_by"])
        self.assertEqual(views.review(sb, qid, "<b>")["status"], "refused")
        self.assertEqual(views.review(sb, qid, "Ben")["status"], "reviewed")
        self.assertEqual(item()["reviewed_by"], "Ben")
        rules_auto = next(i for i in views.queue(sb.db, True) if i["kind"] == "auto_draft" and not i["agent"])
        self.assertEqual(views.review(sb, rules_auto["id"], "Ben")["status"], "refused")
        sb.reviews[qid].version += 1  # the draft moved on: the review no longer binds
        self.assertIsNone(item()["reviewed_by"])


class MarkdownTests(unittest.TestCase):
    def test_escapes_html_and_renders_tables(self):
        out = render_markdown("# T <b>\n\n| a | b |\n|---|---|\n| `x` | **y** |\n- <i>z</i>")
        self.assertIn("<h2>T &lt;b&gt;</h2>", out)
        self.assertIn("<td><code>x</code></td><td><b>y</b></td>", out)
        self.assertIn("<li>&lt;i&gt;z&lt;/i&gt;</li>", out)


if __name__ == "__main__":
    unittest.main()
