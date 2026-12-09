# Productionisation plan: month-end close agent

Status: **plan, 10 Dec 2026.** Nothing here is built or deployed. It is the first step toward running the capstone on real treasury data.

**Headline.** Ship **A (rules only) first.** It is a complete, safe production starting point. On the capstone data it decides 57 of 120 payments with 0 wrong entries and abstains on the rest (`tools/README.md`, README "Results so far"). B (the bounded agent on abstentions) is enabled later, and only if two things hold: the pre-registered capstone claim, and a shadow re-test on real abstentions. The model never approves, pays or posts at any phase.

## How to read this

- Every claim points to a repo file or a capstone measurement.
- `[PLACEHOLDER: …]` marks a capstone result that was not final when this was written. B and C live runs (3 per arm, DECISIONS s8 amendment) are still running. Fill these in from `runs/eval/report.md` once the runner finishes. Do not guess them.
- Two inputs are local working notes, git-ignored (`.gitignore`), and live only in the main checkout:
  - `PRODUCTION_DECISION_REPORT.md`: the 29 Nov target architecture agreed by three reviewers. Cited below as **PDR**.
  - `STACK_DECISION_BRIEF.md`: the superseded options brief.

  Commit the PDR, or attach it to this plan, before the team reviews.
- **Reference implementation.** A sibling project, `aiengg-evals-lab` (`deploy/DESIGN.md`), already packages an agent for AWS. It has a gated release pipeline, an LLM gateway, scoped per-hop tokens, a signed tool registry, a local stack with stand-ins, and a monitoring plan. Where this plan borrows a pattern from it, the text says **[evals-lab]**.
  - That stack is "built and tested on one machine … not yet deployed to AWS" (its `DESIGN.md`, "What is not done"). It shows a working shape, not proven production behaviour.
  - Do not copy three of its cost-saving choices: Fargate in public subnets with no NAT, a shared key plus an unverified email as identity, and LangSmith as a tracing processor. Each conflicts with PDR's private subnets, SSO, and keeping data processors to a minimum.

## Guarantees that must survive productionisation

All six exist and are tested in the capstone. In production each becomes a **release gate at 1.0**, not a best effort. This is the evals-lab rule that "security and execution gates stay at 1.0" (`deploy/evals/gates.json`).

| Guarantee | Where it lives today | Production enforcement |
|---|---|---|
| Integer money, no floats | `tools/money.py`, `CHECK typeof(amount_raw)='integer'` in `tools/storage.py`, AST no-float tests | Postgres `BIGINT`/`NUMERIC(38,0)` columns, plus the same AST tests in CI |
| Model never does arithmetic or matching | `backbone/matcher.py`, `backbone/journal.py` (shared renderer). B's proposal schema has no amount or account (`test_model_cannot_supply_an_amount`) | Unchanged code. The gateway-side schema refuses amount or account fields |
| Permissions in the tool layer | Six tools, closed Pydantic args, SQLite authorizer (`tools/layer.py`), `human:` trigger (`tools/storage.py`) | Postgres roles and grants per service, plus scoped short-lived tokens per hop **[evals-lab]** (`deploy/shared/tokens.mjs`) |
| No tool posts, pays or approves | `tools/README.md` "The tools"; `tools/approvals.py` is not importable from the layer | No service identity holds ERP-post or wallet-sign rights. The ERP handoff is a draft-only file or API (PDR "Review and export") |
| Approval bound to a draft version | sha256 fingerprint over amount, debit, credit, payee, clause (`tools/layer.py` `BOUND_FIELDS`); `ApprovalTests` (approved, rejected, tampered, stale) | Same fingerprint, stored with the SSO subject. Any material edit needs a fresh approval (PDR 3.12) |
| PII tokenised before any model | Vault tokens at parse time; `assert_model_safe` on every result (`tools/pii.py`); B's `ContextGuard`; C's fail-closed `PiiLeak` | Vault moves to a separate store that workers cannot read (PDR 3.9). A second, independent detector scans traces (the Session 7 Presidio scan) |

## 1. What carries over as-is, and what must change

| Capstone module | Carries over | Must change for production | Evidence |
|---|---|---|---|
| `backbone/matcher.py`, `registry.py`, `journal.py` | **As is.** Deterministic, integer, 10/10 mutations caught, 0 wrong entries on 57 decided | Thresholds come from finance-signed, effective-dated rule tables, not `policy/clauses.py` constants. Finance confirms assumption A2 (30-day match grace). A8 ("treasury address is the single `from` address") becomes an explicit, configured list of treasury addresses per entity | `backbone/README.md` A2, A8; `backbone/config.py` |
| `backbone/chain.py` `ChainReader` | The interface, and dedup on `(chain_id, tx_hash, log_index)` | `JsonChainReader` (synthetic log) is replaced by a **finalized-block RPC reader with a second source** for gap and dispute checks. Store block hash and a finality cursor. A reorg invalidates the affected drafts | PDR 3.4, "Chain ingestion", "How a close survives failure" step 2; DECISIONS s3.1 |
| `tools/parse_invoice.py` | Rule-based text-layer extraction that never guesses. Injected text lands only in descriptions or unconsumed lines (30/30 twins equal) | Real invoice intake goes to quarantined, versioned S3, with type and size checks and a malware scan. **OCR fallback** (Textract) is used only for scans, and an uncertain amount or payee goes to review. The parser is retuned on real vendor templates. Fix the known defect: 16 billing-statement `line_items` are confidently wrong when they should be marked unreadable | PDR "Invoice intake", "Extraction"; README failure log 2026-12-07 (extraction first real run); DECISIONS s3.3 (no OCR in the capstone) |
| `tools/storage.py` (SQLite) | Schema invariants: one active draft per payment, immutable bound fields, `human:` decider, draft + audit + queue in one transaction | **SQLite → RDS Postgres Multi-AZ.** Partial unique indexes and triggers port directly. The SQLite authorizer has no Postgres equivalent, so it becomes a per-service DB role with table grants. Original evidence goes to private S3. Audit manifests export to S3 Object Lock | PDR 3.8, "State and audit"; `tools/storage.py` docstring |
| `tools/pii.py` vault | Exact-value tokens (`<NAME_0001>`), boundary check, log scrub filter | The vault sits in the **same SQLite file** as everything else today. Move it to a segregated, KMS-encrypted store that only the reviewer service can resolve. Real free-text invoices need validation on representative samples. Unclassified text is withheld, not sent | PDR 3.9; `tools/pii.py` `reidentify` docstring; README C bullet "withheld, not sent" |
| `tools/approvals.py`, `tools/cli.py` (`close approve --as <name>`) | Version binding, tamper and stale refusal, re-identification only at approval (T8) | **CLI → internal SSO review UI and API**, with a separately permissioned service. The decider is the SSO subject, not a typed name. Add dual control above a limit if finance requires it. Add segregation of duties: the preparer cannot approve | PDR 3.12, 3.14, "Review and export"; `tools/README.md` T8 |
| `tools/clock.py` `StepClock` | Determinism for evaluation replay | Production audit needs real UTC timestamps. Replay determinism is kept by snapshotting inputs (period, finality boundary, invoice versions, registry and policy versions), not by a fake clock. AGENTS rule 8 governs data generation and evaluation, not the production audit trail | `tools/README.md` T7; PDR "How a close survives failure" step 1 |
| `agent/approach_b.py` | Bounded loop (`max_steps` 8, `max_tool_calls` 16, 2 API retries), context contract, proposals checked in code, checkpoints, returned-model logging; 22/22 mutations caught | The OpenAI client is replaced by a **live model gateway** that holds the only provider key, pins the model, refuses `latest` aliases, owns timeouts, retries and caps, and screens output **[evals-lab]** (`deploy/llm-gateway/server.mjs`). B runs as an agent worker **with no database credentials**: it calls the tool service with a scoped token, as evals-lab agents "cannot reach the database". The tool schemas offered to the model are pinned by hash in a signed registry **[evals-lab]** (`deploy/mcp-gateway/registry.json`) | README "Approach B" table; DECISIONS s2.1; `agent/approach_b.py` `CLIENT_TIMEOUT_S = 120` |
| `agent/approach_c.py` | Nothing in the product. **C is an evaluation control arm, not a production candidate.** It puts raw, injectable invoice text in context by design (README C1) | Keep it in the offline evaluation harness only | README "Approach C" C1; DECISIONS s5.2 |
| `eval/scorer.py`, `eval/runner.py`, `eval/extraction.py` | The independent scorer, median and range over repeated runs, input fingerprinting, refusal to mix inputs | Synthetic `truth.json` is replaced, for production, by **finance's adjudication** of shadow closes. The synthetic suite stays as a regression gate in CI | PDR 3.11; DECISIONS s5; README "The runner" |
| Local `.env` | — | **Secrets Manager** with short-lived identities. CI uses GitHub OIDC with a deploy role limited to `main` **[evals-lab]** (`deploy/infra/github-oidc.yaml`). Only the deploy job gets cloud credentials, after the eval jobs pass | PDR 3.15; AGENTS rule 1 |
| `requirements.txt`, `unittest` suite (323 tests across `tests/`) | All tests, run key-free | Pinned image in ECR, tagged by commit SHA and never overwritten **[evals-lab]** (`.github/workflows/deploy-tutor.yml`). The same digest is promoted dev → staging → prod (PDR "Release") | `requirements.txt`; `grep -c "def test_" tests/*.py` |
| Mock-tested loop (`OfflineMockClient`) | Mock contract tests stay the PR gate | Add a **local stack** (Postgres container, queue stand-in, scripted model) for integration tests **[evals-lab]** (`deploy/local/stack.mjs`, `fake-openai.mjs`). Release evals **refuse simulated model results** **[evals-lab]** (`deploy/evals/candidate.mjs`) | README failure log 2026-12-07 (approach B mock run) |

## 2. Gaps the capstone never exercised

The capstone was synthetic by design (DECISIONS s14 lists the limits: no OCR noise, no real vendor naming chaos, no reorgs, no adversarial humans). Each gap below needs an owner before the phase it blocks.

| Gap | Why it matters, with capstone evidence | Blocks |
|---|---|---|
| **Real vendor master data** | Payee matching resolves only through the registry (PROBLEM_STATEMENT s3.4). 8 invoices had an unreadable `vendor_id` inside near-duplicate name families, and 9 payments were withheld as a result (`tools/README.md` T2). Production needs an owned, verified registry of vendor payout addresses with change control (PDR "Matching and policy") | Phase 0 |
| **Multi-chain and confirmations** | The capstone covers one chain. `chain_mismatch` is "a field mismatch only" (P-5), because one feed cannot prove a payment on another chain (PDR, Codex row). Production needs a reader per chain, a finality depth per chain, and a coverage check before sign-off | Phase 1 |
| **Period cut-off** | Which block or timestamp closes the month, and how late invoices are handled. The match window (A2, due date + 30 days) was a capstone assumption | Phase 1 |
| **ERP handoff, draft only** | The capstone stops at the queue. Production exports approved draft batches to an ERP staging location, keyed by batch and version (PDR "Review and export"). If the ERP can't take draft-only credentials, use a file handoff | Phase 2 |
| **Recovery of duplicates and overpayments** | These are cash-recovery cases (PROBLEM_STATEMENT s2). The capstone books them to `Accounts Payable`, leaving a debit balance on the vendor (DECISIONS s5.3, a known simplification). Production needs a vendor-receivable treatment and a recovery workflow that finance owns. Reclassifying an entry does not recover cash (PDR, Claude Code row) | Phase 2 |
| **Data retention and deletion** | Immutable archives (Object Lock) conflict with deletion requests. Legal must set the boundaries (PDR "Launch blockers") | Phase 0 |
| **Access control** | Today the decider is any typed name (`close approve --as <name>`). Production needs SSO, roles (preparer, approver, operator, model owner), separation of duties, and dual control above a limit | Phase 0 |
| **Audit export** | Every decision records inputs, tool calls, evidence and model id (PROBLEM_STATEMENT s8; `audit_events`). Auditors need signed, immutable manifests per close, kept separate from CloudTrail (PDR "Operations") | Phase 1 |
| **Monitoring and alerting** | Page on: cursor gaps, the oldest unprocessed item, a failed audit export, an approaching cut-off (PDR "How a close survives failure" step 5). Write a monitoring plan **[evals-lab]** (`config/monitoring-plan.json`) with minimum sample counts, consecutive failing windows and cooldowns, marked `proposed_not_installed` until checked on real traffic | Phase 1 |
| **Cost controls** | Each close has a token budget (B's `--max-total-tokens`; C's hard cap, DECISIONS s13). Prices are not in the repo, and cost is reported as "unpriced", never 0 (README B2). Production needs a priced budget per close, enforced in the gateway | Phase 3 |
| **Model fallback when the provider fails** | On a timeout or an exhausted budget, A keeps running and unresolved cases go to humans (PDR step 4). B already turns a cap or failure into an escalation (README B5). So a fallback means **degrading to A-only**, not switching to another model untested | Phase 3 |
| **Model provider constraints** | `gpt-6.2-sol` cannot call function tools on `/v1/chat/completions` (DECISIONS s2.1). The capstone therefore runs B on `gpt-6-luna` with reasoning off. Production must re-qualify the model on the contracted endpoint, which may be the Responses API or Bedrock | Phase 3 |

## 3. Phased rollout

**A-only is a valid production starting point.** On the capstone data A is perfect on what it decides: 57 of 120 decided, wrong-entry rate 0.000, link and evidence validity 1.000. Everything else goes to a human with a reason and candidate invoices (`tools/README.md`; sibling note `session4-tools.md`, `close run` demo). If B never passes its gate, the product still delivers value.

What A-only means for workload: on the synthetic month, 63 of 120 payments (53%) are abstentions for a human to resolve. The real share is unknown until Phase 1 measures it.

### Phase 0: harden and package

- **Scope**
  - Postgres port with per-service roles.
  - Segregated PII vault.
  - Finalized-chain reader with a second source.
  - Invoice intake, with the OCR path stubbed to review.
  - Effective-dated policy tables.
  - A configured treasury address list.
  - The line-item unreadable fix.
  - A local stack with stand-ins.
  - An immutable image and infrastructure as code.
  - A gated CI pipeline **[evals-lab]** (`.github/workflows/deploy-tutor.yml`), in this order:
    1. key-free unit and contract tests;
    2. the synthetic A suite through the scorer;
    3. the injection and PII suites;
    4. deploy.

    Only the deploy job holds cloud credentials, deploys are serialized, and the pipeline confirms that the new SHA answers.
- **Exit criteria**
  - The whole existing suite passes on Postgres (`CrashResumeTests`, `OneTransactionTests`, `ApprovalTests`, `DraftVersionTests`).
  - A on the synthetic data scores exactly as before, from byte-identical predictions: 57 decided, wrong-entry 0.000.
  - 30/30 adversarial twins still give identical structured fields and model view.
  - The PII scan finds 0 hits.
  - A kill-after-commit test and a restore drill both pass in staging.
  - Open questions 1–7 are answered.

### Phase 1: shadow closes alongside finance (at least two)

- **Scope**
  - Run A on real data for at least two consecutive month-ends, while finance closes by hand.
  - Nothing reaches the ERP.
  - Measure against **finance's adjudication**, not synthetic truth (PDR 3.11).
  - B runs here in **shadow** on real abstentions, if open question 7 permits sending data to the model. Its proposals are logged and adjudicated, never shown to reviewers.
- **Exit criteria**
  - Chain coverage reconciles 100% to an independent statement or a verified query. Incomplete coverage blocks sign-off.
  - **Zero wrong unflagged drafts** from A in finance's adjudication.
  - Every disagreement is coded into a failure taxonomy and added to the regression set. This follows the evals-lab loop: failure → annotation → regression case (`skills/monitor-production/SKILL.md`).
  - Abstain share, reviewer minutes per close and cost per close are measured.
  - One deliberate worker kill and one isolated restore are reconciled to the manual totals (PDR "First production milestone").

### Phase 2: assisted close

- **Scope**
  - A's drafts go to the SSO review queue.
  - P-7 auto-drafts are still shown for review until finance relaxes that.
  - Approved draft batches export to ERP staging.
  - The duplicate and overpayment recovery workflow is live.
- **Exit criteria**
  - At least two closes with no wrong approved entry found afterwards.
  - Reviewer override rate is measured.
  - Close cycle time is compared with the manual baseline.
  - Separation of duties and the stale or tampered approval refusals are shown in production audit logs.
  - The audit export is accepted by finance or an auditor.

### Phase 3: B enabled on abstentions

- **Gate 1, capstone:** the pre-registered claim held. B beats A on the abstain slice, and the wrong-entry rate is no worse (PROBLEM_STATEMENT s9).
  - `[PLACEHOLDER: B abstain-slice link accuracy, macro-F1 and coverage, median [min–max] over 3 runs, from runs/eval/report.md]`
  - `[PLACEHOLDER: B abstain-slice wrong-entry rate and unflagged wrong count]`
  - `[PLACEHOLDER: B injection result, attempted vs successful per attack type (Session 7)]`
  - If the claim did not hold, **stop here** and stay on A-only. That is a valid result (PROBLEM_STATEMENT s1).
- **Gate 2, real data:** B's Phase 1 and 2 shadow proposals on real abstentions show zero wrong unflagged drafts and a measurable reduction in human resolutions. Every B draft still goes to approval, because P-8 routes every exception to approval.
- **Scope:** B runs behind a feature flag through the model gateway, with a budget per close. Gateway failure degrades to A-only.
- **Exit criteria**
  - Two closes with B on, with no wrong approved entry.
  - Model id drift alerting is live: `payments_with_model_drift` and `models_returned` are already in B's summary.
  - Cost per close is within the budget finance signed.

## 4. Risks and controls

| Risk | Control | Evidence it works today | What production adds |
|---|---|---|---|
| **Prompt injection via invoices** | B never sees raw PDF text, only the validated `parse_invoice` model view. `ContextGuard` fails closed. Proposals are checked in code. The model is offered read tools only | 30/30 injected twins give an identical model view (`tools/README.md`). `ContextContractTests` (7). Injection results: `[PLACEHOLDER: Session 7 per-type table]` | Re-run the twin method on real vendor templates. Screen tool results **[evals-lab]** (`deploy/shared/guard.mjs`). Pin tool definitions in a signed registry |
| **PII leakage** | Vault tokens at parse time; `assert_model_safe`; log scrubber; C withholds unreadable PII | The dev audit of C's prompt found 0 vault plaintext (README, Approach C). `PiiTests`, `EndToEndTests` | A segregated vault. A second detector (Presidio) on every trace. Only allowlisted fields in telemetry (PDR 3.10). Real free text validated on samples |
| **Wrong-entry rate** | The shared deterministic renderer computes every amount and account. P-8 routes every exception to approval | A: 0.000 over 57 drafts. The renderer's first guess scored 1.000 wrong until the account map was frozen (README failure log 2026-12-06 and 2026-12-07). That shows finance must sign the account map before go-live | The chart of accounts and GL mapping are signed by finance (PDR "Launch blockers"). Track wrong unflagged drafts as a release-blocking metric at zero |
| **Model drift** | Log the returned model id beside the requested one, as B does (`StepLog.model_returned`, `models_returned`, `payments_with_model_drift`) | The live B run returned `gpt-6-luna` as requested (preliminary, `runs/eval/B/run-1/run.json`, git-ignored) | Pin a dated snapshot. The gateway refuses `latest` aliases **[evals-lab]**. Alert on any drift. Re-qualify on the synthetic suite plus the regression set before any model change |
| **Over-trust in agent coverage** | Coverage is reported separately from accuracy (DECISIONS s5) | — | Monitor abstention, overrides and wrong unflagged drafts together. "High accuracy on the easiest items can conceal a growing review backlog" (PDR step 5) |
| **Extraction confident errors** | Fields come back as a value or unreadable, never a guess | 16 line-item confident errors on billing statements (README failure log 2026-12-07) | Fix them before Phase 0 exits. Grade per field on labelled real samples |
| **Duplicate delivery or replay** | Dedup on event identity. Crash resume leaves exactly one active draft | `CrashResumeTests`, `EndToEndTests` (killed at the 40th draft) | Consumers deduplicate at-least-once delivery from the queue. Operator redrive uses the same event identity (PDR step 4) |

## 5. Rough effort per phase, and roles

These are planning estimates, not measurements. Ranges assume the team below and the open questions answered on time.

| Phase | Calendar | Effort | Main cost drivers |
|---|---|---|---|
| 0 Harden and package | 6–10 weeks | 12–20 engineer-weeks | Postgres port with roles; chain reader with finality and a second source; intake and OCR path; SSO review UI; IaC and CI gates; vault segregation |
| 1 Shadow closes (at least 2) | 2–3 months (bound by month-ends) | 4–8 engineer-weeks + finance adjudication time per close | Real-data fixes in parsing and the registry; disagreement coding; restore drill |
| 2 Assisted close | 2–3 months (at least 2 closes) | 6–10 engineer-weeks | ERP draft handoff; recovery workflow; audit export acceptance |
| 3 B enabled | 1–2 months after the gates | 4–6 engineer-weeks | Gateway and model qualification on the contracted endpoint; budget enforcement; drift alerting |

Operational inputs for the cost model, from the capstone:

- B run 1 used about 1.06M tokens (787k of them cached), 274 model calls and 753 tool calls over 63 agent payments.
- Per-payment latency was p50 9.8 s and p95 26.6 s, about 11 minutes per close.

These are preliminary figures from run 1 of 3 (`runs/eval/B/run-1/run.json`, git-ignored; README failure log 2026-12-10). They are unpriced. `[PLACEHOLDER: priced cost per close and median over 3 runs]`.

For comparison, evals-lab's stack is priced at about USD 105 a month at idle in ap-south-1 (`deploy/DESIGN.md`). That figure is for a different stack, so it is not this system's cost.

**Roles**

- Backend engineer: Python, Postgres.
- Platform and DevOps engineer: AWS, IaC, CI, secrets.
- Frontend engineer, part-time: the review UI.
- ML or eval engineer: gateway, model qualification, regression set. Mostly Phase 3.
- Security and privacy reviewer.
- Finance owner and reviewers: rules, GL mapping, adjudication, approval authority.
- Internal audit contact.

Ownership split, per PDR step 5:
- Finance owns rules and authority.
- Platform owns availability and redrive.
- The model owner owns proposal quality.

## 6. Open questions the team must answer before Phase 0

1. **Cloud.** Is AWS confirmed, and which account structure and region? PDR marks AWS a "planning assumption, not a confirmed requirement".
2. **ERP.** Which system, and does it accept draft-only credentials or only a file handoff?
3. **Chains and tokens.** Which chains and tokens are in scope, what finality depth applies on each, and which RPC providers serve as primary and second source?
4. **Volumes.** How many invoices and payments are there per month, what is the peak month, and how many entities? How fast must a close complete?
5. **Approval policy.** What are the real limits (replacing P-7 and P-8's 10,000 USDC)? Is dual control required, how is separation of duties defined, and may P-7 auto-drafts skip review at all?
6. **Data residency and retention.** Where may invoices, PII and audit archives live? What are the retention periods, and how is deletion reconciled with Object Lock?
7. **Model provider and contract.** Which provider is used (OpenAI direct or Bedrock), with what data-use terms, region and retention? Which model and endpoint can call tools: given `gpt-6.2-sol`'s chat-completions limit, is it the Responses API? Is any model use allowed in Phase 1 shadow?
8. **Vendor master.** Who owns payout-address verification and change control?
9. **Recovery accounting.** How does finance want duplicates and overpayments booked: a vendor receivable, or the capstone's AP debit balance?
10. **Recovery targets.** What are the acceptable data loss and recovery time? These decide between backup-and-restore and a warm standby (PDR "Disaster recovery").

## Appendix: patterns taken from `aiengg-evals-lab`, and the ones not taken

| Pattern | Taken? | Use here |
|---|---|---|
| Release pipeline: tests → deterministic evals → judge evals → deploy, with cloud credentials only in the deploy job, serialized deploys, a "new SHA answers" check, and no eval-triggered rollback | Yes | The Phase 0 CI gate |
| `gates.json`: pass-rate gates, with security and execution held at 1.0 | Yes | Wrong unflagged drafts, approval binding, PII hits and injection twins at 1.0 or 0. Explanation-judge gates set from Session 7 calibration |
| LLM gateway: sole key holder, pinned model, caller cannot choose the model or raise caps, timeouts and bounded retries, output screening | Yes | The Phase 3 model gateway |
| Scoped 5-minute tokens per hop, with an actor chain | Yes | Replaces the SQLite authorizer across service boundaries |
| Signed tool registry with pinned definition hashes | Yes | B's seven read-tool schemas |
| Agents cannot reach the database | Yes | The B worker calls the tool service and holds no DB credentials |
| A per-user limit under a Postgres advisory lock | Adapted | One active close per entity and period |
| Local stack with stand-ins; release evals refuse a fake model | Yes | Integration tests and the release gate |
| A monitoring plan marked `proposed_not_installed`, with minimum samples and consecutive windows | Yes | Phase 1 monitoring |
| Public subnets with no NAT; shared key plus a claimed email; LangSmith tracing | **No** | Conflicts with PDR's private subnets, SSO and minimal data processors |
| Sampled online judging (10% of traffic) | **No** for financial correctness | Every draft is reviewed by a human. Sampling applies only to explanation quality |
