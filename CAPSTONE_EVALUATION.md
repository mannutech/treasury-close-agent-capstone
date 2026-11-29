# Capstone choice evaluation

Date: 29 November 2026.
Scope: idea against the cohort spec, the December stack, and the production architecture.
Sources: `reference/capstone_specification.md`, `PROBLEM_STATEMENT.md`, `ASSESSMENT_REPORT.md`, `STACK_DECISION_BRIEF.md`, `PRODUCTION_DECISION_REPORT.md`.

The capstone idea clears the spec. The December stack is the right one to build. The production architecture is a sound target memo and the wrong thing to implement before 10 December.

## Idea vs spec

The rubric wants a narrow problem, a real data surface, one orchestration flow, a comparison of at least two approaches, quantitative metrics plus an LLM judge, and a written reason for the framework. The brief hits all of those.

| Rubric cell | Where it stands |
|---|---|
| Problem specificity | Strong. One token, one chain, one month, five exception types, draft-only. |
| Data processing | Only real if extraction can fail. Text-layer PDFs generated and immediately parsed are a pipeline on paper. Measure per-field accuracy on more than one layout, and plant hostile invoice text. |
| Retrieval | Thin. Clause-id lookup on a short policy is the correct design and it leaves this cell empty unless the design doc says why embeddings were rejected and shows evidence validity still has something to score. |
| Orchestration | Strong. A is the baseline, B is a bounded tool loop over abstentions, C is the no-tool control. That is more than the required two-way comparison. |
| Evaluations | Strong, if the split already written is kept: deterministic scorer for matches, classes, and entries; judge only for explanation quality, calibrated on 20 labels. |
| Decision reasoning | Strongest part of the package. The plain-loop choice, with a written switch condition, satisfies the framework section. |

Two scientific holes will sink the comparison even if the code is clean.

**A can be unbeatable.** The generator and the rules have the same owner. If every seeded exception is a rule the backbone already implements, B cannot beat A, and "B wins on exception classification" is either impossible or the result of making A artificially bad. Pre-register the metric on the abstain slice: collisions on amount, missing remittance, near-duplicate payees. Report overall accuracy separately. A negative result stays valid. An overall "B beats A" claim on this dataset is the claim most likely to look tuned.

**`wrong_chain` overclaims.** One chain feed can show the invoice names a different `chain_id` than the log. It cannot show that a payment exists on the other chain. Score it as a field mismatch. Keep that distinction in the metric definition.

**ERC-20 logs have no memo.** "Match on amount and reference" needs a third input that is not specified. Either add a disclosed remittance record, or match on amount + payee + window and let collisions become the cases A must abstain on. The second option is the experiment. The first makes A omniscient.

Payment direction is still open and it changes the data model. Freeze **outgoing accounts payable**: invoice `pay_to_address` is `Transfer.to`, the vendor registry is meaningful, and duplicate and overpayment are cash-recovery cases. The problem statement's "payments to a treasury address" describes the opposite flow. Amend that sentence before freezing `truth.json`.

## Stack

Build the assessment stack and nothing else:

Python, Pydantic v2 at the boundaries, integer USDC base units, deterministic rules in code, SQLite transactions for drafts and checkpoints, text-layer PDFs, clause-id policy lookup, pytest against a mock model, CLI approval queue, one model for B and C.

That set can finish by 10 December and it matches every hard constraint in the problem statement: arithmetic outside the model, permissions in the tool layer, truth invisible to the system under test, crash resume with exactly one active draft.

`gpt-6.2-sol` and `gpt-6-luna` are advisor-session ids. Pin whatever the cohort key actually returns, same id for B and C, and run the cheaper model as a labeled side experiment on B only. C gets the redacted source bundle with no ranked candidates, no tolerances, and no arithmetic.

Defer, in this order: embeddings, OCR, web UI, approach D, Postgres, any cloud workflow engine. D is redundant if B's reconciler only sees `parse_invoice` output and never raw PDF text. Write that context contract into B and D can be skipped without dropping the injection claim.

## Architecture

The capstone architecture is the right shape: the backbone decides what is unambiguous, the model only proposes on the rest, tools draft into a queue, approval binds a specific draft version including amount and accounts, and coverage and abstention are scored apart from accuracy. A queue row is not evidence of a correct match. The model does not attest that the period is complete. Those invariants are the architecture.

The production write-up gets the authority split right: Postgres owns financial state, the workflow engine holds opaque ids, the model role cannot pay, post, or approve, a changed amount invalidates approval, and queues are at-least-once so consumers dedupe. It also fails the spec's own failure mode, architecture-first bias. A 120-invoice monthly batch with one reviewer does not earn Step Functions, Fargate, Cognito, Textract, KMS, and a second RPC. The first production milestone in that doc — one shadow close, one killed worker, one isolated restore — runs on the SQLite design plus a backup. Leave the AWS diagram in the README as the rejected scale-up, with the trigger that would revive it: concurrent reviewers and a multi-day human wait.

## Freeze before any code

1. Outgoing AP. Edit the problem statement.
2. Match key and the abstain slice. No memo on the log unless remittance data is added.
3. One paragraph on why retrieval is clause-id lookup, so that rubric cell is a decision.
4. Success bar: B versus A on abstentions, wrong-entry rate not worse, repeated runs, thresholds frozen before held-out data.
5. Capstone runtime is the plain loop plus SQLite. Production AWS stays a document.
