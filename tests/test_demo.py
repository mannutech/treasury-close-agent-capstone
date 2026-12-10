"""The hosted demo: a real server on a free port, driven over HTTP. No network beyond localhost."""

from __future__ import annotations

import re
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from demo.app import Demo, make_handler, render_markdown


class DemoServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.demo = Demo(Path(cls.tmp.name) / "work")
        cls.demo.reset()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.demo))
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmp.cleanup()

    def get(self, path):
        with urllib.request.urlopen(self.base + path) as r:
            return r.status, r.read().decode()

    def post(self, path, **form):
        data = urllib.parse.urlencode(form).encode()
        try:
            with urllib.request.urlopen(self.base + path, data=data) as r:
                return r.status, r.read().decode(), r.url
        except urllib.error.HTTPError as err:
            return err.code, err.read().decode(), path

    def open_approval_id(self) -> int:
        _, body = self.get("/queue")
        ids = re.findall(r"name=id value=(\d+)", body)
        self.assertTrue(ids, "no open approval items")
        return int(ids[0])

    def test_pages_render(self):
        for path in ("/", "/queue", "/queue?all=1", "/report", "/results", "/healthz"):
            status, _ = self.get(path)
            self.assertEqual(status, 200, path)

    def test_overview_counts_match_the_close(self):
        _, body = self.get("/")
        self.assertIn("120", body)  # transfers
        self.assertIn("57", body)   # drafted by the rules

    def test_head_answers_without_a_body(self):
        # A raw socket: http.client never reads a body on HEAD, so it can't see one sent by mistake.
        import socket
        host, port = self.server.server_address[:2]
        with socket.create_connection((host, port), timeout=5) as sock:
            sock.sendall(b"HEAD / HTTP/1.0\r\nHost: x\r\n\r\n")
            raw = b""
            while chunk := sock.recv(65536):
                raw += chunk
        head, _, body = raw.partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.0 200"), head[:40])
        self.assertIn(b"Content-Length:", head)
        self.assertEqual(body, b"")

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get("/nope")
        self.assertEqual(cm.exception.code, 404)

    def test_approve_binds_named_human_and_shows_payee_only_then(self):
        qid = self.open_approval_id()
        status, body, url = self.post("/decide", id=qid, decision="approve", name="Asha Rao")
        self.assertEqual(status, 200)
        self.assertIn(f"Queue item {qid}: approved", body)
        self.assertIn("Payee:", body)
        self.assertNotIn("Asha", url)  # nothing personal in the URL
        _, report = self.get("/report")
        self.assertRegex(report, r"with a valid bound approval: [1-9]")
        # A second decision on the same item is refused by the tool layer.
        _, body, _ = self.post("/decide", id=qid, decision="reject", name="Asha Rao")
        self.assertIn("Refused", body)

    def test_reject_works(self):
        qid = self.open_approval_id()
        _, body, _ = self.post("/decide", id=qid, decision="reject", name="Ben")
        self.assertIn(f"Queue item {qid}: rejected", body)

    def test_name_is_required_and_validated(self):
        qid = self.open_approval_id()
        for bad in ("", "   ", "<script>", "x" * 61):
            _, body, _ = self.post("/decide", id=qid, decision="approve", name=bad)
            self.assertIn("Refused", body, bad)
            self.assertNotIn("<script>", body.split("</nav>", 1)[1].replace("&lt;script&gt;", ""))

    def test_exception_cannot_be_approved(self):
        _, body = self.get("/queue")
        exc = re.search(r"<tr><td>(\d+)</td><td>exception</td>", body)
        self.assertIsNotNone(exc)
        _, body, _ = self.post("/decide", id=exc.group(1), decision="approve", name="Ben")
        self.assertIn("Refused", body)
        self.assertIn("no draft to approve", body)

    def test_bad_input_is_400(self):
        self.assertEqual(self.post("/decide", id="x", decision="approve", name="Ben")[0], 400)
        self.assertEqual(self.post("/decide", id=1, decision="post", name="Ben")[0], 400)

    def test_no_route_posts_or_pays(self):
        for path in ("/post", "/pay", "/approve_all"):
            self.assertEqual(self.post(path, id=1)[0], 404, path)


class DemoResetTests(unittest.TestCase):
    def test_reset_restores_a_fresh_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            demo = Demo(Path(tmp) / "work")
            first = demo.reset()
            self.assertEqual(first, {"payments": 120, "drafted": 57, "queued": 63})
            qid = demo.queue(False)
            qid = next(i["id"] for i in qid if i["kind"] == "approval")
            self.assertEqual(demo.decide(qid, "Ben", "approve")["status"], "approved")
            demo.reset()
            item = next(i for i in demo.queue(True) if i["id"] == qid)
            self.assertEqual(item["status"], "open")


class MarkdownTests(unittest.TestCase):
    def test_escapes_html_and_renders_tables(self):
        out = render_markdown("# T <b>\n\n| a | b |\n|---|---|\n| `x` | **y** |\n- <i>z</i>")
        self.assertIn("<h2>T &lt;b&gt;</h2>", out)
        self.assertIn("<th>a</th>", out)
        self.assertIn("<td><code>x</code></td><td><b>y</b></td>", out)
        self.assertNotIn("---", out)
        self.assertIn("<li>&lt;i&gt;z&lt;/i&gt;</li>", out)


if __name__ == "__main__":
    unittest.main()
