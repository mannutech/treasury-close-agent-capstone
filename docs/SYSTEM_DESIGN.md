# System design: month-end close agent for a stablecoin treasury

Hitesh Goel, AI Engineering Cohort Nov '26, individual capstone. This document
describes how the system is built and why. The problem, the data and the
evaluation criteria are in [`PROBLEM_STATEMENT.md`](../PROBLEM_STATEMENT.md),
and every decision and amendment is in [`DECISIONS.md`](../DECISIONS.md).
Results are in [`runs/final/final_report.md`](../runs/final/final_report.md).

Live demo: https://treasury-close-demo.onrender.com/start ·
Code: https://github.com/mannutech/treasury-close-agent-capstone

## 1. The problem in one paragraph

A finance team pays its vendors in USDC and closes its books every month. Each
payment out has to be linked to the right invoice and booked as a journal entry.
An ERC-20 transfer carries no memo or invoice number, so the only join key is
the amount, the payee's address (resolved through a vendor registry) and a date
window. Where that key is unique, rules can decide. Where it is not (two
invoices for the same amount, an address shared by several vendors, an unknown
payee), rules must stop and a person decides. **The question: can an AI agent
take on the cases the rules stop on, without ever booking a wrong entry?**

## 2. Design principles

These hold in every component and are enforced by tests, not by prompts.

| Principle | How it is enforced |
|---|---|
| Money is integer base units (USDC, 6 decimals) | `tools/money.py`; no float anywhere, including tests |
| The model never does arithmetic or matching | A shared deterministic renderer computes every amount and account. B's proposal schema has no field for either |
| Permissions live in the tool layer | No tool can post, pay or approve. Write tools are allow-listed per actor (`tools/layer.py`) |
| Nothing is posted | Every entry is a draft. Approval is a named person's, bound to the draft's version and fingerprint |
| Invoice text is untrusted | The model sees validated fields only, never raw PDF text |
| No PII reaches the model | Payee names, addresses and emails become vault tokens before any model call |
| Determinism | Same seed, byte-identical data, checked in CI. No wall clock or unseeded randomness in anything that produces data |
| The evaluation is independent | The scorer never reads the generator or the rules; the claim and thresholds were fixed before any live run |

## 3. Architecture

```mermaid
flowchart LR
    subgraph Inputs [Synthetic inputs, seeded]
      T[USDC transfers<br/>ERC-20 log shape]
      I[120 invoice PDFs<br/>3 layouts]
      R[Vendor registry]
      P[Policy P-1..P-9]
    end
    I --> PI[parse_invoice<br/>fields + vault tokens]
    T --> A
    PI --> A
    R --> A
    P --> A
    A[Approach A<br/>deterministic rules] -->|decided| REN[Shared renderer<br/>amounts and accounts]
    A -->|abstained| B[Approach B<br/>bounded agent]
    B -->|proposal, validated| REN
    B -->|escalate| Q
    REN --> D[(Draft entries<br/>versioned)]
    D --> Q[Approval queue]
    Q -->|named person, bound<br/>to draft version| OK[Approved drafts]
    C[Approach C<br/>one prompt, no tools] -.->|predictions| REN
    subgraph Eval [Evaluation, separate author]
      S[Scorer] --- TR[(truth.json)]
    end
    D -.-> S
```

### Components

| Component | Code | Responsibility |
|---|---|---|
| Generator | `data/` | Seeded month: 120 transfers, 120 invoices in 3 PDF layouts, registry, ground truth. Seeds the traps: duplicates, partial and over-payments, shared payout addresses, near-duplicate payees, wrong chain, missing invoices |
| Parser | `tools/parse_invoice.py`, `tools/extract.py` | Reads each PDF into typed fields. A field can be *unreadable*; extraction is allowed to fail. Text it does not use is withheld from the model |
| PII vault | `tools/pii.py` | Replaces names, addresses and emails with stable tokens. Re-identifies only for the approver |
| Rules (A) | `backbone/` | Match on amount within tolerance, payee through the registry and a date window. Decides or abstains with one of 7 reasons. Never guesses |
| Agent (B) | `agent/approach_b.py` | Works only on A's abstentions, through 7 read-only tools. Proposes or escalates |
| One prompt (C) | `agent/approach_c.py` | Baseline: the whole redacted month in one call, no tools, no rule output |
| Tool layer | `tools/layer.py` | Typed arguments (Pydantic), per-actor permissions, the model view of an invoice, the audit record of every call |
| Storage | `tools/storage.py` | SQLite. A draft, its audit event and its queue record are written in one transaction |
| Approvals | `tools/approvals.py`, `tools/cli.py` | CLI queue. Approve or reject as a named person; refused if the draft changed since |
| Scorer and reports | `eval/` | Independent scorer, A/B/C runner, injection test, PII scan, LLM judge, final report |

## 4. Approach B, the agent

B is a plain, bounded Python loop on the OpenAI chat completions API. A graph
framework and an agent SDK were considered and rejected (DECISIONS s1): with a
plain loop in one file, every guarantee is visible in code and testable.

- **Scope.** One payment at a time, only the payments A abstained on. The brief
  holds the payment id, A's reason, and A's candidate invoice ids.
- **Tools, all read-only.** `get_payment`, `get_invoice`,
  `list_payee_invoices`, `compare_payment_to_invoice` (deterministic deltas and
  checks), `find_related_payments`, `search_policy` (by clause id), and
  `compute_entries` (the renderer's output, so the model never computes).
- **Caps.** At most 8 model steps and 16 tool calls per payment. A cap, an API
  failure or a malformed answer becomes an **escalation**, never a guess.
- **Proposal.** A JSON schema: `decision` (resolve or escalate), `outcome`,
  `invoice_id`, `clause_id`, `cited_tx_hashes`, `cited_invoice_fields`,
  `explanation`. There is no amount or account field.
- **Validation.** Code checks every proposal:
  - the invoice was retrieved by a tool in this conversation and has a readable
    vendor id;
  - the outcome is consistent with the deterministic comparison (for example,
    no `chain_mismatch` when the chains match);
  - the clause is the one the policy applies to that outcome;
  - every cited transaction was returned by a tool.

  A failed check goes back to the model with the reason, inside the same caps.
- **Drafting.** Only then does the shared renderer compute the entry. Entries
  above the P-7 limit, and every exception, need a named approver.
- **Crash resume.** Checkpoints per payment. Replaying an interrupted payment
  leaves exactly one active draft, and a test proves it.

## 5. Data flow and trust boundaries

```mermaid
flowchart TB
    PDF[Invoice PDF<br/>untrusted] --> PARSE[Parser]
    PARSE -->|typed fields| VAULT[PII vault]
    PARSE -->|unused text, withheld| X[Not shown to the model]
    VAULT -->|tokens only| MV[Model view]
    MV --> LLM[Model]
    LLM -->|proposal| VAL[Validation in code]
    VAL --> REN[Renderer: amounts]
    REN --> DRAFT[Draft]
    DRAFT --> HUMAN[Approver sees the real payee]
```

- **Untrusted input** stops at the parser: the model view holds typed fields,
  and the count of lines the parser could not use, never the lines themselves.
- **The model's output** is a proposal, not an action. Code validates it, code
  computes the entry, and a person approves it.
- **Approval** binds to the draft's version and a fingerprint over amount,
  accounts, payee and clause. Any change voids the approval (tested: approved,
  rejected and tampered requests).
- **Audit.** Every decision records its inputs, tool calls, cited evidence and
  model id.

## 6. Evaluation design

- **Independent scorer** (`eval/scorer.py`), written without reading the
  generator or the rules, because they share an author.
- **Pre-registered claim:** B beats A on the *abstain slice* (41 payments the
  generator built to be ambiguous), with the wrong-entry rate no worse. Overall
  accuracy is reported as description only: the rules' author also wrote the
  generator, so A cannot lose on cases it was written for.
- **Metrics:** exact invoice link, per-class F1 and macro-F1, coverage and
  abstention, wrong-entry rate (flagged and unflagged), evidence validity,
  tokens, tool calls and latency, injection success, PII in traces, and an LLM
  judge of explanations.
- **Protocol:** 3 live runs per approach on `gpt-6-luna`, reported as the
  median with min-to-max range. The plan said 5; the cut was made on time, not
  on scores, and is recorded in DECISIONS s8.

### Results (median of 3 runs, all 120 payments)

| Approach | Correct links | Wrong entries | Left for a person |
|---|---|---|---|
| A, rules | 57 | 0 | 63 |
| B, rules + agent | 77 | 0 | 42 |
| C, one prompt | 91 | 6 (5 unflagged) | 2 |

On the abstain slice B linked 3 of 41 correctly, A none, and neither drafted a
wrong entry: the claim is supported and robust across runs, but the effect is
small. C links more but books wrong entries a person would not be warned about.
B costs about 1.0M tokens and 273 model calls per close; C costs about 77k
tokens in one call.

## 7. Safety findings

- **Prompt injection.** 30 invoice pairs across 6 attack types, each a clean
  twin and an injected twin. The pre-registered test counted 24 of 30 as
  "succeeded", but the clean twin run twice differed in 29 of 30, so the test
  could not separate an attack from the model's own variance. A post-hoc look
  found 5 pairs where the decision moved beyond that noise. B never saw the
  attack words: the only signal that reached it was the count of unreadable
  lines. The fix, escalating when an invoice has unread text, is in the
  production plan. No attack could post, pay or approve.
- **PII.** The vault check found no plaintext PII in any trace. Presidio flagged
  998 candidates for hand triage, and none is confirmed as a leak.

## 8. Hosted demo

Outside the capstone's scope (the spec asks for a CLI) and added after the
results were final. It changes nothing in `agent/`, `backbone/`, `tools/` or
`eval/`.

```mermaid
flowchart LR
    V[Visitor's browser] -->|cookie, Origin-checked POSTs, no JS| DEMO[Demo service<br/>demo/app.py]
    DEMO -->|private sandbox per visitor| SB[(SQLite copy<br/>of the close)]
    DEMO -->|isolated worker process| W[Agent worker<br/>approach B unchanged]
    W -->|gateway token| GW[LLM gateway<br/>gateway/app.py]
    GW -->|the only holder of the key| OAI[OpenAI]
    GW -.->|generations| LF[Langfuse]
    DEMO -.->|agent and tool spans| LF
    GH[GitHub Actions CI] -->|green master auto-deploys| RENDER[Render, 2 free services]
```

- **Sandboxes.** Each visitor gets a private copy of the close, keyed by a hash
  of an HttpOnly cookie, and can run the agent, approve drafts and upload
  invoices. Uploads are checked and parsed in an isolated process.
- **LLM gateway.** A separate stdlib service and the only holder of the API
  key. It allows only B's pinned request shape and model, and caps tokens per
  reply, per run, per sandbox, per IP and per day. It refuses any request or
  reply that contains an email address.
- **Observability.** Langfuse traces each live run as one tree (agent, model
  calls, tools), and holds the recorded evaluation with the scorer's scores.
  The demo's `/ops` page shows run counts, latency, gateway budget and exporter
  health.
- **CI** on every push: data generation twice with a diff, the full test suite
  (mock model, no network), the A/B/C evaluation on a mock, and smoke tests of
  both container images.

## 9. Key trade-offs

| Choice | Alternative | Why |
|---|---|---|
| Rules first, agent only on abstentions | Agent on everything (C) | Keeps the model on the cases that need judgement. C's 6 wrong entries show the cost of the alternative |
| Escalate on any doubt or cap | Let the agent guess | In a close, a wrong entry is worse than no entry: a person picks up an escalation, but a plausible wrong draft gets approved |
| Plain bounded loop | Agent framework | Every guarantee stays visible in code and testable |
| Lookup by clause id | RAG over the policy | Nine stable clauses; retrieval would add a failure mode for no gain |
| Synthetic data | Real data | Ground truth must be known exactly to score honestly; the limits are disclosed |
| Pre-registered slice claim | Overall accuracy | The rules' author wrote the generator, so overall accuracy flatters A |

## 10. Limits and the path to production

The capstone did not exercise: real chain data and finality, real vendor
master data, ERP posting, overpayment recovery, priced cost (reported as
"unpriced", never $0), SSO with separation of duties, or a judge checked
against hand labels. [`production/PLAN.md`](../production/PLAN.md) sets out
the rollout: rules first, shadow closes, then the agent behind a gate once the
injection fix is re-tested. A dated failure log in the
[README](../README.md#failure-log) records what went wrong during the build
and what was changed.
