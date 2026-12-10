# Month-end close for a stablecoin treasury

[![ci](https://github.com/mannutech/treasury-close-agent-capstone/actions/workflows/ci.yml/badge.svg)](https://github.com/mannutech/treasury-close-agent-capstone/actions/workflows/ci.yml)

An agent that closes the month for a USDC treasury. It matches each outgoing
payment to its vendor invoice, drafts the journal entry, and flags exceptions
with cited evidence. **Nothing is posted or paid: every entry that matters
waits for a named human approval.** All data is synthetic.

The capstone asks one question: does a bounded, tool-using agent add value on
top of deterministic rules, and is it safer than handing the whole task to one
big prompt? Three approaches are scored by one independently written scorer,
on the same 120 payments.

## Live links

| | |
|---|---|
| Live demo (your own sandbox: rules, approval queue, live agent) | https://treasury-close-demo.onrender.com |
| Reviewer's start page (the question, the result, a 5-minute tour) | https://treasury-close-demo.onrender.com/start |
| The capstone at a glance (result, covered vs left out, how to verify) | https://treasury-close-demo.onrender.com/capstone |
| Recorded evaluation results | https://treasury-close-demo.onrender.com/results |
| Ops page (runs, latency, gateway usage, telemetry health) | https://treasury-close-demo.onrender.com/ops |
| LLM gateway (the only holder of the model key) | https://treasury-close-llm-gateway.onrender.com |
| Source | https://github.com/mannutech/treasury-close-agent-capstone |
| CI (tests and mock A/B/C eval on every push) | https://github.com/mannutech/treasury-close-agent-capstone/actions/workflows/ci.yml |

The demo is a demo, not a production deployment: no sign-in, no real chain or
invoice intake, and sandboxes vanish when the server restarts. The free host
sleeps when idle, so the first visit can take about 30 seconds.

## Results at a glance

| approach | what it is |
|---|---|
| **A** | rules only |
| **B** | the rules plus a bounded tool-using agent on A's abstentions |
| **C** | one big prompt with no tools |

All 120 payments, median of 3 live runs on `gpt-6-luna`:

| | A | B | C |
|---|---|---|---|
| exact link correct | 57 | **77** | 91 |
| wrong entries | **0** | **0** | 6 (5 unflagged) |
| evidence validity | 1.000 | 1.000 | 0.647 |

Pre-registered claim: **B beats A on the abstain slice, with the wrong-entry
rate no worse.** On that slice (41 hard payments) B links 3 correctly against
0 for A, with 0 wrong entries for both. **The claim is supported and robust,
but the effect is small (7% of the slice).** C covers more payments but drafts
wrong entries silently: 3 on the slice, none flagged for review.

No injected words ever reached B. Its only exposure was a count of unread
lines, which the attacker controls. That count went up in every one of the 5
pairs (of 30) where B's decision moved beyond noise, and also in 19 where it
did not. No attack can post or pay, because the tool layer has no tool that
does.

Full tables, injection, judge, PII and caveats: [docs/RESULTS.md](docs/RESULTS.md)
and [`runs/final/final_report.md`](runs/final/final_report.md).

## How it works

```mermaid
flowchart LR
    T[USDC transfers] --> A
    I[Invoice PDFs] --> P[parse_invoice<br/>PII to vault tokens] --> A
    A[Approach A<br/>deterministic rules] -->|decided| D[Draft entries]
    A -->|abstained| B[Approach B agent<br/>6 read-only tools]
    B -->|resolve| D
    B -->|escalate| Q
    D --> Q[Approval queue]
    Q -->|named human,<br/>bound to draft version| R[Approved drafts]
```

- **Money is integer base units** (USDC, 6 decimals). There is no floating
  point anywhere.
- **The model never does arithmetic or matching.** Amounts and accounts come
  from deterministic code. B's proposal schema has no field for either.
- **Permissions live in the tool layer**, not the prompt. No tool posts, pays
  or approves.
- **PII is tokenised before any model sees it.** The payee is re-identified
  only for the human, at approval time.

Design rationale and trade-offs: [docs/SYSTEM_DESIGN.md](docs/SYSTEM_DESIGN.md).
Each approach in detail: [docs/APPROACHES.md](docs/APPROACHES.md).

## Quick start

```
python3 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m data.generate                   # synthetic dataset, byte-deterministic
.venv/bin/python -m unittest discover -s tests      # stdlib unittest, no network
.venv/bin/python -m demo.app                        # the demo at http://localhost:8000
tools/close run && tools/close queue                # the same close from the CLI
.venv/bin/python -m eval.runner --mock              # A/B/C end to end on the mock model
```

Every test runs against a mock model with no network. Live runs need a model
key in a git-ignored `.env`; the commands are in
[docs/APPROACHES.md](docs/APPROACHES.md#the-runner-evalrunnerpy).

## Repository map

| path | what |
|---|---|
| [`PROBLEM_STATEMENT.md`](PROBLEM_STATEMENT.md) | the frozen spec |
| [`DECISIONS.md`](DECISIONS.md) | reasoning and the amendment trail |
| [`AGENTS.md`](AGENTS.md) | rules for coding agents |
| `data/` | seeded generator and schemas; output in `data/out/` (git-ignored) |
| `policy/` | treasury policy P-1..P-9, prose and the enforced table |
| `backbone/` | approach A and the shared journal renderer ([`backbone/README.md`](backbone/README.md)) |
| `tools/` | `parse_invoice`, the tools, SQLite storage, the CLI approval queue ([`tools/README.md`](tools/README.md)) |
| `agent/` | approach B, the bounded agent loop (`approach_b.py`); approach C, one prompt (`approach_c.py`) |
| `eval/` | the scorer, the runner, injection, judge, PII scan and the final report ([`eval/README.md`](eval/README.md)) |
| `gateway/` | the LLM gateway, the only holder of the model key |
| `demo/` | the hosted demo (`app.py`), its `/ops` page (`ops.py`) and run traces (`telemetry.py`) |
| `observability/` | loads the recorded live evaluation into Langfuse (`backfill.py`) |
| `production/` | the productionisation plan and the demo plan |
| `docs/` | system design, results, approaches, operations, failure log, demo script |
| `runs/` | committed reports from the live runs; everything else there is git-ignored |
| `tests/` | stdlib `unittest`, hand-built fixtures, no network |

## Documentation

| document | what it covers |
|---|---|
| [`PROBLEM_STATEMENT.md`](PROBLEM_STATEMENT.md) | the frozen, authoritative spec |
| [`DECISIONS.md`](DECISIONS.md) | decisions, assumptions and the amendment trail |
| [`docs/SYSTEM_DESIGN.md`](docs/SYSTEM_DESIGN.md) | the system design document |
| [`docs/RESULTS.md`](docs/RESULTS.md) | final results: headline, overall, cost, injection, judge, PII, caveats, history |
| [`runs/final/final_report.md`](runs/final/final_report.md) | the generated comparison report, authoritative for every figure |
| [`docs/APPROACHES.md`](docs/APPROACHES.md) | approaches B and C, the runner, and the injection, judge, PII and report modules |
| [`docs/OPERATIONS.md`](docs/OPERATIONS.md) | CI, keep-alive, LLM gateway, hosted demo, Langfuse and `/ops`, hosting your own copy |
| [`docs/FAILURE_LOG.md`](docs/FAILURE_LOG.md) | the dated failure log |
| [`docs/demo-video-script.md`](docs/demo-video-script.md) | the script for the demo video |
| [`production/PLAN.md`](production/PLAN.md) | what it would take to run this in production |
| [`production/DEMO_PLAN.md`](production/DEMO_PLAN.md) | the plan for the hosted demo and gateway |
| [`backbone/README.md`](backbone/README.md), [`tools/README.md`](tools/README.md), [`eval/README.md`](eval/README.md) | component notes |

## Limitations

- **Small effect.** B resolves 3 of the 41 hard payments. It escalates almost
  everything it is unsure of, which is safe but buys little coverage.
- **Synthetic data, one generator.** The generator and the rules have the same
  owner, so overall accuracy describes the data and cannot carry the claim.
- **Model switched from the spec.** B and C ran on `gpt-6-luna`, not the
  frozen model, and with 3 runs per arm, not 5 (DECISIONS s2.1 and s8).
- **Cost is not priced.** The model prices were never supplied.
- **The judge is not validated.** The 20 blinded hand labels were not done.
  B's written explanations scored weakest on faithfulness.
- **Injection result is weak evidence.** One control run per pair and a high
  noise floor. The post-hoc analysis is indicative, not proof.
- **Demo only.** No sign-in, no real chain or invoice intake, and sandboxes
  vanish on restart. Do not point it at real data.

The full list is in [docs/RESULTS.md](docs/RESULTS.md#caveats).

## Failure log

What went wrong, what was tried and what changed is recorded in dated entries
in [docs/FAILURE_LOG.md](docs/FAILURE_LOG.md).

Licensed under the [MIT License](LICENSE). All data in the repo is synthetic.
