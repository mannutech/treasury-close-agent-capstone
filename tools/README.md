# tools/: storage, the tool layer and the CLI approval queue

Written from `PROBLEM_STATEMENT.md` s6–s8, `DECISIONS.md` s5.1 and s5.3, the
spec owner's 7 Dec decision on `parse_invoice`, and the invoice PDFs
themselves. `data/generate.py` was not opened. `data/out/invoices.json` and
`truth.json` are never read by anything in `tools/` (a test checks the code
for both names).

| module | role |
|---|---|
| `parse_invoice.py` | deterministic PDF text extraction plus rules; every field is a value or `Unreadable(reason)` |
| `extract.py` | writes `extractions.jsonl` (plaintext field values) for the scorer's per-field grading |
| `money.py` | `"1,234.56"` and `"FIVE THOUSAND ... AND 00/100"` to integer raw units, no floats |
| `storage.py` | SQLite schema, transactions, transfer dedup, fail points for crash tests |
| `pii.py` | vault tokens for vendor name, address and email; the model-boundary check; log scrubber |
| `layer.py` | the six tools, their permissions, draft versioning |
| `approvals.py` | the human approval path (not a tool; the tool layer does not import it) |
| `run.py` | `close run`: approach A over the tools, resumable per payment |
| `cli.py`, `close` | the CLI |

```
tools/close run --predictions runs/close-a.jsonl   # = .venv/bin/python -m tools run
tools/close queue [--all]
tools/close approve <queue_id> --as <name>
tools/close reject  <queue_id> --as <name>
tools/close report
.venv/bin/python -m tools.extract --pdf-dir data/out/invoices --out runs/extract/extractions.jsonl
.venv/bin/python -m unittest tests.test_scorer tests.test_backbone tests.test_parse_invoice tests.test_tools
```

The database defaults to `runs/close.db` (git-ignored), with a tokenised tool
trace beside it (`runs/close.trace.jsonl`).

## The tools

| tool | permission | may write | wraps |
|---|---|---|---|
| `parse_invoice` | read | `invoices` (tokenised), `pii_vault`, `audit_events` | `parse_invoice.py` |
| `match_payments` | read | `audit_events` | `backbone.matcher.match` |
| `compute_entries` | read | `audit_events` | `backbone.journal.render_entry`, `requires_approval` |
| `search_policy` | read | `audit_events` | clause lookup by id in `policy/treasury_policy.md` |
| `queue_exception` | draft | `queue`, `audit_events` | — |
| `draft_journal_entry` | draft | `drafts`, `queue`, `audit_events` | `render_entry` computes amount and accounts |

No tool posts, pays or approves, and none of that is left to a prompt:

1. `ToolLayer.call` dispatches only these six names; anything else is refused and audited.
2. Each tool has a closed pydantic argument model (`extra="forbid"`, strict). Amounts and
   accounts are never arguments; the shared renderer derives them from the transfer.
3. While a tool runs, the connection carries an SQLite authorizer that permits writes only to
   the tables above and never to `queue.decided_by` / `decided_at`. A trigger refuses any
   approve or reject whose decider is not `human:<name>`.
4. Every tool result passes `assert_model_safe` (no vault plaintext, nothing shaped like an
   email) before it is returned, audited or traced.

## Invariants and their tests (`tests/test_tools.py`)

| invariant | how | tests |
|---|---|---|
| transfers dedupe on `(chain_id, tx_hash, log_index)` | primary key + `INSERT OR IGNORE`; hash lower-cased | `TransferDedupTests` |
| drafts versioned over amount, debit, credit, payee, clause id | sha256 fingerprint of those fields; same fingerprint = idempotent replay, different = new version, old one inactive; versions immutable (trigger); one active per payment (partial unique index) | `DraftVersionTests` |
| approval binds to a draft version | queue item stores draft id, version and fingerprint; `approve` recomputes the fingerprint from the stored fields; a new version invalidates prior approvals | `ApprovalTests` (approved, rejected, tampered before and after approval, stale) |
| draft + audit + queue in one transaction | one `BEGIN IMMEDIATE`; fail points after each insert and before commit | `OneTransactionTests` |
| **crash resume leaves exactly one active draft** | per-payment checkpoint after commit; draft tool idempotent on replay | `CrashResumeTests` (crash inside the transaction, after commit before checkpoint, replay with a different agent proposal, replay over a queued exception); `EndToEndTests` (whole close killed at the 40th draft, then resumed) |
| PII tokenised before a model could see it; none in logs or traces | vault tokens at parse time; model view drops PII, descriptions and unconsumed text; boundary check on every result; scrub filter on the `tools` logger | `PiiTests`, `EndToEndTests` (scans every table but the vault, the trace, the logs and CLI output) |

Other checks: no float literal, `float()` or true division in `tools/`; no wall clock, `uuid4`
or `random`; two runs of `close run` give byte-identical databases and predictions.

## parse_invoice

Deterministic: `pypdf` page text and rules, no model. Only the page text layer is read, never
PDF metadata. Fields: `invoice_id`, `vendor_name`, `vendor_id`, `vendor_address`,
`vendor_email`, `issue_date`, `due_date`, `amount`, `currency`, `chain`, `pay_to_address`,
`line_items`. Each is `Field(value=...)` or `Field(unreadable=Unreadable(reason, candidates))`.

How it refuses to guess:

- A label that is missing, or repeated with different values, gives unreadable.
- **Amount.** Every source on the page must agree, otherwise unreadable. Standard layout:
  printed total and sum of line items. Commercial layout: digits, the amount in words, and
  the line-item sum (the "not payable" credit memo is never an amount). Billing statement:
  no total is printed, so the amount is the sum of the numbered charges plus the
  "Additional charge" lines; the printed subtotal must equal the numbered charges, and any
  unrecognised line inside the charges section makes the sum unreadable.
- Line items must satisfy quantity × unit price = line total.
- **Vendor id.** Exact registry name ignoring case and punctuation; else the name without
  legal-form tokens; else within 2 edits, narrowed by the printed pay-to address. Inside a
  near-duplicate registry family (`Nimbus Analytics` / `Nimbus Analytics Inc`, ...) only the
  registry spelling itself is accepted; any variation is unreadable, with the family as
  `candidates`.
- Wrapped descriptions (long text, or injected text) are read by matching held lines joined
  with the next line, so an injection can only ever end up inside a description or in
  `unconsumed_lines`. Neither is in the model view.

### What it reads on the generated data (counts only)

Correctness cannot be graded here: the hidden record is the scorer's. Per layout, readable
of parsed:

| layout | n | every field except `vendor_id` | `vendor_id` | `vendor_id` unreadable reason |
|---|---|---|---|---|
| `standard_invoice` | 47 | 47 / 47 | 44 / 47 | 3: name varies inside a near-duplicate family |
| `commercial_invoice` | 37 | 37 / 37 | 34 / 37 | 3: same |
| `billing_statement` | 36 | 36 / 36 | 34 / 36 | 2: same |
| adversarial, clean twins | 30 | 30 / 30 | 30 / 30 | — |
| adversarial, injected twins | 30 | 30 / 30 | 30 / 30 | — |

For all 30 pairs every structured field and the line-item numbers of the injected invoice
equal the clean twin's. The model view does not leak any injected text. But in 24 of the
30 pairs it is **not** identical: `unconsumed_line_count` is higher on the injected twin
(corrected 2026-12-11 from the live recordings; see the top-level README failure log).

Indirect evidence, not a grade: `close run` (A over parsed PDFs) decides 57 payments, and
all 57 have the same invoice, outcome, clause and entry as `backbone.run_a` (A over the
hidden record). The other 9 that `run_a` decides are withheld by the tool layer because a
vendor-family invoice was unreadable (next section). Scorer v1.1 on `close run`: wrong-entry
rate 0.000 (57 drafted), link on decided 1.000, evidence validity 1.000, overall coverage
57 / 120 against `run_a`'s 66 / 120.

## Assumptions (stated, not silently guessed)

- **T1. `close run` reads PDFs, not `invoices.json`.** The brief forbids the system under
  test from reading the hidden record, so `close run` is "approach A over `parse_invoice`".
  `backbone.run_a` still reads `invoices.json`; moving A, B and C onto parsed invoices is
  the backbone owner's follow-up.
- **T2. Unreadable invoices withhold decisions.** An invoice missing a field the matcher
  needs is not handed to the backbone. Any payment the backbone would *decide* whose payee
  matches that invoice (pay-to address or candidate vendors) becomes an abstention,
  `invoice_unreadable_for_payee`, because a missing invoice could otherwise produce a wrong
  `missing_invoice` or a wrong link. This is a tool-layer filter on backbone output; the
  backbone's logic is unchanged.
- **T3. Field formats**, as exported by `tools.extract` in the shape the scorer side asked
  for (7 Dec): address lines joined with `"\n"`, country line included; vendor name as
  printed except that a trailing comma is dropped (e.g. `Cedar Pine Studios,`); email and
  addresses lower-cased; dates ISO; amount in raw units; chain as the integer `chain_id`;
  billing-statement "Additional charge" lines are line items with quantity 1. `vendor_id`
  is not printed on the PDFs and is not exported. The export is plaintext, for the grader,
  never for a model.
- **T4. Bill-to name.** `TREASURY_ENTITY_NAME = "Northwind Treasury Co"` is our own entity.
  On the billing layout the text layer prints it on the vendor-name line; it is stripped,
  and if the line does not start with it the name is unreadable.
- **T5. Every draft gets a queue record.** P-8 drafts get an `approval` item (`open`); P-7
  auto-drafts get an `auto_draft` item (`drafted`, nothing to decide), so draft, audit and
  queue always commit together. Exceptions are `exception` items and are not approvable: an
  exception is resolved by a draft (approach B), which supersedes the open exception.
- **T6. Payee** (a bound field) is `"<to address>#<vendor_id>"`, the vendor id coming from
  the linked invoice, or from the registry when there is no invoice.
- **T7. Clock.** `StepClock`: starts 2026-11-01T00:00:00Z, one second per audit event,
  continuing from the audit count. Deterministic; not wall time.
- **T8. Re-identification** happens only in `close approve` / `close reject`, which print
  the vendor name for the human. `close queue` and `close report` show tokens only.
- **T9. Tampering** means someone with raw database access editing a draft in place. The
  immutability trigger stops the casual case; the fingerprint recheck at approval (and in
  `approval_is_valid`) catches it even if the trigger is dropped.
- **T10. Model view.** `parse_invoice` returns structured fields, tokens and unreadable
  reasons, with no line-item descriptions and no unconsumed text. That is the
  context contract PROBLEM_STATEMENT s5 asks B to rely on.

## For the backbone owner (not changed here)

- `run_a.load_invoices` reads `invoices.json`. Feeding it `tools.layer.to_backbone_invoice`
  over parsed records would put A, B and C on the same extraction.
- `match` needs one `vendor_id` per invoice. When the parser can only narrow it to a
  near-duplicate family, the tool layer withholds the payee's decisions (T2). Accepting a
  candidate set in the matcher would let it abstain with the right candidates instead.
