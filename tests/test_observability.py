"""Langfuse export (gateway/otel.py, demo/telemetry.py), the /ops page and the backfill. Offline.

A recording ``post`` stands in for Langfuse. The end-to-end test runs one live
agent job through the real gateway and checks that the gateway's generations
and the demo's agent and tool spans form one trace tree.
"""

from __future__ import annotations

import json
import tempfile
import threading
import unittest
from pathlib import Path

import tests.test_demo as td
from demo.app import Site
from demo.jobs import read_events
from demo.sandbox import Limits
from demo.telemetry import run_spans
from gateway.otel import (OTLP_PATH, SCORES_PATH, Exporter, LangfuseConfig, Span, otlp_body, run_root_key,
                          run_trace_key, span_id, trace_id)
from observability import backfill
from tests.test_gateway import b_body, call, headers, make

CFG = dict(host="https://lf.test", project_id="proj-1", secret_key="sk-lf-CANARY")


class Recorder:
    def __init__(self, status=200, exc=None):
        self.status, self.exc, self.calls = status, exc, []

    def __call__(self, url, body, hdrs, timeout):
        self.calls.append((url, json.loads(body), hdrs))
        if self.exc:
            raise self.exc
        return self.status

    def spans(self) -> list[dict]:
        return [s for url, b, _ in self.calls if url.endswith(OTLP_PATH)
                for rs in b["resourceSpans"] for ss in rs["scopeSpans"] for s in ss["spans"]]


def exporter(post=None, **over) -> tuple[Exporter, Recorder]:
    rec = post or Recorder()
    return Exporter(LangfuseConfig(**{**CFG, **over}), "test", post=rec, background=False), rec


def attrs(span: dict) -> dict:
    out = {}
    for a in span["attributes"]:
        (kind, v), = a["value"].items()
        out[a["key"]] = int(v) if kind == "intValue" else v
    return out


class ExporterTests(unittest.TestCase):
    def test_off_without_full_config(self):
        for env in ({}, {"LANGFUSE_HOST": "https://x", "LANGFUSE_PROJECT_ID": "p"},
                    {"LANGFUSE_HOST": "http://x", "LANGFUSE_PROJECT_ID": "p", "LANGFUSE_SECRET_KEY": "s"}):
            self.assertFalse(LangfuseConfig.from_env(env).enabled, env)
        exp, rec = exporter(secret_key="")
        exp.add(Span("t", "s", "n", 1, 2))
        exp.flush()
        self.assertEqual((rec.calls, exp.status()["queued"]), ([], 0))

    def test_standard_langfuse_names_and_basic_auth(self):
        c = LangfuseConfig.from_env({"LANGFUSE_BASE_URL": "cloud.langfuse.com/ ", "LANGFUSE_PUBLIC_KEY": "pk-lf-1",
                                     "LANGFUSE_SECRET_KEY": "sk-lf-2"})
        self.assertEqual((c.enabled, c.host), (True, "https://cloud.langfuse.com"))
        exp, rec = exporter(post=None, project_id="", public_key="pk-lf-1", secret_key="sk-lf-2")
        exp.add(Span("t", "s", "n", 1, 2))
        exp.flush()
        h = rec.calls[0][2]
        self.assertEqual(h["Authorization"], "Basic " + __import__("base64").b64encode(b"pk-lf-1:sk-lf-2").decode())
        self.assertNotIn("langfuse-project-id", h)

    def test_missing_names_settings_never_values(self):
        c = LangfuseConfig.from_env({"LANGFUSE_HOST": "http://x", "LANGFUSE_SECRET_KEY": "sk-lf-SECRET"})
        self.assertEqual(c.missing(), ["LANGFUSE_HOST (an https URL)", "LANGFUSE_PUBLIC_KEY or LANGFUSE_PROJECT_ID"])
        st = Exporter(c, "t", background=False).status()
        self.assertFalse(st["enabled"])
        self.assertNotIn("sk-lf-SECRET", json.dumps(st))

    def test_env_flags(self):
        c = LangfuseConfig.from_env({"LANGFUSE_HOST": "https://h/", "LANGFUSE_PROJECT_ID": "p",
                                     "LANGFUSE_SECRET_KEY": "s", "LANGFUSE_CONTENT": "metadata"})
        self.assertEqual((c.enabled, c.host, c.content, c.public_traces), (True, "https://h", "metadata", False))
        self.assertEqual(LangfuseConfig.from_env({"LANGFUSE_CONTENT": "anything"}).content, "full")

    def test_sends_otlp_with_langfuse_headers(self):
        exp, rec = exporter()
        exp.add(Span("run:j1", "a", "agent run", 1_000, 2_000, {"x": 1, "y": True, "z": ["a"], "n": None}),
                Span("run:j1", "b", "tool", 1_500, 1_400, parent_key="a", error=True))
        exp.score(traceId="t", name="s", value=1.0, dataType="NUMERIC")
        exp.flush()
        (u1, body, h), (u2, scores, _) = rec.calls
        self.assertEqual((u1, u2), ("https://lf.test" + OTLP_PATH, "https://lf.test" + SCORES_PATH))
        self.assertEqual(h["Authorization"], "Bearer sk-lf-CANARY")
        self.assertEqual((h["langfuse-project-id"], h["x-langfuse-ingestion-version"]), ("proj-1", "4"))
        a, b = rec.spans()
        self.assertEqual(a["traceId"], trace_id("run:j1"))
        self.assertEqual((len(a["traceId"]), len(a["spanId"])), (32, 16))
        self.assertEqual(b["parentSpanId"], a["spanId"])
        self.assertNotIn("parentSpanId", a)
        self.assertEqual(attrs(a), {"x": 1, "y": True, "z": {"values": [{"stringValue": "a"}]}})
        self.assertEqual(b["endTimeUnixNano"], b["startTimeUnixNano"])  # never ends before it starts
        self.assertEqual((a["status"]["code"], b["status"]["code"]), (1, 2))
        self.assertEqual(scores, [{"traceId": "t", "name": "s", "value": 1.0, "dataType": "NUMERIC"}])
        self.assertEqual((exp.counts["spans_sent"], exp.counts["scores_sent"]), (2, 1))

    def test_failures_are_counted_never_raised(self):
        for rec in (Recorder(status=500), Recorder(exc=OSError("down"))):
            exp, _ = exporter(rec)
            exp.add(Span("t", "s", "n", 1, 2))
            exp.flush()
            self.assertEqual((exp.counts["spans_sent"], exp.counts["spans_failed"]), (0, 1))

    def test_full_queue_drops_oldest_and_daily_cap(self):
        exp = Exporter(LangfuseConfig(**CFG, daily_span_cap=5), "t", post=Recorder(), background=False, max_queue=3)
        exp.add(*[Span("t", str(i), "n", 1, 2) for i in range(7)])
        self.assertEqual((exp.counts["spans_dropped"], exp.counts["spans_capped"], len(exp.spans)), (2, 2, 3))
        self.assertEqual([s.span_key for s in exp.spans], ["2", "3", "4"])

    def test_batches(self):
        exp, rec = exporter()
        exp.batch = 2
        exp.add(*[Span("t", str(i), "n", 1, 2) for i in range(5)])
        exp.flush()
        self.assertEqual(len(rec.calls), 3)
        self.assertEqual(len(rec.spans()), 5)


class GatewayExportTests(unittest.TestCase):
    def gen(self, content="full", **hdr):
        g, _, logs = make()
        g.telemetry, rec = exporter(content=content)
        status, _ = call(g, b_body(), headers(**hdr))
        g.telemetry.flush()
        return status, rec.spans(), logs

    def test_generation_in_the_run_trace(self):
        status, (s,), _ = self.gen()
        self.assertEqual(status, 200)
        a = attrs(s)
        self.assertEqual(s["traceId"], trace_id(run_trace_key("run1")))
        self.assertEqual(s["parentSpanId"], span_id(run_root_key("run1")))
        self.assertEqual(a["langfuse.observation.type"], "generation")
        self.assertEqual(a["langfuse.observation.model.name"], "gpt-6-luna")
        self.assertEqual(json.loads(a["langfuse.observation.usage_details"]),
                         {"input": 100, "output": 20, "total": 120, "input_cached_tokens": 50,
                          "output_reasoning_tokens": 0})
        self.assertEqual(a["langfuse.session.id"], "sb1")
        self.assertNotIn("1.2.3.4", json.dumps(s))  # the visitor IP goes only as a salted hash
        self.assertIn("system", json.loads(a["langfuse.observation.input"])[0]["role"])
        self.assertEqual(json.loads(a["langfuse.observation.output"]), {"content": "{}"})
        self.assertEqual(json.loads(a["langfuse.observation.model.parameters"]),  # as sent, after the clamp
                         {"reasoning_effort": "none", "max_completion_tokens": 1500})

    def test_metadata_mode_sends_no_content(self):
        _, (s,), _ = self.gen(content="metadata")
        a = attrs(s)
        for k in ("langfuse.observation.input", "langfuse.observation.output", "langfuse.observation.model.parameters"):
            self.assertNotIn(k, a)
        self.assertIn("langfuse.observation.usage_details", a)

    def test_refusals_are_exported_without_the_request(self):
        g, _, _ = make()
        g.telemetry, rec = exporter()
        msgs = b_body()["messages"] + [{"role": "tool", "tool_call_id": "c1",
                                        "content": json.dumps({"email": "a@b.example"})}]
        status, _ = call(g, b_body(messages=msgs))
        g.telemetry.flush()
        (s,) = rec.spans()
        a = attrs(s)
        self.assertEqual((status, a["langfuse.observation.status_message"]), (422, "pii_in_request"))
        self.assertEqual(a["langfuse.observation.level"], "WARNING")
        self.assertNotIn("langfuse.observation.input", a)  # a refused request is not sent on
        self.assertNotIn("a@b.example", json.dumps(s))

    def test_unauthenticated_calls_are_not_exported(self):
        _, spans, _ = self.gen(Authorization="Bearer wrong")
        self.assertEqual(spans, [])

    def test_a_broken_exporter_never_breaks_a_call(self):
        g, _, logs = make()

        class Broken:
            content = True

            def common(self, **_):
                raise RuntimeError("boom")

        g.telemetry = Broken()
        status, _ = call(g, b_body())
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(logs[-1])["outcome"], "ok")

    def test_usage_reports_latency_and_telemetry(self):
        g, _, _ = make()
        g.telemetry, _ = exporter()
        call(g, b_body())
        u = g.usage()
        self.assertEqual(u["latency_ms"]["n"], 1)
        self.assertTrue(u["telemetry"]["enabled"])
        self.assertNotIn("sk-lf", json.dumps(u))


class LiveTraceTests(td.ServerMixin, unittest.TestCase):
    """One agent run end to end: gateway generations and demo spans in one tree."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.gw = td.FakeGateway()
        cls.gw.gw.telemetry, cls.gw_rec = exporter()
        cls.demo_exp, cls.demo_rec = exporter()
        site = Site(Path(cls.tmp.name) / "work", origins=(td.ORIGIN,), gateway_url=cls.gw.url,
                    gateway_token=td.TOKEN, limits=Limits(creates_per_ip_per_hour=10_000), telemetry=cls.demo_exp)
        td.SITE = site  # td.resolvable reads the module's site for its data directory
        cls.start_server(site)

    @classmethod
    def tearDownClass(cls):
        cls.stop_server()
        cls.gw.close()
        cls.tmp.cleanup()

    def test_one_tree_per_run_and_ops_shows_it(self):
        c = td.Client(self.port)
        c.open_sandbox()
        sb = self.site.sandboxes.get(c.sid)
        status, _, hdrs = c.post("/agent/run", payment=td.resolvable(sb.db))
        job = td.wait_job(self.site, hdrs["Location"].rsplit("/", 1)[-1])
        self.assertEqual(job.status, "done", read_events(job.events))
        self.gw.gw.telemetry.flush()
        self.demo_exp.flush()
        gens, demo = self.gw_rec.spans(), self.demo_rec.spans()
        trace = trace_id(run_trace_key(job.id))
        root = span_id(run_root_key(job.id))
        self.assertTrue(gens)
        self.assertEqual(len(gens), job.calls)
        for s in gens + demo:
            self.assertEqual(s["traceId"], trace)
        self.assertTrue(all(s["parentSpanId"] == root for s in gens))
        (r,) = [s for s in demo if s["spanId"] == root]
        ra = attrs(r)
        self.assertEqual((ra["langfuse.observation.type"], ra["langfuse.observation.metadata.decision"]),
                         ("agent", "resolve"))
        tools = [s for s in demo if attrs(s)["langfuse.observation.type"] == "tool"]
        self.assertIn("list_payee_invoices", [t["name"] for t in tools])
        self.assertTrue(all(t["parentSpanId"] == root for t in tools))
        self.assertTrue(all(json.loads(attrs(t)["langfuse.observation.input"]) is not None for t in tools))
        # the session is the hashed sandbox key on both sides, never the cookie value
        sessions = {attrs(s)["langfuse.session.id"] for s in gens + demo}
        self.assertEqual(sessions, {sb.key})
        self.assertNotIn(c.sid, json.dumps(gens + demo))

        status, page, _ = c.get("/ops")
        self.assertEqual(status, 200)
        for text in ("agent runs since start", "done 1", "resolve", "Langfuse export"):
            self.assertIn(text, page)
        for secret in (c.sid, sb.key, job.id, "sk-lf-CANARY", td.TOKEN):
            self.assertNotIn(secret, page)

        status, page, _ = c.post("/ops/gateway")
        self.assertEqual(status, 200)
        self.assertIn("model tokens today", page)
        self.assertNotIn("None", page)
        self.assertNotIn(td.TOKEN, page)
        self.assertEqual(c.post("/ops/gateway", origin="http://evil.test")[0], 403)


class OpsPageTests(unittest.TestCase):
    def test_ops_without_the_agent(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        site = Site(Path(tmp.name) / "w", origins=(td.ORIGIN,))
        srv = type("S", (td.ServerMixin,), {})
        srv.start_server(site)
        self.addCleanup(srv.stop_server)
        c = td.Client(srv.port)
        status, page, _ = c.get("/ops")
        self.assertEqual(status, 200)
        self.assertIn("not configured", page)
        self.assertIn("off: needs LANGFUSE_HOST (an https URL), LANGFUSE_SECRET_KEY", page)
        self.assertIn('href="/ops"', page)
        status, page, _ = c.post("/ops/gateway")
        self.assertIn("not configured", page)


class OpsGatewayPanelTests(unittest.TestCase):
    def test_fresh_gateway_shows_dashes(self):
        from demo.ops import gateway_html
        page = gateway_html({"enabled": False, "latency_ms": {"n": 0, "p50": None, "p95": None},
                             "telemetry": {"enabled": False}})
        self.assertIn("- / - (n=0)", page)
        self.assertNotIn("None", page)
        self.assertIn("Check the model gateway", gateway_html(None))
        self.assertIn("did not answer (URLError)", gateway_html({"error": "URLError"}))


class BackfillTests(unittest.TestCase):
    def setUp(self):
        # Run from an empty folder: a developer's own .langfuse.env in the checkout must not leak in.
        import os
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cwd = os.getcwd()
        os.chdir(tmp.name)
        self.addCleanup(os.chdir, cwd)

    def runs(self) -> Path:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name) / "checkout" / "runs" / "eval"  # laid out like a checkout
        root.mkdir(parents=True)
        (root / "report.json").write_text(json.dumps({"runs_requested": 1}))
        head = {"metrics": {"exact_link": {"accuracy": 0.5}, "coverage": {"coverage_rate": 1.0},
                            "wrong_entry": {"wrong_entry_rate": None}}, "n": 2}
        step = {"step": 1, "latency_ns": 2_000_000_000, "model_returned": "gpt-6-luna", "prompt_tokens": 10,
                "completion_tokens": 2, "cached_tokens": 0, "reasoning_tokens": 0, "finish_reason": "tool_calls",
                "tool_calls": ["get_payment", "search_policy"]}
        for arm in "ABC":
            d = root / arm / "run-1"
            d.mkdir(parents=True)
            (d / "run.json").write_text(json.dumps({"payments": 2, "decided": 1, "prompt_tokens": 10}))
            (root / arm / "score.json").write_text(json.dumps({"scorer_version": "1.1", "runs": [{"headline": head}]}))
        (root / "B" / "run-1" / "metrics.jsonl").write_text(
            json.dumps({"payment_id": "0xp:0", "latency_ns": 3_000_000_000, "status": "escalated",
                        "step_log": [step, {**step, "step": 2, "tool_calls": []}]}) + "\n")
        (root / "B" / "run-1" / "predictions.jsonl").write_text(
            json.dumps({"payment_id": "0xp:0", "abstained": True, "explanation": "PAYEE NAME"}) + "\n")
        (root / "C" / "run-1" / "metrics.json").write_text(json.dumps({"latency_ns": 1, "step_log": [step]}))
        return root

    def test_build_and_resend_is_stable(self):
        root = self.runs()
        exp, _ = exporter()
        spans, scores = backfill.build(root, exp)
        again, scores2 = backfill.build(root, exp)
        self.assertEqual([s.otlp() for s in spans], [s.otlp() for s in again])
        self.assertEqual(scores, scores2)
        body = otlp_body(spans, "eval")["resourceSpans"][0]["scopeSpans"][0]["spans"]
        ids = {s["spanId"] for s in body}
        self.assertEqual(len(ids), len(body))
        self.assertTrue(all(s.get("parentSpanId", next(iter(ids))) in ids for s in body))
        self.assertEqual(len({s["traceId"] for s in body}), 3)
        kinds = [attrs(s)["langfuse.observation.type"] for s in body]
        self.assertEqual(kinds.count("generation"), 3)  # two B steps, one C call
        self.assertEqual(kinds.count("tool"), 4)
        self.assertNotIn("PAYEE NAME", json.dumps(body))  # explanations are not sent
        names = sorted({s["name"] for s in scores})
        self.assertEqual(names, ["abstain_slice.coverage_rate", "abstain_slice.exact_link_accuracy"])  # None skipped
        self.assertEqual(len(scores), 6)
        self.assertEqual(len({s["id"] for s in scores}), 6)
        for s in body:
            self.assertLessEqual(int(s["startTimeUnixNano"]), int(s["endTimeUnixNano"]))

    def test_env_file_adds_only_langfuse_settings_and_env_wins(self):
        root = self.runs()
        f = root / "lf.env"
        f.write_text("# keys\nexport LANGFUSE_HOST='https://lf.test'\nLANGFUSE_SECRET_KEY = \"sk\"\n"
                     "OPENAI_API_KEY=nope\nLANGFUSE_PUBLIC_KEY=pk-file\nbroken line\n")
        env = {"LANGFUSE_PUBLIC_KEY": "pk-env"}
        self.assertEqual(backfill.load_env_file(f, env), 2)
        self.assertEqual(env, {"LANGFUSE_PUBLIC_KEY": "pk-env", "LANGFUSE_HOST": "https://lf.test",
                               "LANGFUSE_SECRET_KEY": "sk"})
        self.assertEqual(backfill.load_env_file(root / "absent", env), 0)

    def test_key_file_is_found_next_to_the_runs(self):
        root = self.runs()  # stands for <checkout>/runs/eval
        checkout = root.parent.parent
        sent = []
        (checkout / ".langfuse.env").write_text("LANGFUSE_HOST=https://lf.test\nLANGFUSE_PUBLIC_KEY=pk\n"
                                                 "LANGFUSE_SECRET_KEY=sk\n")
        import os
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("LANGFUSE_")}
        self.addCleanup(os.environ.update, saved)
        orig = backfill.Exporter.flush
        backfill.Exporter.flush = lambda self: sent.append((self.cfg.host, len(self.spans)))
        self.addCleanup(setattr, backfill.Exporter, "flush", orig)
        orig_check = backfill.already_sent
        backfill.already_sent = lambda exp, keys: []
        self.addCleanup(setattr, backfill, "already_sent", orig_check)
        self.assertEqual(backfill.main(["--runs-dir", str(root)]), 0)
        self.assertEqual(sent, [("https://lf.test", 11)])

    def test_already_sent_checks_each_trace(self):
        exp, _ = exporter(project_id="", public_key="pk")
        seen = []

        def get(url, headers):
            seen.append((url, headers))
            return {"data": [{"id": "x"}]} if trace_id("eval:B:run-1") in url else {"data": []}

        self.assertEqual(backfill.already_sent(exp, ["eval:A:run-1", "eval:B:run-1"], get), ["eval:B:run-1"])
        self.assertTrue(all("/api/public/v2/observations?traceId=" in u for u, _ in seen))
        self.assertTrue(seen[0][1]["Authorization"].startswith("Basic "))

    def test_send_stops_when_langfuse_already_has_the_traces(self):
        root = self.runs()
        (root.parent.parent / ".langfuse.env").write_text(
            "LANGFUSE_HOST=https://lf.test\nLANGFUSE_PUBLIC_KEY=pk\nLANGFUSE_SECRET_KEY=sk\n")
        import os
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("LANGFUSE_")}
        self.addCleanup(os.environ.update, saved)
        sent = []
        orig_flush, orig_check = backfill.Exporter.flush, backfill.already_sent
        backfill.Exporter.flush = lambda self: sent.append(len(self.spans))
        self.addCleanup(setattr, backfill.Exporter, "flush", orig_flush)
        self.addCleanup(setattr, backfill, "already_sent", orig_check)
        backfill.already_sent = lambda exp, keys: keys[:1]
        self.assertEqual(backfill.main(["--runs-dir", str(root)]), 3)
        self.assertEqual(sent, [])
        self.assertEqual(backfill.main(["--runs-dir", str(root), "--resend"]), 0)
        self.assertEqual(sent, [11])

        def boom(exp, keys):
            raise OSError("offline")

        backfill.already_sent = boom
        self.assertEqual(backfill.main(["--runs-dir", str(root)]), 3)
        self.assertEqual(sent, [11])

    def test_dry_run_sends_nothing_and_send_needs_keys(self):
        root = self.runs()
        out = root / "out.json"
        self.assertEqual(backfill.main(["--runs-dir", str(root), "--dry-run", str(out)]), 0)
        self.assertIn("resourceSpans", out.read_text())
        import os
        saved = {k: os.environ.pop(k) for k in list(os.environ) if k.startswith("LANGFUSE_")}
        self.addCleanup(os.environ.update, saved)
        self.assertEqual(backfill.main(["--runs-dir", str(root), "--env-file", str(root / "absent")]), 2)


if __name__ == "__main__":
    unittest.main()
