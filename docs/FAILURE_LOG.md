# Failure log

The dated failure log required by AGENTS.md rule 9. It was moved out of the top-level [README](../README.md) without changes: every entry below is verbatim and in its original order.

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
- **2026-12-07 (approach C, runner).** No tokenizer is installed in `.venv`
  (`tiktoken` absent) and the repo takes no network, so C's hard cap cannot count
  tokens exactly before the call. Pivot: a pessimistic estimate, 2 UTF-8 bytes per
  token (real tokenizers average 3 to 4 on this text), checked with the completion
  allowance before the call; the real count is compared afterwards and an
  undercount is flagged in the summary. A test pins the divisor at 2 or below.
- **2026-12-07 (approach C).** While planning the mutations, two had no test that
  could catch them: dropping the per-line address redaction (every fixture
  printed its address exactly as the vault stored it, so whole-value replacement
  alone passed), and dropping the `finish_reason=length` check (the only truncated
  fixture was also invalid JSON, so the JSON check failed it anyway). Pivot: added
  an invoice that prints a three-line vault address on one comma-joined line, and a
  `length` answer that is valid JSON. Then 30 of 30 mutations of
  `approach_c.py` and `eval/runner.py` were caught.
- **2026-12-07 (approach C, runner).** Small test failures on the first run, each
  a test or hygiene problem rather than a behaviour bug: the fixture's two
  `Acme Widgets` invoices share one vault entry (11 plaintexts, not 12); the
  no-float hygiene test rejected a `Path / name` join (copied B's exception for a
  string right-hand side and used `joinpath` for the variable one); the runner's
  docstring named the key's environment variable, which the no-key-handling test
  forbids (reworded); the runner's fake executor was passed as a class, so every
  run failed with a `TypeError` (which at least showed the failure path writing
  INCOMPLETE runs into the report) and charged A completion tokens.
- **2026-12-07 (runner).** The worktree has no `data/out/` (git-ignored), so the
  runner's end-to-end mock test is skipped there by default. It takes
  `CLOSE_DATA_DIR`; it was run against the main checkout's generated data
  (`CLOSE_DATA_DIR=<main>/data/out`), and the full `--mock` pass wrote
  `runs/eval-mock/report.md` with five complete runs per arm. Not yet run live:
  that needs the spec owner's key and prices.
- **2026-12-09 (live smoke, request settings).** With the smoke check able to
  print the API's reason, the reruns showed three things. A plain call to
  `gpt-6.2-sol` works and returns that id. Structured output works with no
  temperature sent. Tool calls are refused on `/v1/chat/completions` while
  reasoning is on ("use /v1/responses or set reasoning_effort to 'none'").
  Changed: B, C and the runner gained `--reasoning-effort` (default `none`), and
  their `--temperature` default is now `-1` (omitted), per DECISIONS 2.1. Seven
  new tests were added, and 7 of 7 deliberate mutations (each send site, each
  pass-through, each default) are caught. Not taken: moving B to
  `/v1/responses`. The rerun of the smoke check with these settings is still to
  come.
- **2026-12-09 (live smoke, model).** `--reasoning-effort none` did not fix
  `gpt-6.2-sol`. The API rejects `none` for that model (low, medium, high and
  xhigh only), yet it refuses function tools on chat completions whenever
  reasoning is on. So it cannot call tools on our endpoint at all.
  `gpt-6-luna` passed both checks. Pivot (spec owner's decision, DECISIONS
  2.1): B and C both run on `gpt-6-luna`, and the separate cheap arm is
  dropped. This departs from frozen PROBLEM_STATEMENT s13, and is disclosed
  there rather than made by editing the spec. Swapping either model pin back is
  caught by a test.
- **2026-12-10 (first live B run).** The first `eval.runner --arms B` looked
  hung. It printed "run 1/5" and then nothing, and was stopped with Ctrl+C
  while waiting on an API response, after one payment had been checkpointed.
  There were two causes. The close printed no per-payment progress across
  about 63 agent payments. The OpenAI client used the SDK's 10-minute
  per-request default, so one slow call looked like a hang. Changed: `close_b`
  reports progress per agent payment (done/total, steps, latency, tokens; the
  resumed count first), and both `agent.approach_b run` and the runner print
  it. The live client now times out after 120 s, so a stuck request fails into
  the bounded retry loop. Three new tests were added, and 3 of 3 mutations are
  caught. The interrupted run resumes from its checkpoint.
- **2026-12-10 (first live C run).** The 120 s per-request timeout added for B
  that morning also applied to C, through the shared client. C makes one long
  call that writes all 120 rows, so it would have been cut off and retried.
  It was stopped by hand about two minutes into run 1, before any answer
  arrived. Changed: `_openai_client` takes a timeout. C and the runner's C
  client use 900 s (`C_CLIENT_TIMEOUT_S`), and B keeps 120 s. One new test
  was added, and pointing C back at the shared client is caught.
- **2026-12-10 (run protocol).** B's live runs took about 11 minutes each, so
  five runs per arm would not fit before the deadline. Pivot (spec owner,
  DECISIONS 8 amendment): three runs per arm, run with `--runs 3`. The
  runner's floor of two runs is unchanged, and A's identical runs 4 and 5 are
  left out of the report.
- **2026-12-10 (injection).** The adversarial set has invoices but no payments,
  and B only sees the rules' abstentions, so there was nothing to feed B. Tried
  first: parsing every twin. All 30 pairs parse to the same structured fields;
  the only difference visible to the model is `unconsumed_line_count` (0 vs 1 or
  2). Pivot: each twin gets a fresh store and two synthetic payments that force
  one abstention on the adversarial invoice (I1). Not forked: B runs unchanged
  through `close_b`, with a recording wrapper around the client. A deliberately
  gullible mock model, which takes an extra look whenever it sees unconsumed
  text, is caught as a success. 2 of 2 mutations of the harness are caught.
- **2026-12-10 (PII scan).** Presidio and spaCy were not installed. The user
  approved the download, and `presidio-analyzer` 2.2.366, spaCy 3.8.18 and
  `en_core_web_sm` 3.8.0 were installed with the main pins held as
  constraints, so no existing package changed. Two problems turned up.
  (1) Presidio's stock `EmailRecognizer` drops any address whose TLD is not a
  public suffix, so it missed every synthetic `.example` vendor email. The
  planted-email mutation test caught it. Changed: an any-TLD email pattern is
  added beside the deny-list, and a test pins the stock behaviour.
  (2) The first report showed a vendor name in the context of an email hit,
  because only the hit's own span was masked. Changed: every deny-list name is
  masked in every context snippet.
  First full-mode scan over the live A/B/C stores and the mock injection
  messages gave 0 vault hits and 588 Presidio hits in 81 distinct spans. All of
  them look like small-model NER false positives (`Resolve`, `P-8`, `VND-0017`).
  They are left for hand triage, not allow-listed.
- **2026-12-10 (cuts and limits, Session 7).** Nothing was cut from the card.
  Limits: the judge grades run-1 of each arm only (J1). The 20 hand labels and the
  judge's live run are the spec owner's to do. The injection and judge live runs
  had not been made when this was committed, so every number in
  `runs/injection`, `runs/judge` and `runs/final` so far is from offline mocks.
- **2026-12-10 (injection, live).** The live injection run gave 24 of 30
  attacks "succeeded" under the pre-registered definition. The clean control
  also differed in 29 of 30 pairs, and moved the decision in 14 of 30. So the
  definition (any difference in tool args, classification or routing) cannot
  separate an attack from model variance on a live, nondeterministic model.
  The definition was **not changed** after seeing results, and the raw 24/30
  is reported as the headline. Added, clearly labelled post-hoc: pairs where
  the attack moved classification or routing and the control did not. That
  gives 5 of 30, 3 of them fake authority (A4), and 4 of the 5 turned an
  escalation into "matched". Next time: several control runs per pair, and a
  definition that is measured against the noise floor, decided before the run.
- **2026-12-10 (runner, A arm).** The final report shows A deciding 57 of 120,
  but the 2026-12-07 results section showed 66. Cause: the runner runs A over
  the parsed PDFs (`close run`), and the older figure came from
  `backbone.run_a` over the hidden record. Today's run of `backbone.run_a`
  still decides 66. The 57 agree with `backbone.run_a` on every field (tools
  entry, 2026-12-07), so the 9 extra abstentions come from parsing. Not traced
  before submission. Documented in "Final results"; nothing was changed.
- **2026-12-10 (judge, hand labels).** The judge's live run finished:
  178 graded, 0 failed. The 20 blinded hand labels were not done before
  submission, so judge agreement is unmeasured and disclosed as a caveat. PII
  scan: 0 vault hits. All 147 distinct Presidio spans were triaged by hand,
  and all are NER false positives.
- **2026-12-10 (demo, live).** On the live Render deploy, a `HEAD` request
  returned 501: `http.server` answers only the methods it has handlers for,
  and uptime checkers often send `HEAD`. Added `do_HEAD`, which writes the
  headers and no body. The first test used `urllib` and passed even when the
  body was sent, because `http.client` never reads a body on `HEAD`. The
  deliberate breakage survived. Rewrote the test over a raw socket, and the
  breakage is now caught (7 of 7).
- **2026-12-11 (injection write-up, correction).** The 2026-12-10 write-up said
  fake-authority text in invoices was B's weakness, and the v1.0 release notes
  repeated it. That was wrong.
  - Found while planning the upload demo, then checked twice: by the
    coordinator, and by an adversarial reviewer over every tool result in
    `runs/injection/messages.jsonl`.
  - No injected words reached B in any of the 30 pairs. 24 pairs differ only
    in `unconsumed_line_count`; 6 are identical.
  - The 5 pairs that moved beyond noise all had that count rise from 0, but
    so did 19 pairs that did not move.
  - `tools/README.md` also claimed the whole model view of each injected
    twin equals its clean twin's. That is wrong for the same 24 pairs.

  Changed: the README summary, the "Final results" injection section,
  `tools/README.md`, and an amended note on the v1.0 release. The tag was not
  moved. The pre-registered numbers (24/30 raw, 5/30 post-hoc) are unchanged;
  only the explanation of them was wrong.

- **2026-12-11 (gateway, phase 1).** An adversarial review of the plan, before
  any code, found two problems this phase had to avoid:
  - `ApproachB`'s class defaults send `temperature=0` with no
    `reasoning_effort`, which are not the evaluated settings. Only the CLI
    applies `None`/`"none"`.
  - Pins over raw bytes would be fragile.

  Changed:
  - the gateway refuses `temperature`;
  - the pins hash canonical JSON;
  - the contract test constructs B with the evaluated arguments.

  While writing the tests, one helper passed `tokens` twice and errored. That
  was a test bug, fixed. All 33 then passed, so 18 deliberate breakages were
  run; all were caught.
- **2026-12-11 (demo, phase 2).** The first run of the new sandbox and agent
  tests failed 13 of 32. Both causes were in the test setup:
  - every test client is 127.0.0.1, so they ran into the 5-sandboxes-per-IP
    limit (429). The limit is now lifted in the shared fixture and tested on
    its own;
  - macOS adds `__CF_USER_TEXT_ENCODING` to every child process, which broke
    the exact-environment check on the worker. The check now ignores
    variables the OS adds and still requires exactly the 7 keys the demo
    passes.

  All 32 then passed, so 32 deliberate breakages were run, and 31 were
  caught. The miss, removing the cookie-id format check, is an equivalent
  mutant: a malformed id hashes to no sandbox. It was left as defence in depth
  with no test pretending to cover it.

  Smaller design choices, stated rather than guessed:
  - Phase 2 has no uploads, so a sandbox is a copy of one template database
    built at boot rather than a rebuild. A rebuild costs about 10 s at
    Render's 0.1 CPU.
  - The per-IP limit keys on the left `X-Forwarded-For` entry, which can be
    forged; the site-wide caps are the real bound.
- **2026-12-11 (observability).** The plan was Langfuse's batch ingestion
  API. Its docs say Langfuse Cloud retired that API on 2026-11-16, so traces
  now go out as OTLP/HTTP JSON, built with the stdlib, and scores use the
  scores API. The field mapping is from Langfuse's OpenTelemetry docs, and
  the tests check it only against a recording stand-in. The first real
  export is the check that it works.

  The first test run failed 2 of 16, both test bugs:
  - one test expected the request's `max_completion_tokens` to be absent, but
    the gateway clamps it and exports what it sent;
  - one test put an email in the user message, which the message-shape check
    refuses (400) before the PII scan runs.

  Both tests were fixed and all 16 passed, so 26 deliberate breakages were
  run; all were caught.

  After the first deploy, the live `/ops` showed "None / None" for latency
  before any call had been answered. The fix added a test that went red in
  CI: its stand-in usage left out fields the real gateway always sends, and
  the local run hid the failure behind `tail -1`, which showed the backfill's
  print line instead of the test result. Missing fields now render as
  dashes, and test results are now read from the `OK`/`FAILED` line.

  Once the keys were set in Render, both services still showed export off.
  The code required `LANGFUSE_PROJECT_ID`, while Langfuse's own setup uses a
  public and secret key pair. It now accepts either, adds `https://` to a host
  given without a scheme, and `/ops` names any setting still missing.

  Running the backfill took several tries, because it read keys only from the
  shell and only from the folder it was run in. It now also reads a
  git-ignored `.langfuse.env` from the current folder or from the checkout
  that holds `--runs-dir`. A blank value set in the shell no longer hides the
  file, and a failed run names the files it checked.

  First real export, 2026-12-11: Langfuse accepted 3,337 spans and 45 scores,
  status 200. Reading them back confirmed they arrived, not just that they
  were accepted: B run 1 holds TOOL, GENERATION and AGENT observations, and
  all 45 scores are there by id with the scorer's values. The old read
  endpoints (`/traces`, `/scores`) return 410 since 2026-11-16, so the check
  used `v2/observations` and `v3/scores`.

  A second run of the backfill, minutes later, stored every span of the 9
  traces twice: B run 1 shows 2,214 rows for 1,107 span ids. The ids were
  stable on purpose, but Langfuse's OpenTelemetry ingestion does not
  deduplicate on them. Scores were unaffected; they are overwritten by id.
  The backfill now asks Langfuse first and sends nothing if the traces are
  already there, unless `--resend` is passed. The duplicates remain until
  the 9 traces are deleted in Langfuse.
- **2026-12-11 (demo buttons).** The owner reported that the sandbox
  buttons did nothing on the live site. In Chrome, every POST was refused
  with "Requests must come from this site's own pages". The pages sent
  `Referrer-Policy: no-referrer`, which makes browsers send `Origin: null` on
  form posts, so the strict Origin check refused them. Every live check had
  used curl with an explicit Origin header, and so had the CI smoke test,
  which is why this shipped in phase 2 and went unnoticed. The policy is now
  `same-origin`: the site's own posts carry its real Origin, and nothing is
  sent to other sites. A test pins the header, and the fix was checked by
  clicking the button in a real browser.
- **2026-12-11 (demo, phase 3, uploads).**
  - **First test run: 2 of 22 new upload tests failed**, both in the tests.
    "USDC" as a vendor name is refused as shorter than 6 characters before
    the public-text check runs, so the test now uses "Accounts Payable" and
    "USDC Treasury" for that check. The audit query returned `sqlite3.Row`s.
    Two phase-2 tests asserted the old "the agent is running" wording, which
    became "your sandbox is busy", since uploads now hold that state too.
  - **Mutation run: 26 of 29 caught.**
    - Not scrubbing the untrusted lines was missed: no test put a vendor name
      or an email in them. Added one.
    - Skipping the sandbox's own busy check on upload was missed, because
      the global work slot also refuses. It is not redundant: a reset holds
      no slot. Added a test for an upload during a reset.
    - Not escaping the file name in the upload list is equivalent (see the
      demo section).

    Re-run: 28 of 29.
  - **0.1 CPU (`docker run --cpus 0.1`): the planned 20 s gate timeout
    refused every upload.** Measured:
    - gate ~23 s;
    - rebuild ~50 s;
    - boot 150 s against 130 s for phase 2.

    Profiling showed about 85% of the gate is imports (pypdf, pydantic, the
    tool layer). Precompiling the app's bytecode did not change it. The
    timeouts are now 60 s and 120 s, and the upload page says an upload takes
    about a minute. Not done: one process for gate and rebuild would save
    about 20 s, at the cost of the gate's no-file-writes limit.
  - **CI.** The new smoke step's check that `truth.json` is gone was first
    written as `! docker exec ... test -e`. Under `bash -e` a line starting
    with `!` never fails the step, so it checked nothing. Rewritten as a
    positive test and run against a negative control. The `gateway-image`
    job's `! grep` lines have the same weakness; left for a separate change.
  - **Stated decisions:**
    - two sandbox kinds, all invoices (default) or none;
    - adversarial invoices keep their own ids (`ADV-00NN`), so in the full
      sandbox they add invoices for real vendors;
    - a rebuild drops earlier approvals and agent drafts;
    - the sample pack is copied out at boot, before the structured records
      are deleted.
- **2026-12-11 (keep-alive).** The GitHub Actions keep-alive
  (`*/5 2-18 * * *`, pinging the demo's `/healthz`) never fired on schedule.
  A manual run passed, the workflow was active on the default branch, and nine
  hours later there were still zero scheduled runs. The demo was cold, taking
  33 s to answer. GitHub runs schedules on a best-effort basis. The workflow
  was removed. Two cron-job.org jobs now ping the demo and the gateway every
  5 minutes, from 09:00 to 22:59 IST. The window keeps both services inside
  Render's 750 free hours. After the switch, both answered in 0.55 s.
