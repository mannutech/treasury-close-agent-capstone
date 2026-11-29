# Rules for coding agents in this repo

Read `PROBLEM_STATEMENT.md` before writing anything. It is frozen and authoritative. `DECISIONS.md` carries the reasoning and the amendment trail.

1. **Secrets.** The model key lives in a local `.env` that is git-ignored. Never read, print, log or commit it. Never ask for it. Every test runs against a mock model with no network.
2. **Stay in your lane.** Work only in the directories your task card assigns, on your own branch. Do not edit another session's directory.
3. **Isolation is deliberate.** Each card lists files you must not open. Those boundaries exist so that two components which check each other are not written by the same author. Ignoring one silently destroys the result it protects.
4. **Money is integer base units.** USDC, 6 decimals. No floating point arithmetic anywhere, including in tests.
5. **The model never does arithmetic**, and never decides matching. Both live in deterministic code.
6. **Permissions live in the tool layer**, not in the prompt. No tool posts, pays or approves.
7. **Frozen artefacts.** Never change `truth.json`, the seed, or any threshold after results have been seen.
8. **Determinism.** Same seed, byte-identical output. No wall-clock, no `uuid4`, no unseeded random in anything that produces data.
9. **Failure log.** Append a dated entry to the failure log in `README.md` whenever something does not work, with what you tried and what you changed. This is graded.
10. **Unclear requirement?** State the assumption in your summary and in the pull request. Do not guess silently, and do not amend the spec yourself.
