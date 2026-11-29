# Treasury close stack decision

Follow-up: [Production architecture, framework trade-offs and three independent reviewer answers](PRODUCTION_DECISION_REPORT.md).

Status: all three independent reviews complete (29 November 2026). Stack recommendation below; no implementation benchmarks were run.

## Coordinator recommendation

Use Python, Pydantic schemas, pure Python rules over integer USDC base units, SQLite for transactional drafts/checkpoints, and pytest with a mock model. Generate text-layer PDFs and parse them locally. Look up the short policy by stable clause ID. Start B with a bounded Python loop calling the OpenAI Responses API; keep the same model and evidence for C so a model change does not confound the comparison. Use a CLI approval queue. Defer OCR, embeddings, a web UI and approach D until the required comparison works.

Start with `gpt-6.2-sol` for B/C if the cohort key allows it; try `gpt-6-luna` on B as a separate cost experiment. Use an independently authored deterministic scorer for matches and entries; reserve an LLM judge for explanation quality and compare its ratings against the 20 human labels.

Revisit the plain loop if a crash/replay test cannot resume an ambiguous case without duplicating its draft. Confirm transfer direction before freezing truth: vendor invoices suggest outgoing accounts payable, but the problem statement describes incoming transfers.

## Independent reviews

| Session | Actual model / date | Stack and decisive trade-off | Usage / cost |
|---|---|---|---|
| Claude Code | `claude-opus-5-5`, 2026-11-29 | Pydantic AI conditional on a one-hour mock/tool spike; plain loop as fallback. Outgoing payables. Give C the full tokenised source bundle. | Usage and charge not reported. Preliminary summary-only call superseded by a fresh full-brief review. |
| Codex | `gpt-6.2-sol`, 2026-11-29 | Bounded plain Python loop, transactional SQLite, key-free CI. Interprets direction as inbound; report abstentions and coverage separately. | CLI reported 22,897 tokens; billing amount unknown. |
| OpenCode | `opencode/deepseek-v4.1-flash-free`, 2026-11-29 | Pydantic AI if its typed loop works with a mock model without a key; otherwise plain Python. SQLite, CLI approvals, synthetic transfers and text-layer PDFs. | Free route; usage not reported |

### First review: points to test

- The reviewer and coordinator agree on the deterministic backbone and transactional approval queue. To settle their framework disagreement, replay one ambiguous payment after an interrupted draft with a mock model. Compare the code needed and verify exactly one active draft remains.
- The reviewer suggested supplying C with ranked candidates and applied tolerances. That answers a different question from the specified no-backbone comparison. Keep the primary C arm on the same source evidence without computed matches; label a candidate-assisted variant separately if run.
- The proposed draft key omits amount and account, so it cannot detect edits to them. Use a stable event identity for duplicate prevention and bind approval to a specific immutable draft version including amount and accounts.

## Decision record

- Shared foundation: synthetic ERC-20 logs, deterministic integer arithmetic, Pydantic schemas, text-layer PDFs, SQLite transactions, clause-ID citations, CLI approvals and mock-model tests. No reviewer identified a requirement for a live chain, vector database or web UI.
- Framework: start with the plain loop (Codex). Both other reviewers made Pydantic AI conditional. Switch only if a one-tool mock spike demonstrates simpler validation and replay without moving approvals into the model.
- Direction: Claude and OpenCode assumed outgoing payables; Codex followed the literal incoming wording. Recommend outgoing because it preserves the vendor and pay-to fields. Owner confirmation required before freezing truth. ERC-20 logs carry no invoice memo: use a reference only if independently supplied as remittance evidence.
- Experiment: freeze a redacted source bundle. Use the same model for B and C; give C the source bundle without tools, ranked candidates or A's verdict. Use a shared deterministic journal renderer after prediction; reject Claude's suggestion to let C perform arithmetic because it conflicts with the approved brief. Score exact invoice link, exception class, coverage, wrong entries and explanation quality separately. A queue entry is not evidence of a correct match.
- First test: on development fixtures, replay one ambiguous transfer across a forced crash and check there is exactly one active draft, bound to the approved amount and accounts. Independently check C's full-month prompt fits. Freeze scoring thresholds before the held-out runs.
- Model access and runtime cost remain open: a successful advisor CLI run does not establish which models the cohort API key can call. No owner decision or measured performance is implied.
