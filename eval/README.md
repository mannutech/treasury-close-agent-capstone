# eval/: the scorer and the predictions interface

`eval/scorer.py` was written from `PROBLEM_STATEMENT.md` sections 3.5 and 9 and
`DECISIONS.md` section 5 **before any approach existed**, without reading
`data/generate.py` or `backbone/`. Its tests (`tests/test_scorer.py`) use
hand-built fixtures only: no network, no model, no generated data.

This file defines the one interface every approach (A, B, C) must write.

## predictions.jsonl

One JSON object per line, one line per payment, one file per run. Blank lines
are ignored. Extra keys are ignored; the ten fields below are required.

| field | type | meaning |
|---|---|---|
| `payment_id` | string | `"tx_hash:log_index"`, exactly as in `truth.json` |
| `invoice_id` | string or null | predicted invoice. `null` means "no invoice on file" |
| `outcome` | one of the six classes, or null | `matched`, `partial`, `duplicate`, `overpayment`, `chain_mismatch`, `missing_invoice` |
| `abstained` | boolean | `true` = the approach made no decision on this payment |
| `cited_tx_hashes` | list of strings | transactions the explanation relies on |
| `cited_clause` | string or null | policy clause id applied, e.g. `"P-2"` |
| `cited_invoice_fields` | list of strings | invoice record fields the claim relies on, e.g. `["amount", "pay_to_address"]`. Names from PROBLEM_STATEMENT s3.2, exact spelling. Empty when `invoice_id` is null |
| `entry` | object or null | the drafted journal entry (below), or `null` if none was drafted |
| `explanation` | string | free text, for the judge. The scorer does not read it |

`entry` is `{"debit_account": str, "credit_account": str, "amount_raw": int, "currency": str}`.
`amount_raw` is an **integer** in USDC base units (6 decimals). A float, even `1.0`,
or a boolean is rejected as a schema error, not coerced.

```json
{"payment_id":"0xabc:3","invoice_id":"INV-0042","outcome":"matched","abstained":false,"cited_tx_hashes":["0xabc"],"cited_clause":"P-7","cited_invoice_fields":["amount","pay_to_address"],"entry":{"debit_account":"accounts_payable","credit_account":"treasury_usdc","amount_raw":1234560000,"currency":"USDC"},"explanation":"..."}
{"payment_id":"0xdef:0","invoice_id":null,"outcome":null,"abstained":true,"cited_tx_hashes":[],"cited_clause":null,"cited_invoice_fields":[],"entry":null,"explanation":""}
```

Rules the scorer enforces (violations raise `PredictionSchemaError`, exit code 2):

- An **abstained** row must have `invoice_id`, `outcome` and `entry` all `null`.
  An abstention is "no answer", never a `null` answer (see below).
- A **decided** row (`abstained: false`) must have an `outcome`. `invoice_id: null`
  is a legitimate decision there ("no invoice", the `missing_invoice` case).
- `payment_id` may appear at most once per file.
- A payment with no row at all is treated as not decided and listed under
  `integrity.missing_prediction_rows`. A row for a payment that is not in the
  truth is listed under `integrity.unknown_payment_ids` and not scored.

## What is measured (PROBLEM_STATEMENT s9, DECISIONS s5)

| metric | definition as implemented |
|---|---|
| Exact invoice link | decided row whose `invoice_id` equals truth; correct `null` counts. Denominator is **all** payments in the slice, so abstentions and missing rows are misses. `accuracy_on_decided` is reported beside it |
| Classification | per-class precision, recall, F1 over the six classes, plus macro-F1. Scored independently of the link: right class with wrong invoice is correct here and wrong above |
| Coverage / abstention | decided, abstained and missing shares, reported as their own block, never folded into accuracy |
| Wrong-entry rate | drafted entries (rows with a non-null `entry`) whose debit, credit, amount or currency differs from `expected_entry`, over all drafted entries |
| Evidence validity | per decided row, all three legs: (tx) every cited hash is a payment in the truth and the payment's own `tx_hash` is among them; (clause) `cited_clause` equals the truth's `policy_clause`; (invoice field) see assumption 8. Each leg is also counted on its own: `tx_valid`, `clause_valid`, `invoice_field_valid` |

### Slices: the headline versus the description

The pre-registered claim is **B beats A on the abstain slice, with the wrong-entry
rate no worse**. The slice is the truth records with `is_abstain_case: true`.

The output has two top-level blocks and keeps them apart:

- `headline`: the abstain slice. The only block that carries the claim.
- `description.overall` and `description.non_abstain_cases`: overall figures,
  reported for context, labelled "not the claim" in both the JSON and the table.

### Multiple runs

`--predictions` takes one file per run. Each metric is reported as
`{median, min, max, n_defined}` over the runs. A single run is flagged
`single_run: true` and the summary prints "SINGLE RUN: not reportable". Undefined
values (a rate with a zero denominator) are skipped in the median and counted in
`n_defined`; they are never silently turned into 0.

## Usage

```
python -m eval.scorer --truth data/out/truth.json \
    --predictions runs/a/1.jsonl runs/a/2.jsonl runs/a/3.jsonl runs/a/4.jsonl runs/a/5.jsonl \
    --approach A --out runs/a/result.json

python -m unittest tests.test_scorer -v      # from the repo root, stdlib only
```

Result JSON: `{approach, scorer_version, n_runs, single_run, runs: [...], aggregate: {...}}`.
Every per-run result carries `headline`, `description`, `integrity` and `not_scored`.
Output is deterministic: same inputs give byte-identical JSON (`sort_keys`), and
the order of rows in a predictions file does not matter.

## Assumptions (not in the spec; stated rather than guessed silently)

1. **Abstention is not a null link.** Counting an abstained row's `invoice_id: null`
   as correct on a `missing_invoice` payment would reward abstaining. It is a miss.
2. **"Flagged" is derived, not a field.** The schema has no routing flag, to stay
   minimal. A drafted entry counts as flagged when the *prediction* says it is
   not `matched`, or its `amount_raw` is **above** 10,000 USDC (P-8). That is what
   the approval gate would see. `unflagged_wrong` counts wrong entries that
   would have skipped the queue; the target is 0. Exactly 10,000 USDC is not flagged.
3. **Currency is part of the entry.** A wrong currency is a wrong amount.
4. **Evidence universe.** "The cited tx exists" means it is a `tx_hash` of some
   payment in `truth.json` (the scorer never reads the chain feed). Hash case is
   ignored. Citing extra existing transactions is allowed (a duplicate should
   cite the original).
5. **Clause correctness is judged against `policy_clause` in the truth**, not
   against the model's own outcome, so a consistently wrong answer stays wrong.
6. **Macro-F1 averages the classes that have support or predictions.** A class
   with neither is undefined, not zero. `macro_f1_classes_counted` says how many
   counted; on a small slice it can be below 6. A class that is predicted but
   never true counts as F1 = 0.
7. `truth.json` is a top-level JSON list of records.
8. **Invoice-field citation is judged on the name, against the predicted link.**
   The valid names are the twelve fields of the invoice record in PROBLEM_STATEMENT
   s3.2 (`invoice_id`, `vendor_id`, `vendor_name`, `vendor_address`, `vendor_email`,
   `issue_date`, `due_date`, `amount`, `currency`, `chain`, `pay_to_address`,
   `line_items`), matched exactly: no case folding, no sub-paths such as
   `line_items[0]`. A row that links an invoice must cite at least one, and every
   name it cites must be valid. A row with `invoice_id: null` has no invoice to
   cite and must cite nothing. The leg follows the *predicted* link, not the
   truth's: a wrong link is already punished under exact link, and this leg asks
   only whether the citation fits the claim actually made. The scorer never reads
   the invoice records, so it cannot check that a cited value supports the claim;
   `not_scored` says so.

## Gaps

- **Invoice-field values are not checked.** Only the cited field *names* are
  (assumption 8). Whether the cited value actually supports the claim is for the
  explanation judge.
- The explanation judge and the safety, efficiency and PII metrics are out of
  scope here (separate components).

## Failure log entries (for the top-level README, which does not exist yet)

- **2026-11-29.** First draft of the multi-run tests could not tell a median from
  a mean: with runs scoring 1.0/0.75/0.5 and 1.0/0.5 both give the same value, so
  swapping `statistics.median` for `statistics.mean` left all 70 tests green. Found
  by mutation-testing the scorer (14 deliberate breakages, 13 caught). Added a
  run set scoring 1.0/1.0/0.5, where median is 1.0 and mean is 0.833; all 14 caught.
- **2026-11-29.** `pytest` is not installed in the repo's `.venv` and the machine has
  no network assumption in this repo's rules, so the tests use stdlib `unittest`
  and run with `python -m unittest tests.test_scorer`.
- **2026-11-30.** Scorer v1.0 could not score the invoice-field leg of evidence
  validity (DECISIONS s5): the predictions schema had no field for it, so a claim
  citing no invoice data at all could still count as valid. Added
  `cited_invoice_fields` (scorer v1.1) before any approach emitted predictions, with
  9 new tests written first and seen failing (16 failures and errors, all on the
  missing field or metric) before the change.
