"""The evaluation runner: runs, cost and token totals, the scorer, median with min-max.

Orchestration is tested with injected executors that write hand-built
predictions, scored by the real (unchanged) scorer against a hand-built truth.
One end-to-end ``--mock`` test runs every real arm on the generated dataset;
it is skipped when ``data/out`` is absent (set CLOSE_DATA_DIR to point at it).

Run: .venv/bin/python -m unittest tests.test_runner -v
"""

from __future__ import annotations

import ast
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from eval import runner as r

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CLOSE_DATA_DIR", ROOT / "data" / "out"))
HAVE_DATA = (DATA / "invoices").is_dir() and (DATA / "truth.json").is_file()

TX1, TX2 = "0x" + "1" * 64, "0x" + "2" * 64
P1, P2 = f"{TX1}:0", f"{TX2}:0"
ENTRY = {"debit_account": "Accounts Payable", "credit_account": "USDC Treasury", "amount_raw": 5_000_000,
         "currency": "USDC"}
TRUTH = [
    {"payment_id": P1, "invoice_id": "INV-1", "outcome": "matched", "is_abstain_case": True,
     "expected_entry": ENTRY, "requires_approval": False, "policy_clause": "P-7", "seed_note": "fixture"},
    {"payment_id": P2, "invoice_id": "INV-2", "outcome": "matched", "is_abstain_case": False,
     "expected_entry": ENTRY, "requires_approval": False, "policy_clause": "P-7", "seed_note": "fixture"},
]


def row(pid, tx, decided=True):
    if not decided:
        return {"payment_id": pid, "invoice_id": None, "outcome": None, "abstained": True, "cited_tx_hashes": [],
                "cited_clause": None, "cited_invoice_fields": [], "entry": None, "explanation": ""}
    return {"payment_id": pid, "invoice_id": "INV-1" if pid == P1 else "INV-2", "outcome": "matched",
            "abstained": False, "cited_tx_hashes": [tx], "cited_clause": "P-7", "cited_invoice_fields": ["amount"],
            "entry": ENTRY, "explanation": "x"}


class FakeExecutors:
    """Writes predictions per run; the model arms get the abstain case right on runs 1, 2 and 4 only.

    Tokens per run: 100, 300, 200, 500, 400 (median 300). Calls are recorded so resume can be checked.
    """

    TOKENS = {1: 100, 2: 300, 3: 200, 4: 500, 5: 400}

    def __init__(self, fail_on=None):
        self.calls: list[tuple[str, int]] = []
        self.fail_on = fail_on

    def __call__(self, kind):
        def ex(arm, run_no, run_dir, ctx):
            self.calls.append((arm.label, run_no))
            if self.fail_on == (arm.label, run_no):
                raise RuntimeError("simulated crash")
            model_arm = arm.model is not None
            right = (not model_arm) or run_no in (1, 2, 4)
            rows = [row(P1, TX1, decided=right), row(P2, TX2)]
            (run_dir / "predictions.jsonl").write_text("".join(json.dumps(x) + "\n" for x in rows))
            toks = self.TOKENS[run_no] if model_arm else 0
            return {"payments": 2, "decided": sum(not x["abstained"] for x in rows),
                    "abstained": sum(x["abstained"] for x in rows), "models_returned": [arm.model] if model_arm else [],
                    "prompt_tokens": toks, "completion_tokens": 10 if model_arm else 0, "reasoning_tokens": 0,
                    "cached_tokens": 0, "total_tokens": toks + 10 if model_arm else 0, "cost_pico_usd": (toks * 2 + 10 * 8) * 1_000_000 if model_arm else 0,
                    "steps": 1 if model_arm else 0, "tool_calls": 0, "latency_ms_p50": run_no,
                    "latency_ms_p95": run_no}
        return ex


class Fixture:
    def __init__(self):
        self.tmp = tempfile.TemporaryDirectory()
        d = Path(self.tmp.name)
        self.data = d / "data"
        (self.data / "invoices").mkdir(parents=True)
        (self.data / "transfers.json").write_text("[]")
        (self.data / "vendors.json").write_text("[]")
        (self.data / "invoices" / "INV-1.pdf").write_bytes(b"%PDF fixture")
        self.truth = d / "truth.json"
        self.truth.write_text(json.dumps(TRUTH))
        self.out = d / "out"

    def ctx(self, prices=None, mock=False):
        return r.Context(data_dir=self.data, mock=mock, prices=prices or {}, temperature=0, max_api_retries=2,
                         b_max_total_tokens=None, c_max_total_tokens=150_000, c_max_completion_tokens=48_000,
                         client_factory=lambda kind: None)

    def run(self, fake, arms=r.ARMS, n=5, prices=None):
        execs = {k: fake(k) for k in ("rules", "b", "c")}
        with redirect_stderr(io.StringIO()), redirect_stdout(io.StringIO()):
            return r.run_all(list(arms), n, self.out, self.truth, self.ctx(prices), executors=execs)

    def cleanup(self):
        self.tmp.cleanup()


class Case(unittest.TestCase):
    def setUp(self):
        self.fx = Fixture()

    def tearDown(self):
        self.fx.cleanup()


# ============================================================================ arms and models

class ArmTests(unittest.TestCase):
    def test_arms_and_pinned_models(self):
        arms = {a.label: a for a in r.ARMS}
        self.assertEqual(list(arms), ["A", "B", "C"])  # DECISIONS 2.1: no separate cheap arm
        self.assertIsNone(arms["A"].model)
        self.assertEqual(arms["B"].model, "gpt-6-luna")
        self.assertEqual(arms["C"].model, arms["B"].model)

    def test_mock_requests_the_mock_model(self):
        fx = Fixture()
        try:
            self.assertEqual(fx.ctx(mock=True).model_for(r.ARMS[1]), r.MOCK_MODEL)
            self.assertEqual(fx.ctx().model_for(r.ARMS[1]), "gpt-6-luna")
            self.assertIsNone(fx.ctx().model_for(r.ARMS[0]))
        finally:
            fx.cleanup()


# ============================================================================ prices

class PriceTests(unittest.TestCase):
    def test_integer_micro_usd_per_mtok(self):
        model, p = r.parse_price("gpt-6.2-sol=2000000,8000000,500000")
        self.assertEqual(model, "gpt-6.2-sol")
        self.assertEqual((p.input_micro_usd_per_mtok, p.output_micro_usd_per_mtok,
                          p.cached_input_micro_usd_per_mtok), (2_000_000, 8_000_000, 500_000))
        self.assertIsNone(r.parse_price("m=1,2")[1].cached_input_micro_usd_per_mtok)

    def test_floats_negatives_and_junk_are_refused(self):
        for bad in ("m=1.5,2", "m=-1,2", "m=1", "=1,2", "m1,2", "m=1,2,3,4", "m=1e6,2"):
            with self.assertRaises(r.RunnerError, msg=bad):
                r.parse_price(bad)


# ============================================================================ statistics

class StatTests(unittest.TestCase):
    def test_median_not_mean_and_integers_stay_integers(self):
        self.assertEqual(r.stat([100, 300, 200, 500, 400]), {"median": 300, "min": 100, "max": 500, "n_defined": 5})
        self.assertEqual(r.stat([1, 1, 10])["median"], 1)  # mean would be 4
        self.assertIsInstance(r.stat([1, 2])["median"], int)

    def test_undefined_values_are_skipped_not_zero(self):
        self.assertEqual(r.stat([None, 5, None]), {"median": 5, "min": 5, "max": 5, "n_defined": 1})
        self.assertEqual(r.stat([None, None])["median"], None)

    def test_format(self):
        s = {"median": 300, "min": 100, "max": 500, "n_defined": 5}
        self.assertEqual(r.fmt_stat(s, 5), "300 [100-500]")
        self.assertEqual(r.fmt_stat({**s, "n_defined": 4}, 5), "300 [100-500] (4/5 defined)")
        self.assertEqual(r.fmt_stat({"median": None, "min": None, "max": None, "n_defined": 0}, 5, money=True),
                         "unpriced")
        self.assertEqual(r.fmt_stat({"median": 1_000_000, "min": 0, "max": 2_000_000, "n_defined": 5}, 5,
                                    money=True), "$0.000001 [$0.000000-$0.000002]")


# ============================================================================ orchestration

class RunAllTests(Case):
    def test_five_runs_per_arm_scored_median_with_range(self):
        rep = self.fx.run(FakeExecutors())
        self.assertEqual(set(rep["arms"]), {"A", "B", "C"})
        for label, arm in rep["arms"].items():
            self.assertEqual((arm["runs_complete"], arm["complete"]), (5, True), label)
            score = json.loads((self.fx.out / label / "score.json").read_text())
            self.assertEqual(score["n_runs"], 5)
            self.assertFalse(score["single_run"])
        # Model arms got the abstain case right in 3 of 5 runs: median 1.0, range 0.0-1.0.
        acc = rep["arms"]["B"]["headline"]["exact_link"]["accuracy"]
        self.assertEqual((acc["median"], acc["min"], acc["max"]), (1.0, 0.0, 1.0))
        self.assertEqual(rep["arms"]["A"]["headline"]["exact_link"]["accuracy"]["median"], 1.0)
        tok = rep["arms"]["C"]["efficiency"]["total_tokens"]
        self.assertEqual((tok["median"], tok["min"], tok["max"]), (310, 110, 510))
        self.assertTrue(rep["arms"]["A"]["predictions_identical_across_runs"])
        self.assertFalse(rep["arms"]["B"]["predictions_identical_across_runs"])

    def test_per_run_cost_and_token_totals_are_written(self):
        self.fx.run(FakeExecutors(), prices={"gpt-6-luna": object()})
        rec = json.loads((self.fx.out / "B" / "run-2" / "run.json").read_text())
        self.assertEqual((rec["status"], rec["prompt_tokens"], rec["total_tokens"]), ("complete", 300, 310))
        self.assertEqual(rec["cost_pico_usd"], (600 + 80) * 1_000_000)
        self.assertEqual(rec["cost_usd_display"], "$0.000680")
        self.assertEqual(len(rec["predictions_sha256"]), 64)
        a = json.loads((self.fx.out / "A" / "run-1" / "run.json").read_text())
        self.assertEqual(a["cost_pico_usd"], 0)  # no model call at all

    def test_an_unpriced_model_reports_no_cost_rather_than_zero(self):
        self.fx.run(FakeExecutors())
        rec = json.loads((self.fx.out / "B" / "run-2" / "run.json").read_text())
        self.assertFalse(rec["priced"])
        self.assertIsNone(rec["cost_pico_usd"])  # no price given: unpriced, never 0
        self.assertEqual(rec["cost_usd_display"], "unpriced")

    def test_report_leads_with_the_abstain_slice_and_shows_every_metric(self):
        self.fx.run(FakeExecutors())
        md = (self.fx.out / "report.md").read_text()
        self.assertLess(md.index("Headline: the abstain slice"), md.index("Description: all payments"))
        self.assertIn("| exact_link.accuracy | 1.000 [1.000-1.000] | 1.000 [0.000-1.000]", md)
        self.assertIn("classification.per_class.duplicate.support", md)
        self.assertIn("| total_tokens | 0 [0-0] | 310 [110-510]", md)
        self.assertIn("| cost_pico_usd | $0.000000 [$0.000000-$0.000000] | unpriced", md)
        rep = json.loads((self.fx.out / "report.json").read_text())
        self.assertIn("abstain slice", rep["headline_note"])

    def test_a_single_run_is_never_reported(self):
        with self.assertRaises(r.RunnerError):
            self.fx.run(FakeExecutors(), n=1)
        self.assertEqual(r.main(["--runs", "1", "--data-dir", str(self.fx.data), "--out-dir", str(self.fx.out),
                                 "--mock"]), 2)

    def test_cli_defaults_to_the_decisions_request_settings(self):
        # DECISIONS 2.1: no temperature, reasoning_effort "none", for B and C alike.
        seen = {}
        def fake_run_all(arms, runs, out_dir, truth, ctx):
            seen["ctx"] = ctx
            return {"arms": {}}
        with mock.patch.object(r, "run_all", fake_run_all), mock.patch.object(r, "render_markdown", lambda rep: ""), \
             redirect_stdout(io.StringIO()), \
             redirect_stderr(io.StringIO()):
            r.main(["--data-dir", str(self.fx.data), "--out-dir", str(self.fx.out), "--mock"])
        self.assertIsNone(seen["ctx"].temperature)
        self.assertEqual(seen["ctx"].reasoning_effort, "none")

    def test_live_clients_get_per_approach_timeouts(self):
        import openai
        from agent import approach_b as b, approach_c as c
        made = []
        class Fake:
            def __init__(self, **kw):
                made.append(kw.get("timeout"))
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "test-not-a-key"}), mock.patch.object(openai, "OpenAI", Fake):
            make = r._client_factory(mock=False)
            make("b"), make("c")
        self.assertEqual(made, [b.CLIENT_TIMEOUT_S, c.C_CLIENT_TIMEOUT_S])
        self.assertGreaterEqual(c.C_CLIENT_TIMEOUT_S, 600)  # one call writes all 120 rows

    def test_b_and_c_executors_pass_reasoning_effort_through(self):
        from agent import approach_b as b, approach_c as c
        import tools.run as tr
        ctx = self.fx.ctx()
        ctx.reasoning_effort = "none"
        got = {}
        class Out:
            rows = []
            summary = {}
        def fake_close_b(*a, **kw):
            got["b"] = kw.get("reasoning_effort")
            got["b_progress"] = callable(kw.get("progress"))
            return Out()
        def fake_run_once(*a, **kw):
            got["c"] = kw.get("reasoning_effort")
            return Out()
        arm_b = next(a for a in r.ARMS if a.kind == "b")
        arm_c = next(a for a in r.ARMS if a.kind == "c")
        with mock.patch.object(b, "close_b", fake_close_b), mock.patch.object(b, "write_outputs", lambda *a: None), \
             mock.patch.object(c, "run_once", fake_run_once), mock.patch.object(c, "write_outputs", lambda *a: None), \
             mock.patch.object(tr, "load_outgoing", lambda *a: []), mock.patch.object(tr, "load_registry", lambda *a: None):
            (self.fx.out / "b").mkdir(parents=True)
            (self.fx.out / "c").mkdir(parents=True)
            r._exec_b(arm_b, 1, self.fx.out / "b", ctx)
            r._exec_c(arm_c, 1, self.fx.out / "c", ctx)
        self.assertEqual(got, {"b": "none", "c": "none", "b_progress": True})

    def test_finished_runs_are_reused_and_a_failure_stops_the_arm(self):
        fake = FakeExecutors(fail_on=("C", 3))
        rep = self.fx.run(fake)
        self.assertEqual(rep["arms"]["C"]["runs_complete"], 2)
        self.assertFalse(rep["arms"]["C"]["complete"])
        self.assertEqual(rep["arms"]["C"]["failures"][0]["error"], "RuntimeError")
        self.assertNotIn(("C", 4), fake.calls)  # no more spend on a failing arm
        self.assertIn("INCOMPLETE", (self.fx.out / "report.md").read_text())

        fake2 = FakeExecutors()
        rep = self.fx.run(fake2)
        self.assertEqual(sorted(fake2.calls), [("C", 3), ("C", 4), ("C", 5)])  # only what was not finished
        self.assertTrue(rep["arms"]["C"]["complete"])

    def test_changed_inputs_are_refused(self):
        self.fx.run(FakeExecutors(), arms=r.ARMS[:1])
        (self.fx.data / "transfers.json").write_text("[{}]")
        with self.assertRaises(r.RunnerError):
            self.fx.run(FakeExecutors(), arms=r.ARMS[:1])

    def test_fingerprint_covers_inputs_but_not_truth(self):
        before = r.inputs_fingerprint(self.fx.data)
        (self.fx.data / "truth.json").write_text("[]")
        self.assertEqual(r.inputs_fingerprint(self.fx.data), before)
        (self.fx.data / "invoices" / "INV-1.pdf").write_bytes(b"%PDF changed")
        self.assertNotEqual(r.inputs_fingerprint(self.fx.data), before)


# ============================================================================ boundaries

class BoundaryTests(unittest.TestCase):
    SRC = ROOT / "eval" / "runner.py"

    def test_never_imports_the_generator_or_reads_truth_itself(self):
        tree = ast.parse(self.SRC.read_text())
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported |= {node.module or ""} | {f"{node.module}.{a.name}" for a in node.names}
        self.assertFalse({n for n in imported if "generate" in n})
        src = self.SRC.read_text()
        for banned in ("load_truth", "score_run(", "invoices.json", "OPENAI_API_KEY", ".env\"", "time.time(",
                       "uuid4", "import random"):
            self.assertNotIn(banned, src)

    def test_no_float_money(self):
        for node in ast.walk(ast.parse(self.SRC.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, float):
                self.fail(f"float literal at line {node.lineno}")
            if isinstance(node, ast.Call) and getattr(node.func, "id", None) == "float":
                self.fail(f"float() at line {node.lineno}")


# ============================================================================ end to end, offline

@unittest.skipUnless(HAVE_DATA, "data/out not generated (set CLOSE_DATA_DIR)")
class MockEndToEndTests(unittest.TestCase):
    def test_full_mock_pass_produces_the_report(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d) / "eval"
            with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                code = r.main(["--mock", "--data-dir", str(DATA), "--out-dir", str(out),
                               "--price", "gpt-6-luna=1,1"])
            self.assertEqual(code, 0)
            rep = json.loads((out / "report.json").read_text())
            self.assertTrue(rep["mock"])
            for label in ("A", "B", "C"):
                self.assertEqual(rep["arms"][label]["runs_complete"], 5, label)
                self.assertTrue(rep["arms"][label]["predictions_identical_across_runs"], label)  # offline: determinism
                self.assertEqual(len(list((out / label).glob("run-*/predictions.jsonl"))), 5)
            self.assertIn("MOCK RUN", (out / "report.md").read_text())
            c_prompt = (out / "C" / "run-1" / "prompt.json").read_text()
            self.assertIn("<<<INVOICE INV-0001.pdf>>>", c_prompt)


if __name__ == "__main__":
    unittest.main()
