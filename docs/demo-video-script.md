# Demo video script (about 3 minutes)

Record the screen and your voice with QuickTime (File > New Screen Recording,
choose your microphone in Options) or Loom. Use Chrome at full width, zoomed to
110 to 125%.

**Before recording:**
- Open https://treasury-close-llm-gateway.onrender.com/healthz and
  https://treasury-close-demo.onrender.com/start a few minutes early, so both
  free services are awake. The gateway should show `"enabled": true`.
- Open a fresh sandbox once, so the agent buttons are ready.
- Have Langfuse (jp.cloud.langfuse.com, traces tab) open in a second tab.

Times are targets. Say the lines in your own words.

---

**0:00 to 0:25. The problem** (page: `/start`, top)

> "Companies that pay vendors in stablecoins still close their books by hand.
> Every USDC payment has to be matched to an invoice and booked. A blockchain
> transfer carries no invoice number, so matching is genuinely ambiguous. My
> question: can an AI agent take on the cases simple rules give up on, without
> ever booking a wrong entry?"

**0:25 to 0:50. Three approaches and the answer** (scroll to the chart)

> "I compared three approaches on the same synthetic month of 120 payments.
> A is rules only. B is the rules plus a bounded agent that only looks at what
> the rules gave up on. C is one big prompt. Over three live runs, B linked 20
> more payments than the rules with zero wrong entries. C linked more, but
> drafted 6 wrong entries, 5 of them with nothing to warn a person."

**0:50 to 1:05. Open a sandbox** (click "Open my sandbox")

> "Each visitor gets a private copy of the month. The rules have already
> drafted 57 entries and sent 63 payments to a person, each with a reason."

**1:05 to 1:50. The agent resolves one** (Agent page, "Usually resolved", Run)

> "Here the rules stopped because an invoice field was unreadable. The agent
> works through read-only tools: it fetches the payment and the vendor's
> invoices, and compares them. The comparison is deterministic code; the model
> never does arithmetic." *(Let the trace fill in, then scroll to the end.)*
> "It proposes INV-0037, code validates the proposal and computes the entry,
> and the draft waits for a person."

**1:50 to 2:15. The agent escalates one** (back to Agent, "Should escalate", Run; or show a run you made earlier)

> "Here two invoices are identical in every field that matters. The agent says
> so and hands it to a person. Escalating on doubt is why B made no wrong
> entries."

**2:15 to 2:35. A person approves** (Approvals)

> "Nothing is posted. A named person approves, the payee's real name appears
> only now, and the approval is bound to this exact draft version: change the
> draft and the approval is void."

**2:35 to 2:50. Production readiness** (Langfuse tab, then `/ops`)

> "Every run is traced in Langfuse: the agent, each model call, each tool call,
> tokens and latency. The model sits behind my own gateway, which holds the key
> and caps spend per run, per visitor and per day. CI reruns the tests and a
> mock evaluation on every push."

**2:50 to 3:00. What's honest about it** (`/capstone`, scroll to "What was left out")

> "The data is synthetic, cost is unpriced, and the injection test showed a
> weakness I document with a fix. Everything, including a dated failure log, is
> in the repo. Thanks."

---

**If a live run behaves differently:** the model is not deterministic. Say so;
the trace shows exactly why, which is itself the point. If the gateway is
asleep, the first run waits up to a minute; start it before you reach that
section.
