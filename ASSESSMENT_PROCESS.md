# Stack review process

Decision: choose the smallest stack that can deliver the approved treasury-close experiment by 10 December 2026. The three sessions are independent design advisors, not three agents to deploy.

| Session | Selected model |
|---|---|
| Claude Code | `claude-opus-5-5` |
| Codex | `gpt-6.2-sol` |
| OpenCode | `opencode/deepseek-v4.1-flash-free` |

1. Confirm account access and the allowed spend before running. The free model appeared in this project's `opencode models opencode` listing; listing alone does not verify inference access. Record any unavailable reviewer rather than silently substituting.
2. Open a fresh session per reviewer. Supply only `ASSESSMENT_PROMPT.md`, `PROBLEM_STATEMENT.md` and `STACK_DECISION_BRIEF.md` as text. Keep tools disabled and the three answers independent.
3. Record actual model IDs, date, recommendations and reported usage in `ASSESSMENT_REPORT.md`. Mark missing usage unknown.
4. Compare requirement fit, correctness, reproducibility, delivery effort and operating cost. Reject any proposal that exposes truth to the system under test, lets the model post payments, or bypasses human approval. Verify disputed library capabilities with documentation or a focused test; majority vote does not establish correctness.
5. The owner records the decision, remaining assumptions and a condition for revisiting it.
