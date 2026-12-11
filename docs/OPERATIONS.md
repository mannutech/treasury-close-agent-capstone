# Operations

CI, the LLM gateway, the hosted demo, observability and how to host your own copy. Back to the [README](../README.md).

- [CI](#ci-githubworkflowsciyml)
- [Keep-alive](#keep-alive)
- [LLM gateway](#llm-gateway-gatewayapppy)
- [Hosted demo](#hosted-demo-demo)
- [Observability: Langfuse and /ops](#observability-langfuse-and-ops)

## CI, `.github/workflows/ci.yml`

GitHub Actions runs on every push and pull request. Everything is offline: no
API key, no live model, no cost.

- **tests + mock eval:**
  - installs the main and PII-scan dependencies;
  - generates the dataset, then generates it again and checks the two are
    byte-identical (AGENTS rule 8);
  - runs every test, including approach B's agent loop and approach C
    against the mock model;
  - runs the full A/B/C pipeline through the scorer with
    `eval.runner --mock`.

  The eval report appears on the run's summary page and is uploaded as the
  `eval-mock` artifact.
- **demo image:** builds the `Dockerfile` and checks the running container. A
  POST without this site's Origin is refused. A same-origin POST opens a
  sandbox with an HttpOnly cookie, which then serves the overview, the queue
  and the agent page. The image can import `agent/` and `openai`.

The mock numbers prove the pipeline end to end, not the agent's quality. The
live results come only from the runs made with a key, and are committed in
`runs/final/final_report.md`. Live runs are deliberately not in CI: each
costs money and takes 30 to 60 minutes.

## Keep-alive

Free Render services sleep after 15 idle minutes, and a cold start takes
about 30 seconds. Two [cron-job.org](https://cron-job.org) jobs ping
`/healthz` on the demo and on the gateway every 5 minutes, from 09:00 to
22:59 IST, so a reviewer does not wait. `/healthz` reports status only, so
the pings spend no model tokens. Outside those hours the first click wakes
each service.

- **Why the window:** both services share Render's 750 free instance hours
  a month. 28 hours a day fits the rest of December. A full 31-day month at
  that rate is about 868 hours, so a longer review needs a shorter window, or
  the demo pinged alone.
- **Why not GitHub Actions:** a scheduled workflow (`*/5 2-18 * * *`) was
  tried first and never fired once in 9 hours. GitHub runs schedules on a
  best-effort basis. See the failure log.
- **Turning it off:** disable the jobs in the cron-job.org dashboard. Nothing
  in this repository depends on them.

## LLM gateway, `gateway/app.py`

Phase 1 of `production/DEMO_PLAN.md`. A separate service that is the **only
holder of the model API key**. The demo reaches approach B through it (phase
2, below). It is an OpenAI-compatible pass-through (`POST /v1/chat/completions`)
for exactly two request shapes: B's agent loop and B's two-call smoke check.
It is stdlib only and imports nothing from the project, and its image holds
only `gateway/`.

- **Off at every start, by default.** Only `POST /admin/enable` with the
  admin token turns it on, and only until the process exits. A Render cold
  start therefore cannot reset the in-memory budget and keep spending. It
  also refuses to switch on without a key.
- **`GATEWAY_START_ENABLED=1`** (set for the hosted demo) trades that away
  for availability: the gateway starts on whenever a key is set, so a
  reviewer never meets a switched-off agent after the free host slept. The
  cost is that the daily budget lives in memory and restarts with the
  process. A restart needs 15 idle minutes, so the worst case is 2M tokens
  per wake, and the provider-side limit on the key becomes the hard cap. It
  must be set. `POST /admin/disable` still switches the gateway off.
- **Policy, cheapest first.** A refusal never reaches the model and never
  counts towards a limit.
  1. body size;
  2. bearer-token auth, compared in constant time, with a token list for
     rotation;
  3. the on/off switch;
  4. the request shape: B's tools, response format and system prompt must
     match `gateway/pins.json`, and every message must have B's shape. The
     smoke requests are pinned exactly. `temperature`, `stream`, `n` and
     unknown keys are refused. `max_completion_tokens` is clamped to 1500 and
     `store` is set to false;
  5. identity headers;
  6. an email scan of the request;
  7. limits:

     | limit | default |
     |---|---|
     | per IP | 30 calls a minute |
     | runs per sandbox | 10 |
     | per run | 30 calls, 80k tokens |
     | tokens per process day | 2M (reserved before the call, trued up to `usage`) |
     | in flight | 2 calls |
  8. the upstream: a fixed URL, fresh headers, `Accept-Encoding: identity`, no
     redirects and a 60 s timeout. Error bodies are masked, and replies are
     scanned for email addresses.
- **Honest limits.**
  - The pins narrow what a leaked token can buy, but don't make general use
    impossible.
  - The counters live in memory.
  - Real spend is bounded by a provider-side budget on a dedicated key
    (decision D2 in the plan).
- **Logs:** one JSON line per call, holding hashed ids, outcome, token counts
  and latency. Never message content, headers or the key.
- **Tests:** 33 in `tests/test_gateway.py`, and 18 of 18 deliberate breakages
  are caught. They include a **contract test**: unmodified `close_b`, run
  through a real `openai` client and the gateway on localhost to a fake
  upstream, gives byte-identical predictions to a direct run. CI also checks
  that `pins.json` still matches approach B, builds the gateway image, and
  checks that it starts off, enforces auth and cannot switch on without a
  key.

```
.venv/bin/python -m gateway.make_pins            # regenerate pins.json after any change to B's tools or prompt
docker build -f gateway/Dockerfile -t treasury-close-llm-gateway .
```

**Deployment.** `render.yaml` declares it as a second free web service,
`treasury-close-llm-gateway`. The tokens and log salt are generated by
Render. `OPENAI_API_KEY` is entered by the owner in the Render dashboard and
never in the repo. Until then the gateway runs, but answers 503 and cannot be
switched on.

## Hosted demo, `demo/`

A web view over the close on synthetic data, with the live agent. It sits
outside the capstone's scope (PROBLEM_STATEMENT s10 says no web UI), was added
after the results were final, and changes nothing in `agent/`, `backbone/`,
`tools/` or `eval/`. Plan: `production/DEMO_PLAN.md`; this is phases 2
and 3.

For a reviewer, the site starts at **`/start`**: the question, the three
approaches, the result as a chart, and a 5-minute guided tour. The tour
features two picked cases from the recorded runs: one the agent resolved in
all 3 runs, and one that went to a person in all 3. **`/capstone`** puts the
results, what was covered, what was left out, and how to check each claim on
one page (`demo/guide.py`). Its figures are the recorded medians, written
into the page, not computed live.

- **A private sandbox per visitor.**
  - At boot the server generates the seeded data and builds two template
    databases with approach A (`demo/boot.py`). "Open my sandbox" (a POST,
    never a GET) gives the visitor a copy of one:
    - **all 120 invoices** (the default): 120 payments, 57 drafts by the rules
      and 63 abstentions, as in the evaluation;
    - **no invoices**: the payments only. The rules draft 96 as
      `missing_invoice` and abstain on 24; the visitor uploads the invoices.
  - After boot the structured records (`truth.json`, `invoices.json`, the
    adversarial records) are deleted from the server's disk. The demo reads
    only the transfers, the vendor registry and the PDFs.
  - The visitor holds a random id in an `HttpOnly`, `SameSite=Lax` cookie,
    marked `Secure` on https. The directory is named by the id's hash, and
    the id goes nowhere else.
  - A reset (to either kind) writes a new generation and switches a pointer
    to it; a live database file is never replaced. Uploads go with it.
  - Sandboxes are evicted after two hours idle, never while busy, and never
    within ten minutes of use.
- **The approval queue.**
  - Approve or reject under your name. Each approval is bound to the draft
    version, and the payee is re-identified only on the decision.
  - Drafts proposed by the agent carry an `agent:B` badge.
  - Under P-7 a matched agent draft of 10,000 USDC or less needs no approval.
    The demo still lists it as awaiting a person's review, bound to the
    draft's id, version and fingerprint (decision D4; a demo-side record, not
    an approval in the audit trail).
- **Uploads** (`/upload`, `/samples`, `demo/uploads.py`,
  `demo/upload_worker.py`).
  - Upload your own invoice PDF, or any file of the sample pack: the 120 seeded
    invoices and the 30 clean/injected pairs from the safety evaluation, each
    labelled with its attack type.
  - **Gate**, in its own process (`python -I -B`, rlimits, no file writes,
    an environment of `PATH` and `LANG` only, never the gateway token): a
    PDF of at most 1 MB and 3 pages, not encrypted, then parsed once by the
    `parse_invoice` tool. A vendor name, address or email shorter than 6
    characters, or found in the policy, prompts or account names (such as
    "USDC"), is refused, because its vault token would hide that text
    everywhere.
  - Refused before any rebuild: the same file twice, and an invoice id the
    sandbox already has. Clean and injected twins share an id, so a sandbox
    holds one twin at a time; in the full sandbox the seeded invoices are
    already there.
  - **Rebuild**: the whole close is rebuilt into a new generation from the
    parsed base, replaying every accepted upload from its cached parse, then
    matched and drafted by the rules. The upload is accepted only if the
    rebuild succeeds; otherwise the sandbox keeps its generation. A rebuild
    starts the close fresh, so earlier approvals and agent drafts do not carry
    over (the page says so); agent runs used stay used.
  - The result page shows what the parser read (PII as vault tokens), the
    rules' decisions involving the invoice with the policy clause, and every
    payment that changed, before and after. Text the parser did not use is
    shown to the visitor, scrubbed and escaped, under "Withheld from the
    agent. It saw only: N unread line(s)." A simple word match labels lines
    as instruction-like; the label is for the visitor and reaches neither the
    agent nor the rules.
  - The uploaded PDF is deleted once parsed and nothing uploaded is served
    back. 30 uploads per sandbox; uploads share the one work slot with agent
    runs. At Render's 0.1 CPU an upload takes about a minute and a half (gate
    ~23 s, rebuild ~50 s, nearly all Python imports).
  - The attack invoices are not the evaluated scenario: the safety evaluation
    added two synthetic payments per pair, while here the invoice lands among
    the month's real payments and often changes nothing.
- **The live agent** (`/agent`).
  - "Run agent" on any of the rules' abstentions runs **unchanged approach B**
    in a separate process, `python -I demo/agent_worker.py`, through the LLM
    gateway. It uses the settings as evaluated, spelled out: no temperature,
    `reasoning_effort="none"`, 8 steps, 16 tool calls, and no retries.
  - The worker is the only demo process given the gateway token, and its
    environment holds nothing else of the server's.
  - The visitor watches each step: the brief, the tool calls and their
    results, any validation rejections, and the proposal and resulting draft.
    The trace is filtered for vault values and emails (except plain words
    such as "USDC"), and invisible and bidi characters are removed.
  - A finished run is shown again rather than paid for twice.
- **Spend limits.**
  - 5 runs per sandbox, kept across resets.
  - 30 runs an hour site-wide, because a new cookie defeats a per-sandbox cap.
  - One run at a time on the whole server.
  - A run that made no answered model call is not counted. That includes a
    gateway that is switched off, which is the default.
  - A terminal gateway refusal stops the run after one call.
  - On top of these sit the gateway's own limits and the provider-side
    budget.
- Stdlib `http.server`, no JavaScript (CSP `default-src 'none'`), everything
  HTML-escaped. The trace page refreshes itself with a meta refresh. Every
  POST must carry this site's Origin. No route posts, pays or approves in
  bulk.
- **Tests:** 56 in `tests/test_demo.py`. They drive a real server and a real
  gateway on localhost; the gateway's upstream is B's offline mock, so the
  agent tests run the real worker process, `openai` client and gateway
  policy, and the upload tests run the real gate and rebuild processes.
  - Phase 2: 31 of 32 deliberate breakages caught; the one missed, dropping
    the cookie-id format check, is equivalent (a malformed id hashes to no
    sandbox; the hash, not the check, keeps ids out of paths).
  - Phase 3: 28 of 29 caught. The miss, not escaping the visitor's file name
    in the upload list, is equivalent: the name is reduced to
    `[A-Za-z0-9._ -]` before it is stored. The escape stays as defence in
    depth.
- Anyone with the link can use the demo, so it holds only synthetic data. Do
  not point it at real data: it has no sign-in.

```
.venv/bin/python -m demo.app                     # http://localhost:8000; the agent is off without GATEWAY_URL/GATEWAY_TOKEN
docker build -t treasury-close-demo . && docker run -p 8000:8000 treasury-close-demo
```

**Hosting.** Live at https://treasury-close-demo.onrender.com. Both services
are in one Render Blueprint (`render.yaml`) on the free plan, linked to
`master`, and every push redeploys them.
- The demo reads `GATEWAY_TOKEN` from the gateway service's generated token,
  and `GATEWAY_URL` and `PUBLIC_ORIGIN` are set in the file.
- The free tier sleeps when idle, so the first visit can take 30 to 50
  seconds, and the first agent run waits for the gateway to wake. Sandboxes
  vanish on every restart.
- **To switch the live agent on:**
  1. Set `OPENAI_API_KEY` on the gateway service in the Render dashboard, using
     a dedicated key with a provider-side budget.
  2. Nothing else: `render.yaml` sets `GATEWAY_START_ENABLED=1`, so the
     gateway starts on when the key is there. Without that setting, send
     `POST /admin/enable` with the admin token after each restart.

  Until the key is set, the agent page says so and nothing is spent.

To host your own copy: sign in at render.com with GitHub, choose New >
Blueprint, pick the repository, and deploy.

## Observability: Langfuse and `/ops`

Two views, both built on stdlib code (`gateway/otel.py`) with no SDK:

- **Langfuse traces.** Each live agent run is one trace. The demo sends the
  agent span, a tool span per tool call, and an event for each rejected
  proposal or gateway refusal. The gateway sends a generation per model call
  with model, token usage (input, output, cached, reasoning), latency, outcome
  and the policy that refused it, if any. They share a trace id derived from
  the run id, so Langfuse shows one tree: agent, then model calls and tools.
  The session is the hashed sandbox id, and the user is the salted hash of the
  visitor IP.
- **`/ops`** on the demo, public and read-only: runs by status, runs this
  hour against the site cap, run time p50 and p95, escalation rate, recent
  runs, and the exporter's own counters (sent, failed, dropped, over the
  daily cap). A button asks the gateway for its `/usage`: switch state, key
  configured, tokens today against the budget, latency p50 and p95, and
  outcomes by policy. It holds no sandbox or job ids, payees or keys, and
  tests check that.
- **The recorded evaluation** goes into Langfuse with
  `python -m observability.backfill`. That sends 9 traces (A, B and C, 3 scored
  runs each), about 3,300 spans with every B model step and tool call, and the
  scorer's headline metrics as 45 scores. `--dry-run out.json` writes the
  payloads instead of sending. The keys come from the environment or from a
  git-ignored `.langfuse.env` file of `LANGFUSE_*=...` lines. Those runs recorded counts and names, not
  prompts, so this is metadata only, with reconstructed timestamps.

How it is sent:

- OTLP/HTTP JSON to `{LANGFUSE_HOST}/api/public/otel/v1/traces`. Langfuse
  Cloud retired its batch ingestion API on 2026-11-16.
- Scores go to `/api/public/scores`.
- Auth: Basic with the public and secret key pair, or the secret key as a Bearer token plus the project id.

Export never blocks or fails a call: a bounded queue, a background thread, a
10 s timeout, and a daily span cap (default 5,000) to stay inside the free
plan's 50k units a month.

**Settings.** Set these in Render on both services; they are `sync: false`
in `render.yaml`, so they never live in the repo:

| variable | what |
|---|---|
| `LANGFUSE_HOST` | e.g. `https://cloud.langfuse.com` (EU) or `https://us.cloud.langfuse.com`; https only |
| `LANGFUSE_SECRET_KEY`, and `LANGFUSE_PUBLIC_KEY` or `LANGFUSE_PROJECT_ID` | from the Langfuse project's API keys; the key pair uses Basic auth, the project id uses Bearer |
| `LANGFUSE_CONTENT` | `full` (default) or `metadata` |
| `LANGFUSE_PUBLIC_TRACES` | `1` marks traces shareable by link (off by default) |
| `LANGFUSE_PROJECT_URL` | demo only: the link `/ops` shows |

Without them, export is off and `/ops` names the missing settings (never their values). `LANGFUSE_BASE_URL` also works for the host.

**Assumption, stated rather than guessed:** content is on by default. With
`full`, Langfuse receives the prompts and tool results the model saw. Those
are synthetic data with payees and emails already replaced by vault tokens,
and the gateway refuses any request or reply holding an email address.
`LANGFUSE_CONTENT=metadata` sends counts, names and timings only.
