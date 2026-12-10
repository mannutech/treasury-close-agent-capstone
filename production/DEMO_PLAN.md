# Execution plan: "Upload and watch" demo with the live agent behind an LLM gateway

Status: **plan, revision 2, 11 Dec 2026. Not built.**

How it was made:
1. Three independent read-only designs were written, one each for the upload
   sandbox, the LLM gateway and the live agent run. None saw the others.
2. The coordinator reconciled them into revision 1.
3. An adversarial reviewer checked revision 1 against the code and found 2
   blockers, 9 major and 6 minor problems. Several were confirmed by running
   code offline.

This revision resolves every finding. The resolution log at the end maps each
finding to its fix. File:line references are at commit `10acccb`.

## Goal

A visitor gets a private sandbox holding the month's 120 synthetic payments.
They upload invoice PDFs, from a sample pack or their own, and for each upload
they see:
- the parsed fields, with PII as vault tokens;
- the text the parser refused to use;
- the rules' decision, with its reason and policy clause;
- which payments changed;
- the draft entry in the approval queue.

On any abstention, **Run agent** runs approach B live through a separate
**LLM gateway service**, the only holder of the API key. The visitor watches
each step and the proposal.

## Fixed constraints

- **No edits to `agent/`, `tools/`, `backbone/` or `eval/`.** B is frozen
  after results. The review confirmed that every interface needed is public:
  - `ApproachB(layer, client, …)` at `agent/approach_b.py:604`;
  - the lazy `decisions` property at `:627-631`;
  - `process(d, run_id)` at `:977`, which places no format rule on `run_id`.
- **B is constructed with the evaluated settings, spelled out, never the
  class defaults.** The class defaults to `temperature=0` and
  `reasoning_effort=None` (`:605`); only the CLI applies None/"none"
  (`:1338-1339`). So every construction, including the contract test, passes
  `temperature=None, reasoning_effort="none", max_steps=8, max_tool_calls=16`.
  The gateway rejects any request that carries `temperature`.
- **The model never does arithmetic or matching, and no tool posts, pays or
  approves.** Approval stays human-only and bound to the draft version.
- **The key exists only in the gateway's environment,** entered by the owner
  in Render.
- **Only a provider-side cap bounds spend** (see Component 1, "State").

## Architecture

```
browser ──► demo service (public, Render free, 512 MB, 0.1 CPU)        gateway service (public URL, Render free)
            ├─ sandbox per visitor (created on first same-origin POST)    ├─ auth: bearer token (only the demo holds it)
            ├─ ONE global work slot: gate | rebuild | agent job           ├─ kill switch, OFF at every cold start
            │    each a subprocess, minimal env, rlimits, timeout          ├─ per-set request allowlist + message-shape checks
            ├─ generations: gen-N/close.db, pointer switch                ├─ budgets (in memory; provider cap is the real bound)
            ├─ agent job events → jobs/<id>.jsonl, page polls              ├─ fixed upstream, identity encoding, no redirects
            └─ approval queue (human, version-bound) + P-7 review          └─ /healthz (no auth), /usage (auth), metadata logs
```

## Component 1: the LLM gateway (`gateway/`, stdlib only, its own Dockerfile)

- **OpenAI-compatible pass-through.**
  - The demo builds
    `OpenAI(base_url=GATEWAY_URL+"/v1", api_key=GATEWAY_TOKEN, max_retries=0, timeout=120)`.
  - With openai 3.65.0, B's body keys are exactly
    `messages, model, reasoning_effort, response_format, tools`. The smoke
    check adds `tool_choice`.
  - Upstream JSON is relayed unchanged; B checks `model` drift and reads
    `usage` (`:878-895`).
  - The gateway sends `Accept-Encoding: identity` upstream, so the email scan
    reads plain bytes.
- **Policy, cheapest first. A refusal never reaches upstream.**
  1. Body size: 411 without a length, 413 over 256 KB.
  2. Auth with `hmac.compare_digest`, over a token list so tokens can rotate.
  3. Kill switch.
  4. A **per-set allowlist.**
     - The **B set** allows exactly the keys above. `tools` and
       `response_format` must equal the pinned canonical JSON
       (`sort_keys`, compact separators). `messages[0]` must equal the
       pinned system prompt.
     - B message-shape checks: `messages[1]` is JSON with exactly the four
       brief keys; later user messages are only `{"proposal_rejected": […]}`;
       tool messages must parse as JSON.
     - The **smoke set** is pinned exactly, messages included.
     - `tool_choice` is allowed only in the smoke set. `temperature`,
       `stream` and `n` are rejected everywhere.
     - `max_completion_tokens` is clamped to 1500, and `store:false` is set.
  5. Identity headers are trusted only after auth.
  6. Budgets: a reservation before the call, trued up to `usage` afterwards.
     On an upstream timeout the reservation is kept, because the provider may
     still bill.
  7. Email regex over the body and the response. A test pins it to
     `tools/pii.py:25`.
  8. Fixed upstream URL, no redirects, the caller's Authorization never
     forwarded, a 60 s timeout, `sk-` masking.
- **What the checks do and don't do.** They narrow the free-text channels,
  but they **do not** make general-purpose use impossible. The brief's values
  and the free `explanation` field can still carry arbitrary text. Spend is
  bounded only by the budgets and the provider cap, and the plan says so.
- **Limits (decision D1):**

  | limit | default |
  |---|---|
  | tokens per process day | 2M |
  | runs per X-Run-Id (one job) | 30 calls, 80k tokens |
  | in flight | 2 |
  | runs per sandbox | 10, a looser backstop behind the demo's cap |

  Measured B usage fits these: the most per payment was 37,224 tokens and 8
  steps, and p95 latency 26.6 s.
- **State and the honest limit.**
  - Counters live in memory. A spin-down after about 15 idle minutes, a
    redeploy, or an environment change resets them. So "per day" really
    means "per wake".
  - Mitigation: `GATEWAY_ENABLED` alone does not switch the gateway on. Every
    process starts **OFF**. The owner enables it by calling an authenticated
    `POST /admin/enable` with a separate admin token, and the switch lasts
    only until the process exits.
  - A cold start therefore cannot be used to reset the budget and keep
    spending.
  - The hard bound is **D2**: a dedicated OpenAI project key with a
    provider-side monthly budget.
  - `buildFilter` paths stop demo-only commits from redeploying the gateway.
- **Logs:** one JSON line per call, holding hashed ids, outcome, the token
  counts and latency. Never content, headers or the key.

## Component 2: the sandbox and uploads (`demo/`)

- **Subprocess invocation (blocker 1).**
  - `python -I -m demo.x` cannot import `demo`: `-I` drops the working
    directory and ignores `PYTHONPATH`. Verified: `python -I -m tools` fails
    with "No module named tools".
  - Workers run as `python -I /app/demo/<worker>.py`, and each script puts
    `/app` on `sys.path` itself.
  - Workers get a **minimal environment**: no `GATEWAY_TOKEN` for gate or
    rebuild workers. Only the agent worker gets the token, through its
    environment.
- **One global work slot.**
  - Gate, rebuild and agent job share one semaphore. When it's taken, the
    reply is "busy, retry". This fits 512 MB and 0.1 CPU; each agent process
    measured about 74 MB RSS.
  - Wall timeouts assume the 0.1 CPU share: gate 20 s, rebuild 60 s, agent
    120 s counted **after** the gateway wake.
- **Sandbox lifecycle.**
  - Created only on the first same-origin POST, never on a GET, and
    rate-limited per IP.
  - The id is `secrets.token_urlsafe(32)` in an `HttpOnly`, `SameSite=Lax`,
    `Secure` cookie, validated by regex. The directory is `sha256(sid)[:32]`.
  - The `Origin` check compares against a configured `https://` public
    origin, because TLS ends at Render's proxy.
  - A per-sandbox **state machine** (idle, rebuilding, agent) is held under a
    per-sandbox lock.
  - Expiry and eviction **never** touch a busy sandbox or one used in the
    last 10 minutes. With no space left, the reply is "full, try later".
  - A spin-down wipes the filesystem, so a returning cookie whose sandbox is
    gone gets a fresh one and a notice.
- **Rebuild on every upload. Don't increment.**
  - `close_run` checkpoints decided payments (`tools/run.py:78`), and a
    payment that goes from decided to abstained keeps a stale draft
    (`tools/layer.py:359-360`). Matching is global (`matcher.py:215-324`).
  - Each rebuild writes `gen-N/close.db` and then switches `current` (a small
    pointer file). **It never replaces a live database file,** so a stale
    `-journal` can't be paired with the wrong database.
  - Old generations are deleted only when idle.
  - A fresh sandbox starts with 96 `missing_invoice` drafts (P-6) and 24
    abstentions, which was verified by running it. The UI explains why.
- **Accept an upload only if its rebuild succeeds.**
  - A visitor PDF can make a vault plaintext collide with ordinary text. For
    example, a vendor name of "USDC" raises `PiiLeak` in every later rebuild;
    this was verified.
  - So:
    1. The gate rejects parsed PII values shorter than 6 characters, or found
       in the policy text, the account names or the assets.
    2. If the rebuild still fails, the upload is dropped with the reason.
  - The sandbox stays usable.
- **Parse once, at the gate.** The parsed record is cached, so a rebuild
  doesn't re-parse earlier uploads. Otherwise the parse work would grow with
  the square of the upload count.
  - This needs a check that `ToolLayer.store_parsed` (or the equivalent
    public path) can ingest a cached `ParsedInvoice` without edits to
    `tools/`.
  - If it can't, rebuilds re-parse and the per-sandbox cap drops to 20
    uploads.
- **Gate.**
  - The file must start with `%PDF-` at offset 0 and be at most 1 MB and 3
    pages. Encrypted PDFs are refused.
  - It runs under rlimits (CPU, address space, no file writes) and a
    timeout.
  - Multipart is parsed with the stdlib `email` parser.
  - A duplicate sha256 **or a duplicate parsed `invoice_id`** is refused.
    Clean and injected twins share an id, and both present would make B
    unable to read the invoice (`approach_b.py:640-643`).
- **Display safety.**
  - `unconsumed_lines` and descriptions are stored un-tokenised
    (`parse_invoice.py:94,121`). Scrub vault plaintexts and emails, strip
    bidi and zero-width characters, and escape everything.
  - Never serve uploads back.
- **Per-upload view (`view.json`):**
  - the parsed fields and `model_view`;
  - the scrubbed untrusted text;
  - `decision_view` and the clause text;
  - the drafts and queue;
  - a diff against the previous generation.
- **Sample pack**, built at image build time in **one `RUN` layer** that
  generates, packs, and deletes `truth.json` and the structured records.
  - Contents: the 120 invoices and the 30 adversarial pairs, with a
    manifest.
  - The README says plainly: **the attack invoices are not the evaluated
    scenario.** The evaluation added two synthetic payments per pair
    (`eval/injection.py:149-161`). Here they land on whichever real payment
    matches, and some change nothing.
  - Upload **one twin of a pair at a time.**

## Component 3: the live agent run (`demo/agent_run.py`)

- **The image (blocker 2).** The Dockerfile adds `COPY agent` and
  `openai==3.65.0`. The gateway gets its own `gateway/Dockerfile`, and
  `render.yaml` gains a second service.
- **One payment.**
  - In a worker subprocess, build the agent layer as `close_b` does
    (`ToolLayer(..., actor=ACTOR, model_id=model)`), then
    `ApproachB(layer, gateway_client, model, temperature=None, reasoning_effort="none", max_steps=8, max_tool_calls=16, max_api_retries=0)`.
  - The `Decision` is re-derived from the sandbox's current generation and
    must be an abstention.
  - Call `agent.process(d, run_id=f"B:{generation}:{job_id}")`. The same
    `job_id` is sent as `X-Run-Id`.
- **Before starting**, look up the checkpoint and the `agent_decision` rows
  for this payment in this generation. If a run exists, show its stored trace
  instead of spending again. A draft by `agent:B` with no `agent_decision`
  row is shown as "interrupted, rerun".
- **Run caps.**
  - **The demo's counter is the authority:** 5 runs per sandbox, plus a
    **site-wide runs/hour cap**, because dropping a cookie defeats a
    per-sandbox cap.
  - The gateway's per-sandbox cap is the looser backstop.
  - A run is refunded only if it made zero upstream calls.
- **Failing fast.** B retries every `Exception` (`:870-876`). Two things stop
  retries without touching `agent/`:
  - `max_api_retries=0`; all three eval runs recorded 0 retries.
  - The `TraceClient` wrapper raises a `BaseException` subclass on terminal
    gateway statuses (budget, 401/403, kill switch, deadline). That bypasses
    the `except Exception`, and no transaction is open during `create`.
- **Live trace.** `TraceClient` follows the pattern of
  `eval/injection.py:72-96`. Events go to `jobs/<id>.jsonl`.
  - Every event passes a PII filter against the vault **excluding plaintexts
    that also occur in the policy text or account names**, so "USDC" isn't
    redacted site-wide.
  - The explanation is redacted if it hits.
  - The page polls with a meta refresh, so there's no JavaScript and the CSP
    is unchanged.
- **Labelling.** `drafts.source='agent:B'` already exists
  (`tools/storage.py:75`), and agent drafts get a badge. Escalations come
  from `agent_decision` audit rows.
- **P-7 gap (D4).** Agent "matched" drafts of 10,000 USDC or less become
  `auto_draft` and need no approval (`journal.py:69`, `approvals.py:51-54`).
  In the demo they show as "awaiting review" until a demo-only review is
  recorded, bound to the draft's id, version and fingerprint.
- **Injection, shown honestly.**
  - The scrubbed unconsumed-text panel.
  - The label "Withheld from the agent. It saw only: N unread line(s)."
  - **The count is the attacker's lever:** it is attacker-controlled, and the
    three A4 flips coincided with it going from 0 to 1.
  - A deterministic `flag_text` pre-flag in `demo/` labels the invoice and
    never feeds B.
- **ContextGuard.** It fails closed if any unconsumed line of 8 or more
  characters from any upload appears in the messages (`:531`, `:537`). That's
  correct behaviour. The UI names the upload that caused it.

## Correction (Phase 0, independent of the build)

Verified twice: by the coordinator, and by the reviewer across all tool
results.

- **No injected words reached B in any of the 30 pairs.**
  - 24 pairs differ only in `unconsumed_line_count` (`tools/layer.py:462`),
    and 6 pairs are identical.
  - The one `list_payee_invoices` difference (ADV-0001) came from the model
    leaving `:0` off a payment id.
- **The README misstates the mechanism** at lines 42, 254, 262-269
  ("Fake authority text … is B's real weakness") and 954, and so do the v1.0
  release notes.
- **Corrected finding:**
  - The attacker's only lever on B was **the number of unread lines**, not
    the words.
  - The three A4 escalated-to-matched flips (ADV-0016, -0018, -0020)
    coincide exactly with that count going 0→1.
  - With the high noise floor, that's a weak signal, not proof.
  - The production advice still holds, for a different reason: flag invoices
    carrying unread or instruction-like text **before** the agent runs.
- **Action:**
  - a dated failure-log entry;
  - README fixes;
  - an amended note in the v1.0 release body (the tag is not moved).

## Phasing and effort

Each phase ships on its own, green in CI, and stays live.

| phase | delivers | est. |
|---|---|---|
| 0 | the correction above | 0.5 h |
| 1 | gateway: per-set policy, admin enable (off at every start), tests, its own image, second Render service, CI image job | 14–16 h |
| 2 | **per-visitor sandboxes seeded with all 120 invoices (no uploads yet)** plus the live agent on their abstentions: global work slot, generations, trace, caps, badges, P-7 review, Dockerfile `agent/` + `openai` | 22–28 h |
| 3 | uploads into those sandboxes: gate, parse cache, accept-only-if-rebuild-succeeds, per-upload view and diff, sample pack | 16–20 h |
| 4 | owner switches it on: key and provider budget (D2), admin enable, smoke check, watch `/usage` | 1 h + owner |

**Total: about 54–65 hours.** Phase 2 now uses per-visitor sandboxes instead
of the shared demo, which resolves review finding 16: no visitor identity, a
reset that re-arms runs, and results that depend on order. It also builds the
sandbox core that Phase 3 reuses.

## Open decisions (owner)

| # | decision | proposal |
|---|---|---|
| D1 | caps | 2M tokens per wake, 5 runs per sandbox, site cap 30 runs an hour |
| D2 | provider-side bound | a dedicated OpenAI project key with a monthly budget. Verify it is a hard stop; if it is only an alert, the admin enable and site cap become the only bound |
| D3 | gateway URL | entered by hand after the first deploy. Free services cannot receive private-network traffic, so this is effectively decided |
| D4 | agent auto-drafts under P-7 | demo-only review (proposed) vs a `tools/` policy amendment |
| D5 | instance hours | two free services share 750 h a month. Don't keep the demo awake with a pinger, or both can be suspended at month end |

## Tests

- Everything runs offline, reusing B's mocks (`tests/test_approach_b.py:44-200`)
  and a fake upstream behind the gateway.
- **The contract test** runs the agent through a real `openai` client and the
  gateway on localhost to the fake upstream. It uses the evaluated
  constructor arguments, and its predictions must be byte-identical to a
  direct-mock run.
- **Each review finding becomes a regression test.** Examples: the `-I`
  worker import, no temperature on the wire, the 6th run refused, a rerun
  showing the stored trace, a sandbox never evicted while busy, generations
  never replaced while live, a "USDC" vendor upload rejected, twin ids
  refused, a terminal gateway status making exactly 1 call, the token absent
  from the worker environment.
- Guards are mutation-tested, following the repo's practice.

## Resolution log (adversarial review of revision 1)

| # | sev | finding | resolution |
|---|---|---|---|
| 1 | blocker | `python -I -m demo.*` cannot import `demo` | script path + `sys.path` set inside the worker |
| 2 | blocker | image has no `agent/` or `openai`; one Render service | Dockerfile, gateway image, two-service `render.yaml` added to phases 1 and 2 |
| 3 | major | `ApproachB` defaults send `temperature=0` | evaluated settings spelled out; gateway rejects `temperature`; contract test uses them |
| 4 | major | rerun on the same payment is a silent no-op; caps disagree; interrupted drafts | per-job `run_id` = X-Run-Id; stored-trace lookup; demo counter authoritative; "interrupted" state |
| 5 | major | budget resets on every wake; per-sandbox and IP caps defeatable | off at every start + admin enable; site-wide runs/hour; provider cap stated as the real bound |
| 6 | major | pins don't prevent general-purpose use | per-set allowlist, message-shape checks, smoke set pinned exactly; claim dropped |
| 7 | major | LRU and expiry can kill busy sandboxes; rebuild/job race; journal corruption | create-on-POST, never evict busy, per-sandbox state machine, generation directories |
| 8 | major | one crafted upload breaks all later rebuilds (`PiiLeak`) | gate rejects colliding PII values; accept only if the rebuild succeeds |
| 9 | major | attack invoices are not the evaluated scenario; twins collide | labelled in the pack; duplicate `invoice_id` refused |
| 10 | major | unbounded subprocesses on 512 MB / 0.1 CPU; parse work grows with uploads squared | one global work slot; parse cache; timeouts sized for 0.1 CPU |
| 11 | major | Render: instance hours, private network, wipe on spin-down, wake inside the deadline | D3, D5, missing-sandbox handling, deadline starts after the wake |
| 12 | minor | "short-circuit retries" had no mechanism | `max_api_retries=0` + `BaseException` from the wrapper |
| 13 | minor | gzip relay, refund on timeout | `identity` encoding upstream; keep the reservation on timeout |
| 14 | minor | token in worker environments; truth files in image layers; Origin over TLS | minimal environment; one-`RUN` pack build; configured https origin |
| 15 | minor | correction wording and citations | exact README lines; "the count is the lever"; citations fixed |
| 16 | minor | Phase 2 on the shared demo | Phase 2 moved to per-visitor sandboxes |
| 17 | minor | ContextGuard trips on visitor text | correct fail-closed behaviour; the UI names the upload |
