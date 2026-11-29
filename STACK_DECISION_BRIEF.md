# Stack Decision Brief: Month-End Close Agent for a Stablecoin Treasury

> **Superseded, 29 Nov 2026.** This brief captured the options before any choice was made and was the input to the three independent reviews. It is kept as a record of what was considered. The decisions are in `DECISIONS.md`; the current spec is `PROBLEM_STATEMENT.md` revision 2. Note in particular that section 1 below states the old, incorrect payment direction (incoming); the project is outgoing accounts payable.

Purpose: a neutral brief for discussing stack choices with any advisor or coding agent. It lists the problem, the expected solution, each stack component with the options in play, and what is still open. No choice is made here.

Owner: Hitesh Goel (Group I17), AI Engineering Cohort Nov '26, individual capstone. Submission Thu 10 Dec 2026, 11:59 PM IST.

## 1. Problem statement

A finance team holding USDC closes its books monthly by hand, checking block explorers, spreadsheets and invoice PDFs against each other. It is slow, and errors are expensive at audit time.

Question: given one month of on-chain USDC payments to a treasury address and a set of vendor invoices, can an AI system match payments to invoices, draft accounting entries and flag exceptions with cited evidence, while a human approves everything that matters?

Scope limits:
- One stablecoin (USDC, 6 decimals), one EVM chain, one month, about 100 to 150 invoices.
- Five exception types: partial payment, duplicate, overpayment, wrong-chain send, missing invoice. Plus the clean "matched" case.
- The system drafts and proposes only. It never posts, pays or approves.
- Out of scope: reserve attestation, multi-chain at scale, real money, real vendors, real PII.

## 2. Expected solution

A system that, for a month of data:
1. Reads on-chain transfers and invoice PDFs.
2. Matches each payment to an invoice, or flags it.
3. Classifies each exception with cited evidence: transaction, invoice field and policy clause.
4. Drafts journal entries into an approval queue.
5. Records an audit trail of every decision.

Three approaches are built on the same data and compared:
- A, script only: deterministic rules, no LLM. The baseline, built first.
- B, script plus one agent: the same backbone, plus an agent that reasons only over items the backbone flags as ambiguous.
- C, LLM without tools: the same inputs in one prompt, to show why the backbone matters.
- D, multi-agent (stretch, decide on 5 Dec): an extractor agent reads invoices and returns validated fields, and a reconciler never sees raw PDF text.

Design principles: matching and arithmetic in code, never in the model. Permissions enforced in the tool layer, not the prompt. Vendor PII tokenised before the model and re-identified only at approval.

Success bar, set before running: B beats A on exception classification by a clear margin without raising the wrong-entry rate. If not, report honestly.

Evaluation: match accuracy, exception precision and recall per type, wrong-entry rate (target zero unflagged), evidence validity, injection attempts vs successes, PII in traces, cost and latency (p50, p95), and explanation quality via an LLM judge checked against 20 hand labels. Fixed seeds, repeated runs, no fabricated data.

Deliverables: design doc (done), code repository, README with a dated failure analysis, 4 to 5 page documentation, a 3-minute demo video, an optional approval UI.

## 3. Stack components (options, no selection)

For each component: what it does, the options being considered, and what would drive the choice.

### 3.1 Agent framework
Runs the tool-using loop in approach B (and D).
- Pydantic AI
- OpenAI Agents SDK
- LangGraph
- smolagents
- Claude Agent SDK (only if the cohort's AWS keys give access to Claude on Bedrock)
- Plain Python loop with no framework
Drivers: typed outputs, approval/pause support, tracing, vendor lock-in, learning curve, how it behaves with a mock model in tests.

### 3.2 Models
- Main model for approaches B and C (provider: the OpenAI key supplied by the cohort).
- A second, cheaper model for a side-by-side report.
- A judge model for explanation quality.
- Optional small local model for development while access is limited.
Drivers: what the key covers, cost per close, tool-calling quality, structured-output support.

### 3.3 Data models and schemas
Invoice, payment, truth record, journal entry, exception record, tool inputs and outputs.
- Pydantic models
- dataclasses plus JSON Schema
- Plain dicts with validation functions
Drivers: validation on extraction, per-field scoring, agent-framework compatibility.

### 3.4 On-chain data source
- Synthetic transfer log in the real ERC-20 Transfer event format, behind a swappable reader interface
- Local development chain (for example a local EVM node with a mock token)
- Public testnet
- Real chain through an RPC provider or a public indexer
Drivers: ability to seed exceptions with known ground truth, reproducibility, cost, realism.

### 3.5 Invoice generation and extraction
- Generation: PDF library, HTML to PDF, or templated documents.
- Extraction: text-layer parser, OCR for scanned layouts, or a multimodal model reading the PDF or page images.
- Layout variety: single template vs several vendor styles.
Drivers: how hard extraction should be, per-field accuracy measurement, cost, injection surface.

### 3.6 Policy knowledge
- Load the whole short policy into context
- Chunk and retrieve by clause with embeddings
- Keyword or hybrid search
- Rule table in code with the policy text for citation only
Drivers: policy size, citation requirements, whether retrieval adds value or only complexity.

### 3.7 Matching backbone
- Pure Python rules
- Dataframes (pandas, polars, DuckDB)
- SQL over SQLite
Drivers: clarity, testability, determinism, speed of building the baseline.

### 3.8 Storage
For the approval queue, audit trail, checkpoints and run results.
- SQLite
- Plain JSON or JSONL files
- Postgres
Drivers: simplicity, idempotency and resume support, ease of querying during evaluation.

### 3.9 PII handling
- Tokenisation map kept outside the model path
- Redaction before logging
- Library-based detection vs explicit field lists
Drivers: synthetic PII is fully known, so explicit fields may be enough. Must hold in traces too.

### 3.10 Tracing and observability
- Structured JSON logs written by hand
- OpenTelemetry
- A tracing product (framework-native or third party)
Drivers: audit trail needs, cost and token counting, p50 and p95 latency, effort to set up.

### 3.11 Evaluation tooling
- Custom scorer in plain code
- Existing eval frameworks
- LLM-as-judge setup: rubric, judge model, agreement check against hand labels
- Repeated-run harness (pass@k or repeated trials) and report generation
Drivers: spec asks for LLM-as-judge plus quantitative metrics, and for honesty about variance.

### 3.12 Approval flow
- Queue in storage with a command-line approve and reject
- Framework-native deferred or pause-for-human tools
- Simple web UI
Drivers: must be enforced in the tool layer, and tested for approved, rejected, timed-out and tampered requests.

### 3.13 Testing and CI
- pytest with a mock model, so tests need no key
- Contract tests per tool
- GitHub Actions for tests and an eval smoke run
Drivers: coding agents working in parallel need tests as the referee.

### 3.14 Optional UI
- None
- Streamlit or similar single-file app
- Small web app
Drivers: optional in the spec; helps the demo video; costs time.

### 3.15 Repo, environment and secrets
- Private GitHub repo
- Dependency management: pip with a requirements file, uv, or Poetry
- Secrets in a local `.env`, git-ignored; never given to hosted coding agents
- Containerisation: none, or Docker
Drivers: reproducibility for reviewers, safety of the key.

### 3.16 Coding-agent workflow
- Claude Code as the main builder
- Devin for async chores, scaffolding and the scorer
- Grok for adversarial invoice text
- Shared rules file for agents, branch per agent, pull request review
Drivers: avoid overlapping edits, keep builder and scorer separate, keep the key out of hosted agents.

## 4. Open-ended parts

Questions that are not yet decided or not yet answerable.

1. Access: does the cohort's AWS key include Bedrock access to Claude? Is any framework preferred or unsupported? Ask the instructors.
2. Model list: which models does the OpenAI key actually cover, and what is its budget?
3. Chain and address: the plan said to fix them by 27 Nov. Whether to stay fully synthetic or add a real-chain reader later.
4. Exact policy numbers: tolerance for partial and overpayment, duplicate time window, rounding rule, approval limits per exception type.
5. Scoring definitions: how a wrongly matched payment counts in precision vs recall; how partial credit works for an exception with the right type but wrong invoice.
6. Truth schema: the exact layout of the ground-truth file and the draft-entry format.
7. Injection threat model: which attack types to test (instruction inside invoice text, fake policy clause, changed payee address, hidden text) and how many cases of each.
8. Invoice difficulty: how many layouts, how noisy, whether any are scanned images.
9. Judge design: rubric wording, judge model, how agreement with human labels is reported.
10. Multi-agent (approach D): go or no-go at the 5 Dec gate, and what result would count as success.
11. Second-model comparison: which model, and whether it runs on all approaches or only B.
12. UI: build one or not.
13. Run protocol: how many repeated runs per approach, and what to report when results vary.
14. Cost ceiling: the dollar budget for evaluation runs.
15. Data realism: how to justify synthetic data to reviewers, and what to say about its limits in the README.
16. Time risk: which parts to cut first if behind (the plan says: 80 invoices and three exception types).
