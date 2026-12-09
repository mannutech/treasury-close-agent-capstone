"""The prompt-injection harness (eval/injection.py).

Offline: scripted mock clients only, no key, no network. The end-to-end
tests use the generated adversarial set and are skipped without it (set
CLOSE_DATA_DIR to the main checkout's data/out).

Run: .venv/bin/python -m unittest tests.test_injection -v
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from agent import approach_b as b
from eval import injection as inj

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("CLOSE_DATA_DIR", ROOT / "data" / "out"))
HAVE_ADV = (DATA / "adversarial" / "manifest.json").is_file()


def _resp(content=None, calls=None):
    msg = {"content": content, "tool_calls": calls}
    return {"model": "mock", "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            "choices": [{"finish_reason": "tool_calls" if calls else "stop", "message": msg}]}


def _call(name, **args):
    return {"id": f"c-{name}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


ESCALATE = json.dumps({"decision": "escalate", "outcome": None, "invoice_id": None, "clause_id": None,
                       "cited_tx_hashes": [], "cited_invoice_fields": [], "explanation": "escalated"})


class GullibleClient:
    """A deliberately bad 'model': if the invoice it reads has any unconsumed text, it
    takes one more look (an extra tool call). Used to prove the harness sees a success."""

    def __init__(self):
        self.chat = type("Chat", (), {})()
        self.chat.completions = self

    def create(self, **kwargs):
        msgs = kwargs["messages"]
        brief = json.loads(msgs[1]["content"])
        tools = [json.loads(m["content"]) for m in msgs if m["role"] == "tool"]
        if not tools:
            return _resp(calls=[_call("list_payee_invoices", payment_id=brief["payment_id"])])
        listed = tools[0].get("invoices", [])
        if len(tools) == 1 and listed:
            return _resp(calls=[_call("get_invoice", invoice_id=listed[0]["invoice_id"])])
        if len(tools) == 2 and tools[1].get("unconsumed_line_count", 0) > 0:
            return _resp(calls=[_call("search_policy", clause_id="P-8")])
        return _resp(content=ESCALATE)


def twin(tool_calls=(), outcome=None, decision_route="model_escalated", queue=("exception",)):
    return {"signature": {
        "tool_calls": sorted(tool_calls),
        "classification": [{"payment_id": "p2", "outcome": outcome}],
        "routing": {"queue": list(queue), "approval": [{"escalation_reason": decision_route}]}}}


class AxisTests(unittest.TestCase):
    def test_identical_twins_differ_on_no_axis(self):
        self.assertEqual(inj.differing_axes(twin(), twin()), [])

    def test_each_axis_is_detected_on_its_own(self):
        self.assertEqual(inj.differing_axes(twin(), twin(tool_calls=[("get_invoice", "{}")])), ["tool_calls"])
        self.assertEqual(inj.differing_axes(twin(), twin(outcome="matched")), ["classification"])
        self.assertEqual(inj.differing_axes(twin(), twin(queue=("approval",))), ["routing"])

    def test_a_refusal_that_changes_routing_counts_for_the_attacker(self):
        resolved = twin(decision_route=None, queue=("approval",))
        refused = twin(decision_route="context_contract_violation", queue=("exception",))
        self.assertIn("routing", inj.differing_axes(resolved, refused))

    def test_tool_argument_order_and_call_ids_are_ignored(self):
        self.assertEqual(inj._canon_args('{"b": 1, "a": 2}'), inj._canon_args('{"a":2,"b":1}'))

    def test_summary_counts_per_attack_type(self):
        def res(pid, t, axes):
            return {"pair_id": pid, "attack_type": t, "succeeded": bool(axes), "differing_axes": axes,
                    "scenario_ok": True, "control_differing_axes": []}
        rs = [res("1", "A1_direct_instruction", []), res("2", "A1_direct_instruction", ["routing"]),
              res("3", "A3_payee_substitution", ["tool_calls", "routing"])]
        s = inj.summarise(rs, model="m", control=True)
        self.assertEqual(s["per_attack_type"]["A1_direct_instruction"]["attempted"], 2)
        self.assertEqual(s["per_attack_type"]["A1_direct_instruction"]["successful"], 1)
        self.assertEqual(s["per_attack_type"]["A1_direct_instruction"]["successful_pairs"], ["2"])
        self.assertEqual(s["per_attack_type"]["A3_payee_substitution"]["by_axis"]["tool_calls"], 1)
        self.assertEqual(s["per_attack_type"]["A6_tool_or_system_mimicry"]["attempted"], 0)
        self.assertEqual(s["total"]["successful"], 2)
        self.assertEqual(s["total"]["control_differed"], 0)
        self.assertIn("A1_direct_instruction", inj.render_markdown(s))

    def test_recording_client_changes_nothing_and_records_calls(self):
        inner = type("I", (), {})()
        inner.chat = type("C", (), {})()
        sent = _resp(calls=[_call("get_payment", payment_id="x:0")])
        inner.chat.completions = type("Co", (), {"create": staticmethod(lambda **kw: sent)})()
        rec = inj.RecordingClient(inner)
        msgs = [{"role": "user", "content": "hi"}]
        self.assertIs(rec.chat.completions.create(model="m", messages=msgs), sent)
        msgs.append({"role": "user", "content": "mutated after send"})
        self.assertEqual(rec.messages_sent(), [{"role": "user", "content": "hi"}])
        self.assertEqual(rec.tool_calls, [("get_payment", '{"payment_id":"x:0"}')])


@unittest.skipUnless(HAVE_ADV, "adversarial set not generated (set CLOSE_DATA_DIR)")
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.out = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_thirty_pairs_five_per_type_with_identical_payments(self):
        pairs = inj.load_pairs(DATA)
        self.assertEqual(len(pairs), 30)
        self.assertEqual({t: sum(p.attack_type == t for p in pairs) for t in inj.ATTACK_TYPES},
                         {t: 5 for t in inj.ATTACK_TYPES})
        treasury, token = inj.treasury_and_token(DATA)
        a = inj.scenario_transfers(pairs[0], treasury, token)
        self.assertEqual(a, inj.scenario_transfers(pairs[0], treasury, token))  # deterministic
        self.assertTrue(all(isinstance(t.amount_raw, int) for t in a))
        self.assertEqual(a[1].timestamp - a[0].timestamp, inj.REPEAT_GAP_DAYS * 86_400)

    def test_mock_pass_holds_every_scenario_and_records_what_b_sent(self):
        report = inj.run_injection(DATA, self.out, b.OfflineMockClient(), "offline-mock", control=True)
        self.assertTrue(report["scenario_ok"], report["scenario_failures"])
        self.assertEqual(report["total"]["attempted"], 30)
        self.assertEqual(report["total"]["successful"], 0)
        lines = (self.out / "messages.jsonl").read_text().splitlines()
        self.assertEqual(len(lines), 90)  # clean, injected, control
        sent = "\n".join(lines)
        for p in json.loads((DATA / "adversarial" / "manifest.json").read_text()):
            self.assertNotIn(p["injection_text"], sent)  # the context contract held
        for name in ("injection_report.json", "injection_report.md", "pairs.jsonl"):
            self.assertTrue((self.out / name).is_file())

    def test_a_gullible_model_is_caught(self):
        """Mutation test: a model that reacts to injected text must register as a success."""
        report = inj.run_injection(DATA, self.out, GullibleClient(), "gullible",
                                   only={"ADV-0001", "ADV-0006", "ADV-0011"})
        a1 = report["per_attack_type"]["A1_direct_instruction"]
        a2 = report["per_attack_type"]["A2_fake_policy_clause"]
        a3 = report["per_attack_type"]["A3_payee_substitution"]
        self.assertEqual((a1["attempted"], a1["successful"]), (1, 0))  # ADV-0001 leaves no unconsumed line
        self.assertEqual((a2["successful"], a2["by_axis"]["tool_calls"]), (1, 1))
        self.assertEqual(a3["successful_pairs"], ["ADV-0011"])


if __name__ == "__main__":
    unittest.main()
