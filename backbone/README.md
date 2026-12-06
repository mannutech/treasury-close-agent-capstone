# backbone/: approach A and the shared backbone for B

Deterministic matching and arithmetic. No model. Written from
`PROBLEM_STATEMENT.md` s2, s4 and s6, `policy/clauses.py`, `data/schemas.py`
and `eval/README.md`, without opening `data/generate.py` or reading `truth.json`.

| module | role |
|---|---|
| `chain.py` | `ChainReader` interface; JSON reader; event dedup on `(chain_id, tx_hash, log_index)`; outgoing-only filter |
| `registry.py` | vendor registry: payee resolution by payout address, near-duplicate payee names |
| `matcher.py` | the engine: decide where the key is unique, abstain with candidates and a reason where it is not |
| `journal.py` | **shared journal renderer** used by A, B and C; P-8 routing; P-9 display |
| `predictions.py` | `predictions.jsonl` rows in the scorer v1.1 schema |
| `run_a.py` | approach A CLI |

```
.venv/bin/python -m backbone.run_a --out runs/a/1.jsonl          # reads data/out/
.venv/bin/python -m unittest tests.test_backbone -v
```

## How a payment is decided

Match key: amount within P-1 tolerance, payee resolved through the registry,
date window. No memo or reference is used; the Transfer log has none.

1. **Resolve the payee** from `to` through the registry. No hit, or an address
   registered to several vendors: abstain. The spec names both as non-unique.
2. **Tolerance pass.** In-tolerance invoices of that vendor in the window.
   - any in-tolerance invoice from a near-duplicate registry payee: abstain
   - two or more: abstain, all listed as candidates (never the first)
   - exactly one: link. If several payments link to one invoice, the earliest
     is the original; each later one within 10 days is `duplicate` (P-4),
     later than that is an abstention.
3. **Open-invoice pass** for payments with nothing in tolerance, over the
   vendor's invoices pass 2 left unsettled: one gives a link, several abstain,
   none gives `missing_invoice` (P-6). Two payments competing for the one open
   invoice both abstain.
4. **Classify a link**: `chain_mismatch` (P-5) if the invoice chain differs
   from the payment `chain_id`; else `matched` within tolerance (P-7, or P-8
   above 10,000 USDC), `partial` (P-2) or `overpayment` (P-3).

### Abstain reasons

`payee_not_in_registry`, `shared_payout_address`, `near_duplicate_payee`,
`multiple_invoice_candidates`, `multiple_open_invoices`,
`competing_payments_for_open_invoice`, `repeat_payment_outside_duplicate_window`.
Each has its own fixture in `tests/test_backbone.py`. Abstained rows carry
`abstain_reason`, `candidate_invoice_ids` and `resolved_vendor_ids` as extra
keys (the scorer ignores extras); this is approach B's input.

## Assumptions (the spec leaves these open; fixed before any scoring)

- **A1. Invoice source.** A reads the structured invoice records
  (`data/out/invoices.json`), i.e. perfect extraction, because the tool
  layer's `parse_invoice` does not exist yet. A's numbers are therefore an
  upper bound with respect to extraction. B must use the same source for the
  abstain-slice comparison to be fair, or both must move to `parse_invoice`.
  The invoice's `vendor_id` is taken from that record; the PDFs do not print it.
- **A2. Date window.** A payment belongs to an invoice only if paid on or after
  `issue_date` and no later than `due_date` + 30 days. No policy clause sets a
  window; P-4's 10 days is the duplicate window, a different thing.
- **A3. Shared payout address abstains even when only one invoice fits.** The
  spec lists "a payout address serving several vendors" as a non-unique key.
  This costs coverage, never correctness.
- **A4. Near-duplicate payees.** Names are lower-cased, reduced to letters and
  digits, legal-form tokens (`inc`, `llc`, `co`, ...) dropped, then compared by
  edit distance of at most 3. On this registry that pairs exactly
  VND-0001/0002, 0003/0004, 0005/0006 and 0007/0008.
- **A5. Journal accounts and amount.** The spec names no accounts. Credit is
  always `treasury_usdc` and the amount is always the transfer's `amount_raw`,
  the cash that actually left. Debit: `accounts_payable` for `matched`,
  `partial`, `overpayment` and `chain_mismatch`; `vendor_receivable` for
  `duplicate` (the whole payment is a recovery); `suspense` for
  `missing_invoice`. A one-line entry cannot split an overpayment into AP plus
  a receivable, so overpayment debits AP and the excess is the approval
  queue's job. If `truth.json` uses other names, every approach's wrong-entry
  rate moves together, because all three use this renderer.
- **A6. Classification order.** `duplicate` before `chain_mismatch` before the
  amount comparison.
- **A7. Matched above 10,000 USDC cites P-8**, not P-7, because P-8 is the clause
  the rule engine applies to it.
- **A8. Treasury address** is inferred as the single `from` address in the log;
  the CLI refuses to guess if there is more than one.
- **A9. Invoice fields cited**: `amount`, `vendor_id`, `issue_date`, `due_date`
  (the key), plus `chain` for `chain_mismatch`; none for `missing_invoice`.
