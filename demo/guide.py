"""The reviewer's guide: plain-language pages and notes layered over the demo.

``start_html`` (the landing page), ``capstone_html`` (/capstone: the problem,
the result, what was covered and what was left, how to verify), ``tour_html``
(the sandbox home), the picked cases on the agent page, and a "what this
shows" note after each run. Figures are the recorded medians of the 3 live
runs per approach (runs/final/final_report.md); nothing here is computed live.
"""

from __future__ import annotations

import html

e = html.escape

REPO = "https://github.com/mannutech/treasury-close-agent-capstone"
CI = REPO + "/actions/workflows/ci.yml"

# Why the rules sent a payment to a person, in plain words.
REASONS = {
    "multiple_invoice_candidates": "two or more invoices fit equally well",
    "shared_payout_address": "several vendors use this payout address",
    "multiple_open_invoices": "the vendor has several open invoices",
    "invoice_unreadable_for_payee": "the payee's invoice had an unreadable field",
    "payee_not_in_registry": "the payee is not in the vendor registry",
    "near_duplicate_payee": "two vendors have near-identical names",
    "competing_payments_for_open_invoice": "several payments compete for one invoice",
    "repeat_payment_outside_duplicate_window": "a repeat payment, outside the duplicate window",
    "agent_escalation": "the agent escalated it",
}

# Cases from the template close, chosen from the recorded live runs.
PICKS = {
    "0x23f24729a81183f93e18026c985febaa3212ed8e46c33a8b7a5df20599fe5124:0": (
        "Usually resolved",
        "The rules stopped because one field on the payee's invoice was unreadable. In all 3 recorded runs the "
        "agent read the evidence and matched it to INV-0037 (8,463.00 USDC, exact amount, same address and chain). "
        "Watch it call the tools, then find its draft in Approvals marked agent:B."),
    "0x029e8e5ccba1874d1b245376f291eaefa5c04b9064815155a0232751a50edf32:0": (
        "Should escalate",
        "Two invoices (INV-0006 and INV-0013) are for the same 2,477.00 USDC, to the same address, in the same "
        "window: nothing in the evidence separates them. It went to a person in all 3 recorded runs: twice the "
        "agent escalated on its own, once it hit its tool-call cap. Guessing here is how wrong entries happen."),
}

# Recorded medians over 3 live runs, all 120 payments (final report, section 2).
RESULTS = [  # approach, what it is, correct links, wrong entries, left for a person
    ("A", "Rules only", 57, 0, 63),
    ("B", "Rules, then a bounded agent on what the rules left", 77, 0, 42),
    ("C", "One big prompt, no rules", 91, 6, 2),
]


def reason(code: str) -> str:
    return REASONS.get(code, code.replace("_", " "))


def chart_svg() -> str:
    """Correct links and wrong entries per approach, as inline SVG (no script, CSP-safe)."""
    w, left, bar_h, gap, scale = 640, 150, 18, 46, 3.6  # 120 payments -> 432 px
    rows = []
    for i, (arm, _, ok, wrong, _) in enumerate(RESULTS):
        y = 30 + i * gap
        rows.append(
            f"<text x='{left - 10}' y='{y + 13}' text-anchor='end' font-size='13'>Approach {arm}</text>"
            f"<rect x='{left}' y='{y}' width='{ok * scale:.0f}' height='{bar_h}' fill='#3b6fd8'/>"
            f"<text x='{left + ok * scale + 6:.0f}' y='{y + 13}' font-size='12'>{ok} correct</text>"
            f"<rect x='{left}' y='{y + bar_h + 2}' width='{max(wrong * scale, 1.5):.1f}' height='8' "
            f"fill='{'#c62828' if wrong else '#bbb'}'/>"
            f"<text x='{left + max(wrong * scale, 1.5) + 6:.0f}' y='{y + bar_h + 10}' font-size='11' "
            f"fill='{'#c62828' if wrong else '#666'}'>{wrong} wrong entries</text>")
    return (f"<svg viewBox='0 0 {w} 175' width='100%' style='max-width:{w}px' role='img' "
            f"aria-label='Correct links and wrong journal entries out of 120 payments, per approach'>"
            f"<text x='{left}' y='16' font-size='12' fill='#555'>out of 120 payments (median of 3 live runs)</text>"
            + "".join(rows) + "</svg>")


def results_table() -> str:
    rows = "".join(
        f"<tr><td><b>{arm}</b></td><td>{e(what)}</td><td class=num>{ok}</td>"
        f"<td class='num {'bad' if wrong else 'ok'}'>{wrong}</td><td class=num>{left}</td></tr>"
        for arm, what, ok, wrong, left in RESULTS)
    return ("<table><tr><th></th><th>approach</th><th>correct links</th><th>wrong entries</th>"
            "<th>left for a person</th></tr>" + rows + "</table>")


ONE_LINE = ("The agent (B) linked 20 more payments than the rules alone, with <b>zero wrong entries</b>. "
            "One big prompt (C) linked more, but drafted <b>6 wrong entries</b>, 5 of them with nothing "
            "flagging them for a person.")


def start_html(notice: str = "") -> str:
    return f"""{notice}
<div class=hero>
<p class=lead>A capstone project: an AI-assisted <b>month-end close</b> for a company that pays its vendors
in USDC. Each payment out has to be matched to the right vendor invoice and booked as a journal entry. The
question was whether an AI agent can take on the cases simple rules give up on, <b>without ever booking a
wrong entry</b>.</p>
<p>Everything is synthetic: 120 payments and 120 invoice PDFs, generated from a fixed seed. Nothing is
posted or paid. Every entry is a draft that a named person approves.</p>
</div>
<h2>Three approaches, compared on the same month</h2>
<div class=cards>
<div class=card><b>A. Rules</b><br>Deterministic matching. Decides the clear cases and hands everything
ambiguous to a person.</div>
<div class=card><b>B. Rules + agent</b><br>A bounded AI agent takes only the cases the rules gave up on. It
uses read-only tools, never does arithmetic, and can only draft or escalate.</div>
<div class=card><b>C. One prompt</b><br>The baseline: the whole month in a single model call, no rules and
no tools.</div>
</div>
<h2>The result</h2>
<p>{ONE_LINE}</p>
{chart_svg()}
<p><a href="/capstone">The capstone at a glance</a>: what was built, what was measured, what was left out,
and how to check each claim.</p>
<h2>Try it yourself (about 5 minutes)</h2>
<ol class=tour>
<li><b>Open a sandbox.</b> You get a private copy of the month, already closed by the rules.</li>
<li><b>Look at what the rules left.</b> 63 payments went to a person, each with a reason.</li>
<li><b>Run the agent on two picked cases:</b> one it usually resolves, one it should escalate. Every model
call and tool call is shown.</li>
<li><b>Approve or reject</b> its draft as a named person. Approval is bound to that exact draft.</li>
<li><b>Optional:</b> upload an invoice with a prompt-injection attack hidden in it, and see what the parser
keeps away from the agent.</li>
</ol>
<form method=post action="/sandbox"><input type=hidden name=mode value=full>
<button class=primary>Open my sandbox</button> <span class=mono>with all 120 invoices</span></form>
<form method=post action="/sandbox"><input type=hidden name=mode value=empty>
<button>Open an empty sandbox</button> <span class=mono>payments only: upload the invoices yourself, from
the sample pack or your own PDFs</span></form>
<p class=small>Your sandbox is private and is deleted after two hours idle, or when this free server
sleeps. The first visit can take 30 seconds to wake it. Or read the full
<a href="/results">evaluation results</a>.</p>"""


COVERED = [
    ("Synthetic month", "Seeded generator: 120 USDC payments, 120 invoice PDFs in 3 layouts, with the traps "
     "real closes have (duplicates, partial and over-payments, shared addresses, wrong chain). Same seed, "
     "byte-identical output, checked in CI."),
    ("Approach A, rules", "Matching, policy P-1 to P-9, journal entries in integer base units, an audit log, "
     "and an approval queue."),
    ("Approach B, the agent", "Bounded loop (8 steps, 16 tool calls), read-only tools, every proposal validated "
     "by code, escalation on doubt."),
    ("Approach C, one prompt", "The single-call baseline, with a hard token cap."),
    ("An independent scorer", "Written without seeing the generator or the rules; the claim and the thresholds "
     "were fixed before any live run."),
    ("Live evaluation", "3 runs per approach on the live model, reported as medians with ranges."),
    ("Safety", "30 prompt-injection invoice pairs; PII kept out of the model by vault tokens, checked by a vault "
     "scan and Presidio; an LLM judge of the explanations."),
    ("Controls", "No tool can post, pay or approve. Approval is a named person's, bound to the draft version."),
    ("Engineering", "Unit and integration tests on every push, with a mock model and no network. Tests were "
     "checked by breaking the code on purpose. A dated failure log of what went wrong."),
    ("Hosted demo", "Private sandboxes, live agent runs through an LLM gateway that holds the key and enforces "
     "budgets, invoice uploads, Langfuse traces, and an ops page."),
]

LEFT = [
    ("Real data", "No real chain reader, vendor master data, OCR noise or multi-chain finality."),
    ("Posting", "Nothing goes to an ERP; the close stops at approved drafts. Recovery of overpayments is not "
     "modelled."),
    ("Cost", "Spend was capped in tokens but never priced: the report says 'unpriced', not $0."),
    ("Statistics", "3 runs per approach instead of the planned 5, decided on time, not on scores. The headline "
     "effect on the hardest slice is small (3 of 41)."),
    ("Judge check", "The LLM judge was never compared with hand labels."),
    ("Injection", "The pre-registered test could not separate attacks from the model's own randomness. A "
     "post-hoc look found 5 of 30 pairs where an attack moved a decision. The fix (escalate on unread invoice "
     "text) is in the production plan, not built."),
    ("Access", "Approvers type a name; there is no sign-in or separation of duties."),
]


def capstone_html(langfuse_url: str = "") -> str:
    def rows(items):
        return "".join(f"<tr><td><b>{e(k)}</b></td><td>{e(v)}</td></tr>" for k, v in items)
    lf = (f"<li><a href='{e(langfuse_url)}'>Langfuse</a>: a trace per live agent run (every model call and "
          f"tool call), and the recorded evaluation with its scores.</li>" if langfuse_url.startswith("https://")
          else "<li>Langfuse: every live agent run is traced (model calls, tools, tokens, latency). The "
          "project is private; ask the author for access.</li>")
    return f"""
<p class=lead>The question: can an AI agent take on the payments that simple rules give up on, during a
month-end close, <b>without ever booking a wrong entry</b>?</p>
<h2>The answer, in numbers</h2>
<p>{ONE_LINE}</p>
{chart_svg()}
{results_table()}
<details><summary>Why is "zero wrong entries" the bar, and what was the pre-registered claim?</summary>
<p>In a close, a wrong entry is worse than no entry: a person can pick up an escalated payment, but a
plausible wrong entry gets approved and booked. So the claim fixed before any live run was:
<b>B beats A on the hard slice</b> (41 payments the generator built to be ambiguous), <b>with no more wrong
entries</b>. Verdict: supported, in all 3 runs, but small. B linked 3 of the 41 correctly, A none, and
neither made a wrong entry. C linked more of them, and also drafted wrong ones.</p></details>
<details><summary>Cost and speed</summary>
<p>Per run of 120 payments: B used about 1.0M tokens over 273 model calls and 753 tool calls, at a median of
9 s per payment. C used about 77k tokens in one call of about 98 s. A uses no model.</p></details>
<h2>What was covered</h2>
<table>{rows(COVERED)}</table>
<h2>What was left out, on purpose or for lack of time</h2>
<table>{rows(LEFT)}</table>
<h2>How to check the claims</h2>
<ul>
<li><a href="/results">The full evaluation report</a> as recorded: every metric, with ranges over the runs.</li>
<li><a href="{CI}">CI</a>: on every push it regenerates the data twice and diffs it, runs every test, and
re-runs the A/B/C evaluation on a mock model.</li>
<li><a href="{REPO}">The repository</a>: the frozen problem statement, the decisions and amendments, the
production plan, and a dated failure log of what went wrong and what changed.</li>
{lf}
<li><a href="/ops">Ops</a>: live counts, run times, the gateway's budget and the telemetry exporter's health.</li>
</ul>"""


def tour_html(runs_left: int, configured: bool, picks_present: int) -> str:
    agent = (f"You have <b>{runs_left}</b> agent runs." if configured
             else "The live agent is not configured on this server, so step 3 shows the recorded results only.")
    return f"""<div class=tour-box><b>Guided tour</b>
<ol class=tour>
<li><b>Here:</b> the rules have closed the month. Look at the numbers below: most payments are drafted, and
the rest are exceptions for a person.</li>
<li><a href="/agent">Agent</a>: the exceptions, each with the reason the rules stopped. {agent}
{'Start with the <b>picked cases</b> at the top.' if picks_present else ''}</li>
<li><a href="/queue">Approvals</a>: drafts waiting for a named person. Approve or reject one; the payee's
name is revealed only then.</li>
<li><a href="/upload">Uploads</a>, optional: add an invoice from the sample pack, or one with a hidden
prompt-injection attack, and see what changes.</li>
<li><a href="/capstone">The capstone at a glance</a>: the results, what was covered and what was left out.</li>
</ol></div>"""


def picks_html(abstentions: list[dict], run_button) -> str:
    """The picked cases present in this sandbox, each with its run button or a link to its run."""
    present = {a["payment_id"]: a for a in abstentions}
    cards = []
    for pid, (label, why) in PICKS.items():
        if pid in present:
            cards.append(f"<div class=card><span class=tag>{e(label)}</span> <span class=mono>{e(pid[:14])}…</span>"
                         f"<p>{e(why)}</p>{run_button(present[pid])}</div>")
    if not cards:
        return ""
    return ("<h2>Start with these two</h2><p class=small>Picked from the recorded live runs. The model is not "
            "deterministic, so a live run can differ; the trace shows exactly why.</p><div class=cards>"
            + "".join(cards) + "</div>")


def takeaway_html(ev: dict) -> str:
    """After a run: what it shows."""
    if ev.get("status") != "done":
        return ""
    if ev.get("decision") == "escalate" or ev.get("draft") is None:
        msg = ("<b>What this shows:</b> when the evidence does not single out one answer, the agent escalates "
               "rather than guesses. That is why B made no wrong entries. The cost: those payments still need "
               "a person.")
    else:
        msg = ("<b>What this shows:</b> the agent did the reading. It gathered the evidence with read-only tools "
               "and proposed an outcome and an invoice. Code then checked the proposal and computed the entry; "
               "the model did no arithmetic. The draft cannot be booked until a named person approves it in "
               "<a href='/queue'>Approvals</a>.")
    return f"<div class=takeaway>{msg}</div>"
