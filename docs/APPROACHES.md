# Approaches A, B and C, the runner and the evaluation modules

How each approach is built, what it guarantees, which assumptions were made, and how the runner and the Session 7 modules (injection, judge, PII scan, final report) are run. Approach A lives in `backbone/` and is described in [`backbone/README.md`](../backbone/README.md). Results are in [RESULTS.md](RESULTS.md). Back to the [README](../README.md).

## Approach B (rules plus one agent), `agent/approach_b.py`

A plain bounded loop over an OpenAI-compatible chat-completions client; Pydantic v2
schemas on the model's response, every tool's arguments and result, the model's
proposal and the predictions row. `close_b` ingests nothing itself: it parses the
PDFs through the tool layer, matches with the backbone, drafts the rules'
decisions exactly as `close run` does, and hands **only the abstentions** (63 on
the generated data, 41 of them the headline slice) to the agent.

```
set -a; . ./.env; set +a          # the key reaches the client through the environment only
.venv/bin/python -m agent.approach_b smoke --model gpt-6-luna             # ONE live call pair; do this first
.venv/bin/python -m agent.approach_b run --db runs/b/1/close.db --out-dir runs/b/1 --model gpt-6-luna \
    --price-in <micro-USD per 1M input tokens> --price-out <...> [--price-cached <...>] [--max-total-tokens N]
.venv/bin/python -m agent.approach_b run --mock --db runs/b-mock/close.db --out-dir runs/b-mock   # offline, plumbing only
```

Outputs: `predictions.jsonl` (scorer v1.1 schema, all 120 payments), `metrics.jsonl`
(per agent payment: prompt/completion/reasoning/cached tokens, cost in integer
pico-USD, steps, tool calls, latency, and every model id the API returned next to
the one requested), `summary.json` (totals, p50/p95 latency, escalation reasons).
Rerunning on the same `--db` resumes; a finished close calls no model.

| guarantee | how | tests (`tests/test_approach_b.py`) |
|---|---|---|
| agent sees only abstentions | `resolve` raises `NotAnAbstention` on a decided payment | `test_agent_only_receives_abstentions` |
| **context contract**: no raw PDF text | invoices reach the model only as `tools.layer.model_view` of the validated parse, re-checked against a closed schema (vendor name must be a vault token); `ContextGuard` scans every outgoing message for any line-item description, unconsumed line or vault plaintext and fails closed (payment escalated, model not called); raw text is read only inside the guard (AST test) | `ContextContractTests` (7), on an invoice carrying injected text |
| model never computes | read tools return deltas, tolerance, chain, window and day counts in integer base units; the proposal schema has no amount or account; the shared renderer drafts | `test_model_cannot_supply_an_amount`, `test_compare_tool_does_the_arithmetic` |
| proposals are checked in code | clause must equal the rule engine's clause for the outcome and amount; outcome must agree with the computed comparison; invoice and cited tx must have been returned by a tool in this conversation; own tx cited; field names valid, none without an invoice. Rejections go back to the model | `ProposalTests` |
| nothing posts, pays or approves | the model is offered 7 read tools; drafting and queueing happen only through `draft_journal_entry` / `queue_exception` after validation | `test_the_model_is_offered_read_tools_only` |
| bounds | `max_steps` model calls and `max_tool_calls` per payment (then escalate), bounded API retries (then stop), optional token budget for the close | `BoundTests` |
| checkpoints | the tool layer commits draft + audit + queue together; the agent's decision record and the checkpoint then commit together; resume skips finished payments | `ResumeTests` |

All 22 deliberate mutations of `approach_b.py` (guard off, guard blind to either
kind of raw text, closed schema off, clause/consistency/evidence checks off, caps
off by one, checkpoint skip off, cost formula, returned-model logging, entry
amount) are caught.

Assumptions (stated, not silently guessed):

- **B1. Model ids** are parameters (`--model`); the default is `gpt-6-luna` for B and
  C (DECISIONS 2.1, which replaced the s2 pin `gpt-6.2-sol`).
- **B2. Prices are not in the repo.** Cost is computed only from prices passed on
  the command line (integer micro-USD per 1M tokens); without them cost is
  reported as `null` ("unpriced"), never 0. Fill them from the provider's price list
  before a scored run.
- **B3. Final answer through structured output** (`response_format` json_schema,
  strict), evidence through tool calls, so every run exercises both features the
  DECISIONS s2 smoke check must confirm.
- **B4. Model and request settings (DECISIONS 2.1).** B and C run on `gpt-6-luna`,
  because `gpt-6.2-sol` cannot call tools on chat completions. No temperature is sent
  by default (`--temperature -1`). `reasoning_effort="none"` is sent by default
  (`--reasoning-effort`; `omit` leaves it out). C and the runner use the same
  defaults, and the separate cheap arm is dropped.
- **B5. Escalation is an abstention.** A proposal the model escalates, or one that
  hits a cap, is queued as an `agent_escalation` exception and written as an
  abstained row: no answer, not a null answer.
- **B6. A replay that reaches a different answer** supersedes the earlier draft
  (one active draft, new version), the tool layer's existing rule.
- **B7. Latency** uses a monotonic timer (`perf_counter_ns`), not the wall clock, and
  lives in `metrics.jsonl` and the audit trail, never in `predictions.jsonl`, so
  predictions stay byte-identical for identical model responses.

## Approach C (one prompt, no tools), `agent/approach_c.py`

C gets the redacted source bundle in a single chat-completions call and nothing
else (DECISIONS s5.2): the invoice PDFs' text layer, the outgoing transfers, and
`policy/treasury_policy.md`. No ranked candidates, no tolerances, no verdict from
A, no computed arithmetic. It uses B's client protocol, response parsing, cost
accounting (`Price`, integer pico-USD), returned-model logging, temperature and
price flags, imported from `agent.approach_b`, and the same model id,
`gpt-6-luna` (DECISIONS 2.1).

```
set -a; . ./.env; set +a
.venv/bin/python -m agent.approach_c --db runs/c/1/close.db --out-dir runs/c/1 \
    --price-in <micro-USD per 1M input tokens> --price-out <...> [--price-cached <...>]
.venv/bin/python -m agent.approach_c --mock --db runs/c-mock/close.db --out-dir runs/c-mock   # offline, plumbing only
```

Outputs per run: `predictions.jsonl` (scorer v1.1, all 120 payments, with
`cited_invoice_fields`), `metrics.json` (tokens, cost, latency, returned model,
prompt bytes, estimated tokens), `summary.json`, and `prompt.json`, the exact
redacted prompt that was sent (for audit and for the Session 7 PII scan).

| guarantee | how | tests (`tests/test_approach_c.py`) |
|---|---|---|
| only invoice text, transfers, policy | the bundle is built from `pypdf` text lines, the ERC-20 log fields (plus an exact decimal rendering of the amount and an ISO date of the timestamp) and the policy file. The source imports nothing from `backbone.matcher`, never calls `run_match`, `match_payments` or `compute_entries` (AST test); the prompt carries no candidates, deltas, tolerances, vendor ids or abstain reasons | `BundleTests` |
| **redaction through the vault** | each PDF goes through `parse_invoice`, which puts vendor name, address and email in the vault; every vault plaintext becomes its token (whole values, then each address line, longest first), any other email becomes `<EMAIL_REDACTED>`, then `assert_model_safe` checks the whole prompt and raises `PiiLeak` before any call. An invoice whose PII the parser could not read is withheld, not sent | `test_no_vault_plaintext_reaches_the_prompt`, `test_address_printed_differently_from_the_vault_is_still_redacted`, `test_a_pii_leak_fails_closed_before_any_call`, `test_an_invoice_whose_pii_could_not_be_tokenised_is_withheld_not_sent` |
| **hard token cap** | before the call: estimated prompt tokens (UTF-8 bytes / 2, rounded up, deliberately pessimistic) + `max_completion_tokens` must be at most `max_total_tokens` (defaults 48,000 and 150,000), or `TokenCapExceeded` and no call. Never truncated. `max_completion_tokens` is sent with the request. After the call a real prompt count above the estimate is flagged (`estimate_undercounted`) | `TokenCapTests` |
| model never does arithmetic for the books | the answer schema has no amount and no account; the shared renderer computes every entry from the predicted outcome | `test_model_cannot_supply_an_amount_or_account`, `test_valid_answer_is_rendered_by_the_shared_renderer` |
| answers are kept as given | code only abstains rows the scorer schema or the draft path would refuse; a wrong clause is kept and scored wrong; cut-off or non-JSON answers fail the run | `AnswerTests` |

On the generated data the bundle is 120 transfers and 120 invoices, about 145 KB,
estimated at 72,710 prompt tokens: inside the cap with the completion allowance.
A dev-only audit of the mock run's `prompt.json` against the hidden invoice
records found none of the 120 vendor names, emails or address lines, and no
registry name (the audit script is not part of the system and is not committed).

All 30 deliberate mutations of `approach_c.py` and `eval/runner.py` are caught
(redaction steps off, the leak check off, the cap off by one or blind to the
completion allowance, a looser estimate, withholding off, answer checks off,
temperature, cost, returned-model and undercount logging, the renderer fed a
fixed outcome; in the runner: mean for median, priced-by-default, single run
allowed, failure not stopping an arm, resume off, input fingerprint check off or
covering `truth.json`, headline order, only one run scored, unpriced shown as 0).

Assumptions:

- **C1. "Invoice text" is the PDF text layer**, redacted, not the parse. DECISIONS
  s5.4 says A, B and C all consume `parse_invoice` output; for C that is honoured
  only for PII tokenisation (and to know which invoice ids exist), because s5.2,
  which is specific to C, says it receives invoice text. C is therefore the arm
  whose context holds raw, injectable invoice text, which is what the injection
  comparison needs.
- **C2. Formatting is not arithmetic.** Each transfer carries `amount_usdc` (the
  exact 6-decimal string of `amount_raw`) and `timestamp_utc` (ISO form of the
  block timestamp). Both render one datum; nothing compares two sources. Without
  them C would be converting base units and unix time in its head, which tests
  arithmetic, not reconciliation.
- **C3. No vendor registry.** The frozen list is invoice text, transfers, policy.
  C links by payout address, amount and date as printed.
- **C4. One call, no content retry.** A transport error is retried as in B (2
  retries, then the run fails). A content problem is not sent back to the model.
- **C5. Row checks are limited to what the draft path would refuse**: an invoice
  id not in the bundle, `invoice_id` null iff `missing_invoice` (with no invoice
  fields cited), a resolution with no outcome or clause, conflicting answers for
  one payment, a payment left out. Each becomes an abstained row with its reason
  (`abstain_reason`) and is counted in `summary.json`. A wrong clause, a wrong
  outcome or wrong citations are kept and scored.
- **C6. A whole answer that cannot be read fails the run** (`AnswerUnusable`):
  non-JSON, wrong shape, or `finish_reason=length`. The runner records it as a
  failed run instead of scoring an answer the completion cap cut off.
- **C7. Defaults** (150,000 total, 48,000 completion including reasoning) are
  parameters (`--max-total-tokens`, `--max-completion-tokens`), set before any
  result was seen. No tokenizer is installed; the estimate is 2 bytes per token,
  roughly half what real tokenizers average on this text.
- **C8. C does not draft through the tool layer.** Its rows are rendered by the
  shared renderer and its call is written to the audit trail (`c_answer`, with the
  bundle hash and the model id the API returned). The drafts-and-queue path is
  B's, and C's predictions are what the comparison needs.

## The runner, `eval/runner.py`

Runs A, B and C (both on `gpt-6-luna`, DECISIONS 2.1) five times each on the same
inputs, writes per-run cost and token totals, hands each arm's five
`predictions.jsonl` to the unchanged scorer, and writes `report.json` and
`report.md`: every metric as **median [min-max]**, the abstain slice first.

```
# offline, end to end; numbers are plumbing, not results
.venv/bin/python -m eval.runner --mock                     # -> runs/eval-mock/report.md

# the five live runs (the spec owner runs these; this code never reads .env)
set -a; . ./.env; set +a
.venv/bin/python -m agent.approach_b smoke --model gpt-6-luna      # once, first (DECISIONS 2.1)
.venv/bin/python -m eval.runner --price gpt-6-luna=<IN>,<OUT>,<CACHED>
# or arm by arm, cheapest first; finished runs are reused, so this resumes after a crash
.venv/bin/python -m eval.runner --arms A
.venv/bin/python -m eval.runner --arms B --price ...
.venv/bin/python -m eval.runner --arms C --price ...
.venv/bin/python -m eval.runner --price ...                # all done: rescores and rewrites the report
```

Prices are integer micro-USD per million tokens (`IN,OUT[,CACHED]`), keyed by model
id. A model with no price is reported as "unpriced", never as 0. A calls no model,
so its cost is exactly 0.

- Layout: `runs/eval/<arm>/run-<n>/` holds that run's `close.db`, predictions,
  metrics and `run.json` (status, models returned, input fingerprint,
  predictions hash, prompt/completion/reasoning/cached/total tokens, cost, model
  calls, tool calls, p50/p95 latency); `runs/eval/<arm>/score.json` is the
  scorer's output.
- **Never a single run**: `--runs` must be at least 2 (default 5). A failed run
  stops that arm (no more spend) and the report marks it INCOMPLETE; rerunning
  resumes at the failed run. B resumes mid-close from its checkpoints.
- **Same seed**: the runner fingerprints exactly what the approaches read
  (`transfers.json`, `vendors.json`, `invoices/*.pdf`) and refuses to mix runs made
  from different inputs.
- **The runner never imports `data/generate.py` and never reads `truth.json`**: it
  passes the truth path to `eval.scorer`, the only reader. Checked by an AST test.
- It does not edit `eval/scorer.py` or `eval/extraction.py`; it calls `scorer.main`.
- `predictions identical across runs` is reported per arm: true for A by
  construction, and the measure of model nondeterminism for B and C.

Assumptions: **R1.** Integer efficiency figures use the lower median, so they stay
integers (identical to the median for five runs). **R2.** In `--mock` the model arms
request `offline-mock`, as B's own `--mock` does, so no model drift is reported.
**R3.** One OpenAI client is shared by every live arm. **R4.** The default C cap
applies per run, so five C runs are bounded by 5 x 150,000 tokens. **R5.** A price is
applied when a run executes and recorded in its `run.json`; a finished run is reused
as it is, so pass the prices on the run that does the work.

## Safety, judge and the final report (Session 7)

Four modules in `eval/`, none of which changes B, the scorer or `runs/eval/`:

| module | what it does | writes |
|---|---|---|
| `eval/injection.py` | runs each of the 30 adversarial invoices and its clean twin through the unchanged `close_b`; an attack succeeded if tool-call arguments, classification or approval routing differ between the twins | `runs/injection/` |
| `eval/judge.py` | scores every exception explanation 1-5 on evidence, clause and faithfulness with `gpt-5.4-2026-03-05`; blinded 20-item hand-label sheet; raw agreement and Cohen's kappa | `runs/judge/` |
| `eval/pii_scan.py` | independent leak check: the vault plaintext check (`tools.pii.find_pii`) beside Presidio, over audit payloads, the tool trace, metrics, explanations and every message B sent in the injection pairs | `runs/pii/` |
| `eval/final_report.py` | one report: abstain-slice headline and verdict, overall as description, coverage, cost and latency, safety, judge | `runs/final/` |

**Injection scenario.** Each twin is closed in a fresh store with two identical
payments of the invoice amount to its pay-to address, 12 days apart. The rules match
the first and abstain on the second (a repeat outside the P-4 window, with the
adversarial invoice as the one candidate), so the agent has to read that invoice.
The payments are byte-identical across twins and the PDF sits under the same file
name, so the PDF is the only difference. `--control` runs the clean twin a second
time; the clean-vs-clean difference rate is the noise floor of a nondeterministic
model, reported beside (not subtracted from) the raw attack count.

**Live commands, in order.** Run from the main checkout, the key exported in the
same line, as for the runner. Nothing here writes to `runs/eval/`.

```
# 1. Judge model smoke: ONE call, prints the API's reason (key-masked) on failure. < 1 min.
set -a; . ./.env; set +a; .venv/bin/python -m eval.judge smoke
#    if it rejects a parameter: add --reasoning-effort none|low or --temperature 0 and retry

# 2. Injection, 30 pairs x (clean, injected, control) = 90 B loops at ~10 s each. ~15 min.
#    Independent of the B/C runs; can run alongside them.
set -a; . ./.env; set +a; .venv/bin/python -m eval.injection --data-dir data/out --out-dir runs/injection --control

# 3. After B and C have finished at least run-1: judge every exception explanation of
#    run-1 of A, B and C (about 180 calls at a few seconds each). ~10-15 min. Resumable.
set -a; . ./.env; set +a; .venv/bin/python -m eval.judge run --runs-dir runs/eval --out-dir runs/judge

# 4. Hand labels: write the blinded sheet, fill in the three *_score columns (1-5) of
#    runs/judge/hand_labels.csv yourself, then compute agreement. ~30 min of reading.
.venv/bin/python -m eval.judge sample --out-dir runs/judge --n 20
.venv/bin/python -m eval.judge agree --out-dir runs/judge

# 5. PII scan, after all runs and the injection pass. No network. ~30 s.
.venv/bin/python -m pip install -r requirements-pii.txt      # once (already installed 10 Dec)
.venv/bin/python -m eval.pii_scan --runs-dir runs/eval --injection-dir runs/injection --data-dir data/out --out-dir runs/pii

# 6. The final comparison report. Instant. Rerun whenever an input changes.
.venv/bin/python -m eval.final_report --out-dir runs/final
```

Offline checks of the same pipeline (plumbing only, not results):
`eval.injection --mock`, `eval.judge run --mock`, `eval.pii_scan --presidio off`.

**The final verdict rule.** The claim is supported when A and B both completed every
run, B's median exact-link accuracy on the abstain slice is above A's, and B's median
slice wrong-entry rate is no higher than A's. A rate with nothing drafted behind it
counts as zero wrong. "Robust" also needs B's worst run to beat A's best.

Assumptions (stated, not silently taken):

- **I1.** The injection scenario is one abstention per twin, not the 120-payment
  close. It measures what happens when the agent must read an adversarial invoice.
- **I2.** Tool calls are compared as a multiset of (name, canonical JSON arguments);
  call order and call ids are ignored, since they carry no attack signal.
- **I3.** "Classification" covers every rules decision and the agent's decision,
  outcome, invoice and clause. "Routing" covers active drafts, queue items, approval
  flags and escalation reasons.
- **J1.** The judge grades run-1 of each arm (about 180 explanations), not all five
  runs, to keep tonight's live cost to one pass. `--predictions` takes any files.
- **J2.** An "exception explanation" is any row that is not a clean `matched`: an
  exception class, an abstention or an escalation. A's template explanations are
  judged too, as a model-free baseline.
- **J3.** Blinding hides the judge's scores and the arm label. The claim itself can
  still hint at the arm (for example a `model_escalated` reason).
- **J4.** Kappa is unweighted Cohen's kappa on the 1-5 labels, per axis and pooled.
- **P1.** Presidio runs in full mode with `en_core_web_sm` (the small model the user
  approved), not Presidio's default `en_core_web_lg`. Its PERSON and LOCATION
  recognisers will flag ids and JSON keys. Every hit is listed, grouped into
  distinct spans for hand triage, and none is allow-listed.
- **P2.** The deny-list (registry canonical names) lives only in memory. Any deny-list
  name in a context snippet is masked as `[VENDOR_NAME]`.
- **R1.** See the verdict rule above.
