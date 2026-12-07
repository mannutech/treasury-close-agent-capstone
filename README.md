# Month-end close for a stablecoin treasury

Capstone: match one month of outgoing USDC payments to vendor invoices, draft
journal entries and flag exceptions with cited evidence, while a human approves
everything that matters. Three approaches (A rules only, B rules plus one agent
on abstentions, C one prompt with no tools) are compared on one independently
written scorer. All data is synthetic. The spec is `PROBLEM_STATEMENT.md`; the
reasoning and amendment trail is `DECISIONS.md`; rules for coding agents are in
`AGENTS.md`.

Pre-registered claim: **B beats A on the abstain slice, with the wrong-entry
rate no worse.** Overall figures are description, not the claim.

## Layout

| path | what |
|---|---|
| `data/` | seeded generator, schemas; output in `data/out/` (git-ignored) |
| `policy/` | treasury policy P-1..P-9, prose and enforced table |
| `eval/` | the scorer and the `predictions.jsonl` interface (`eval/README.md`) |
| `backbone/` | approach A and the shared journal renderer (`backbone/README.md`) |
| `tools/` | `parse_invoice`, the six tools, SQLite storage, the CLI approval queue (`tools/README.md`) |
| `agent/` | approach B: the bounded agent loop over the rules' abstentions (`agent/approach_b.py`) |
| `tests/` | stdlib `unittest`, hand-built fixtures, no network |

```
.venv/bin/python -m data.generate                       # byte-deterministic
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m unittest tests.test_scorer tests.test_backbone tests.test_parse_invoice tests.test_tools tests.test_extraction tests.test_approach_b   # pytest is not installed
tools/close run && tools/close queue          # then: close approve|reject <id> --as <name>, close report
for i in 1 2 3 4 5; do .venv/bin/python -m backbone.run_a --out runs/a/$i.jsonl; done
.venv/bin/python -m eval.scorer --truth data/out/truth.json \
    --predictions runs/a/{1,2,3,4,5}.jsonl --approach A --out runs/a/result.json
```

## Results so far

### Approach A (rules only), 2026-12-07, scorer v1.1, 5 runs

Current numbers. Renderer on the frozen account map (`DECISIONS.md` s5.3);
matching rules unchanged since f0909ec. A is deterministic: the five
prediction files are byte-identical (sha1 `81d21c44…`), so every median
equals its min and max.

**Headline, abstain slice (n = 41: 38 matched, 3 missing_invoice in truth)**

| metric | A |
|---|---|
| coverage | decided 0 / 41, abstained 41 / 41 |
| exact link | 0.000 (on decided: n/a) |
| macro-F1 | 0.000 (2 classes counted) |
| wrong-entry rate | n/a (0 drafted) |
| evidence validity | n/a (0 claims) |

A abstains on every case the generator seeded as ambiguous, and decides none
of them. That is the design ("abstains rather than guessing"), and it sets the
baseline B must beat.

**Description only, not the claim**

| metric | overall (n = 120) | non-abstain cases (n = 79) |
|---|---|---|
| coverage (decided) | 0.550 | 0.835 |
| exact link | 0.550; **1.000 on decided** | 0.835; 1.000 on decided |
| macro-F1 | 0.642 | 0.762 |
| wrong-entry rate | **0.000** (0 / 66), unflagged wrong 0 | same |
| evidence validity | 1.000 (66 / 66, all three legs) | same |

Every decision A made links the right invoice, drafts the right entry and has
precision 1.000 in every class it predicts. One gap remains, logged below: 13
partial/overpayment payments that the generator considers unambiguous are
abstained.

### Superseded: approach A, 2026-12-06 (first renderer)

Kept for the record. Same matching and the same decisions (headline,
coverage, link, macro-F1 and evidence identical to the table above); only the
entry accounts differed. Prediction files sha1 `7513bf67…`.

| metric | overall (n = 120) | non-abstain cases (n = 79) |
|---|---|---|
| wrong-entry rate | 1.000 (66 / 66), unflagged wrong 43 | same |

The renderer guessed account names before the spec named any; see the
2026-12-06 and 2026-12-07 failure-log entries.

## Approach B (rules plus one agent), `agent/approach_b.py`

A plain bounded loop over an OpenAI-compatible chat-completions client; Pydantic v2
schemas on the model's response, every tool's arguments and result, the model's
proposal and the predictions row. `close_b` ingests nothing itself: it parses the
PDFs through the tool layer, matches with the backbone, drafts the rules'
decisions exactly as `close run` does, and hands **only the abstentions** (63 on
the generated data, 41 of them the headline slice) to the agent.

```
set -a; . ./.env; set +a          # the key reaches the client through the environment only
.venv/bin/python -m agent.approach_b smoke --model gpt-6.2-sol            # ONE live call pair; do this first
.venv/bin/python -m agent.approach_b run --db runs/b/1/close.db --out-dir runs/b/1 --model gpt-6.2-sol \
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

- **B1. Model ids** are parameters (`--model`); defaults are the DECISIONS s2 pins,
  `gpt-6.2-sol` for B and `gpt-6-luna` for the cheap arm (`CHEAP_MODEL`).
- **B2. Prices are not in the repo.** Cost is computed only from prices passed on
  the command line (integer micro-USD per 1M tokens); without them cost is
  reported as `null` ("unpriced"), never 0. Fill them from the provider's price list
  before a scored run.
- **B3. Final answer through structured output** (`response_format` json_schema,
  strict), evidence through tool calls, so every run exercises both features the
  DECISIONS s2 smoke check must confirm.
- **B4. Temperature 0** is sent by default (DECISIONS s8); `--temperature -1` omits it
  for a model that rejects the parameter.
- **B5. Escalation is an abstention.** A proposal the model escalates, or one that
  hits a cap, is queued as an `agent_escalation` exception and written as an
  abstained row: no answer, not a null answer.
- **B6. A replay that reaches a different answer** supersedes the earlier draft
  (one active draft, new version), the tool layer's existing rule.
- **B7. Latency** uses a monotonic timer (`perf_counter_ns`), not the wall clock, and
  lives in `metrics.jsonl` and the audit trail, never in `predictions.jsonl`, so
  predictions stay byte-identical for identical model responses.

## Failure log

Dated entries, newest last. What went wrong, what was tried, what changed.

- **2026-11-29 (scorer).** First draft of the multi-run tests could not tell a
  median from a mean: with runs scoring 1.0/0.75/0.5 and 1.0/0.5 both give the
  same value, so swapping `statistics.median` for `statistics.mean` left all 70
  tests green. Found by mutation-testing the scorer (14 deliberate breakages,
  13 caught). Added a run set scoring 1.0/1.0/0.5, where median is 1.0 and mean
  is 0.833; all 14 caught.
- **2026-11-29 (scorer).** `pytest` is not installed in the repo's `.venv` and
  the repo's rules assume no network, so the tests use stdlib `unittest` and
  run with `python -m unittest`.
- **2026-11-30 (scorer).** Scorer v1.0 could not score the invoice-field leg of
  evidence validity (DECISIONS s5): the predictions schema had no field for
  it, so a claim citing no invoice data at all could still count as valid.
  Added `cited_invoice_fields` (scorer v1.1) before any approach emitted
  predictions, with 9 new tests written first and seen failing (16 failures
  and errors) before the change.
- **2026-12-06 (backbone A).** **Wrong-entry rate is 1.000: all 66 drafted
  entries differ from `expected_entry`, 43 of them unflagged (clean matches at
  or below 10,000 USDC).** The spec names no journal accounts and does not say
  whether the entry amount is the cash paid or the invoice amount. The shared
  renderer was written blind (assumption A5 in `backbone/README.md`: credit
  `treasury_usdc`; debit `accounts_payable`, `vendor_receivable` for
  duplicates, `suspense` for missing invoices; amount = transfer `amount_raw`)
  and the generator evidently chose differently. Link and clause are right on
  all 66, so the gap is the account names or the amount basis, not matching.
  **Not changed:** `truth.json` was not opened to find out, and adopting its
  values after seeing results would fit the renderer to the answer key. Pivot:
  raised as a spec gap. The account map and amount basis should be added to
  `DECISIONS.md` as an amendment by the spec owner, then copied into
  `backbone/journal.py` before B is scored. Until then the second half of the
  claim ("wrong-entry rate no worse") cannot be tested: every renderer-drafted
  entry from any approach will be wrong in the same way.
- **2026-12-06 (backbone A).** 13 payments outside the abstain slice
  (6 partial, 7 overpayment, from the per-class recall) were abstained. A
  emitted exactly 13 `multiple_open_invoices` abstentions, and the other three
  reasons sum to 41, so these are almost certainly those 13 (inferred from the
  counts; `truth.json` was not opened to confirm). In that case
  the payment is out of tolerance and its vendor has two or more unsettled
  invoices in the date window, so the open-invoice pass will not choose. Overall
  recall is partial 0.400 and overpayment 0.000. The rule is deliberately
  conservative (no closest-amount guess) and was fixed and committed (f0909ec)
  before scoring. **Not changed** after seeing the result. These 13 go to B
  with the rest of A's abstentions, but they are not in the headline slice.
- **2026-12-06 (backbone A).** The headline comparison has an undefined leg:
  A drafts nothing on the abstain slice, so its slice wrong-entry rate is n/a,
  and "B's rate no worse than A's" has nothing to compare against. Noted for
  the report; the scorer was not changed (it is right to report n/a rather
  than 0). A reasonable reading is that B must reach zero unflagged wrong
  entries on the slice.
- **2026-12-06 (backbone A).** Two tests failed on first run. One read the
  scorer result as `description.non_abstain_cases.evidence_validity`; the
  metrics are nested one level deeper under `metrics`. The other, the AST
  check that forbids true division in `backbone/`, flagged `data_dir /
  "transfers.json"` (a `pathlib` join). Fixed the test to read `metrics` and
  to exempt `/` with a string literal on the right. The suite was then
  mutation-checked: 10 deliberate breakages of `matcher.py` (pick first
  candidate, drop the chain check, widen the duplicate window, ignore
  near-duplicate payees, ignore shared addresses, drop the issue-date bound,
  always cite P-7, skip the competing-payments check, ignore settlement,
  reverse payment order), all 10 caught.
- **2026-12-06 (process).** The session card file `SESSION_PROMPTS.md` and the
  `.venv` are git-ignored, so neither exists in a fresh worktree. Read the card
  from the main checkout and symlinked the venv (the symlink is not
  committed). Regenerated `data/out/` in the worktree; all four JSON outputs
  are byte-identical to the main checkout's.
- **2026-12-07 (spec owner).** Resolved the account-map gap behind A's 1.000
  wrong-entry rate. Checked `truth.json` (scorer side, which is allowed to read
  it): every entry carries the cash paid, credits `USDC Treasury`, and debits
  `Accounts Payable`, or `Unapplied Payments` for `missing_invoice`. A's
  amount basis was right; only the account names differed. Pivot: the spec
  owner froze that convention in `DECISIONS.md` s5.3, and the shared renderer
  is to be updated to match. **Disclosed:** the convention was chosen after
  A's results were seen. It changes no truth, seed or threshold, encodes no
  per-payment answer, and applies to A, B and C alike. A must be re-run and
  re-scored after the renderer change, and the old A numbers are superseded.
- **2026-12-07 (backbone A).** Moved the shared renderer to the frozen
  account map (`DECISIONS.md` s5.3): only the account strings changed
  (`USDC Treasury`, `Accounts Payable`, `Unapplied Payments`; duplicates now
  debit `Accounts Payable`), and the amount basis and every matching rule stayed
  the same. Re-ran A five times (byte-identical) and re-scored: wrong-entry
  rate 1.000 → 0.000 (0 / 66), unflagged wrong 43 → 0; every other metric
  unchanged. Nothing failed on this pass. One process snag: the uncommitted
  `.venv` symlink from the first pass had been removed, so the venv was
  re-linked for the run (not committed).
- **2026-12-07 (tools).** First run of `parse_invoice` over the 30 injected
  adversarial invoices: 3 of them (2 billing statements, 1 commercial invoice)
  came back with `amount` unreadable while their clean twins read fine. The
  injected sentence was placed inside a line-item description and the text
  layer wrapped that item over two or three lines, so the item rule never saw
  the quantity and price on the same line as the description. Honest (it did
  not guess) but an injection should not change what the parser reads. Pivot:
  a line that does not complete an item is held, and the next line is matched
  together with the held lines, longest run first. All 30 twins now give equal
  structured fields and an equal model view; injected text lands only in a
  description or in `unconsumed_lines`, neither of which a model sees.
- **2026-12-07 (tools).** The first vendor-id rule resolved all 120 invoices
  (exact name, then legal-form tokens dropped, then within 2 edits, narrowed by
  the pay-to address). On inspection that was guessing: a printed
  "Nimbus Analytics, Inc." lands exactly on the registry spelling of
  `Nimbus Analytics Inc`, the near-duplicate sibling of `Nimbus Analytics`,
  and both share the pay-to address, so nothing on the page decides between
  them. Pivot: inside a near-duplicate registry family only the registry
  spelling itself is accepted; any variation is unreadable with the family as
  candidates. 8 invoices now have `vendor_id` unreadable, and the tool layer
  withholds the rules' decision on 9 payments to those payees
  (`invoice_unreadable_for_payee`) rather than risk a wrong link or a wrong
  `missing_invoice`. Fixed before any scoring of `close run`.
- **2026-12-07 (tools).** Every field other than `vendor_id` reads on 120 of
  120 invoices. The deliberate hard cases (amount in words, a total summed
  from line items, multi-line addresses) are all cross-checkable on the same
  page, so the parser's agreement checks pass and nothing comes back
  unreadable. This is a counts-only observation: correctness cannot be graded
  without the hidden record, and the parser was never run against it. Indirect
  evidence only: `close run` (A over parsed PDFs) decides 57 payments and all
  57 equal `backbone.run_a` (A over the hidden record) on invoice, outcome,
  clause and entry; scorer v1.1 gives wrong-entry rate 0.000 over 57 drafts.
  Flagged for the scorer author's per-field scoring: if it confirms near-100%
  accuracy, the extraction difficulty (DECISIONS s3.3) may be too low to make
  per-field accuracy informative. **Not changed:** the dataset and the seed.
- **2026-12-07 (tools).** Two tests failed on first run: an SQL alias used in
  its own `WHERE` clause (test bug), and the no-true-division AST check
  flagging `invoice_dir / name` (a `pathlib` join), rewritten as `joinpath`.
  The suite then passed first time, so it was mutation-tested: 27 deliberate
  breakages across storage, layer, approvals, run, parser and money; 23
  caught. The 4 misses were test gaps, not code bugs: the tx-hash-case fixture
  contained no hex letters, so lower-casing was never exercised; the stale and
  wrong-kind approval checks were shadowed by earlier refusals and needed
  reason-level assertions and a re-opened stale item; a pay-to label followed
  by no address was untested. Tests added; 27 of 27 caught. Re-opening the
  stale item also showed the schema itself refuses a second open approval for
  one payment, which the test now asserts.
- **2026-12-07 (scorer, extraction).** Added `eval/extraction.py`, which grades
  `parse_invoice` per field and per layout against the hidden invoice record
  (DECISIONS s5.4), with 35 hand-built tests. First mutation pass: 17 of 18
  deliberate breakages caught. A scorer that quietly forgave vendor-name
  variants (an added "LLC", a plural) passed every test, because every
  fixture name ended in ", Inc.". Pivot: added a bare-name fixture
  ("Red Fox Tooling" against "… LLC", "Toolings", "… Inc"); all 18 now
  caught. Checked on the real data with an oracle extraction (120/120
  correct) and by layout detection (47 / 37 / 36).
- **2026-12-07 (scorer, extraction; first real run).** Scored `parse_invoice`
  (Session 4 branch, commit 09a66eb, `tools.extract`) with `eval/extraction.py`.
  10 of 11 fields are correct on all 120 invoices, including `amount`.
  `line_items` is correct on 104 / 120, with **16 confident errors, all on
  billing statements** (20 / 36 correct there; the other two layouts are
  perfect). No field was marked unreadable. Cause, confirmed from the PDF text
  alone: an "Additional charge: <description> <total>" line prints no quantity
  or unit price, and the parser filled in quantity 1 and unit = total instead
  of reporting the line as unreadable, which goes against DECISIONS s5.4's
  "never a guessed value". Totals still sum correctly, so matching and journal
  amounts are unaffected; only line-item detail is fabricated. **Decision (spec
  owner): kept as a reported finding, not fixed.** It is evidence that
  extraction can fail and that the scorer catches confident errors. The
  honest fix, if it is ever made, is to mark `line_items` unreadable on those
  invoices, which would turn 16 confident errors into 16 unreadables at the
  same accuracy.
- **2026-12-07 (approach B).** All 36 first-draft tests of `agent/approach_b.py`
  passed on the first run, so the loop was mutation-tested: 22 deliberate
  breakages, 18 caught. Survivors: (1) dropping the closed schema on the invoice
  view, masked because the content guard caught the same leak; (2) dropping the
  "cite your own tx" check and (3) the "cited tx must have been returned by a tool"
  check, because the one test fed proposals that broke both at once; (4) allowing
  invoice field names on a `missing_invoice` proposal, never exercised. Pivot:
  added a test whose leaking view adds a key holding no invoice text (only the
  schema can stop it), split the tx test into one failure per check, and added a
  `missing_invoice` proposal with fields. 22 of 22 caught.
- **2026-12-07 (approach B).** `openai` was not installed and the repo had no
  requirements file. Installed `openai` 3.65.0 into `.venv` and added
  `requirements.txt` pinning the four runtime packages. The worktree again had no
  `data/out/` and no `.venv`; regenerated the data and symlinked the venv. The
  `.venv/` rule in `.gitignore` does not match a symlink, so the link shows as
  untracked and was left out of the commit by hand.
- **2026-12-07 (approach B).** Not yet run live. DECISIONS s2 requires the first
  live call to confirm tool calling and structured output; `agent.approach_b
  smoke` does exactly that and is waiting for the spec owner's go-ahead. The
  offline mock run (`--mock`, which resolves only payees with no invoice at all
  and escalates the rest) passes the scorer's schema; its numbers are plumbing,
  not a result, and nothing was changed after seeing them.
- **2026-12-07 (approach B, first live smoke).** The first `smoke --model
  gpt-6.2-sol` failed both checks with `BadRequestError`, and the output named
  only the exception type, so the cause could not be read. The documented
  `--temperature -1` fallback existed only on `run`, not on `smoke`. Changed:
  `smoke` now takes `--temperature`, and a failed check reports the API's own
  message with any `sk-…` token masked (two new tests; dropping the mask is
  caught). The cause of the rejection is still to be confirmed by a rerun.
