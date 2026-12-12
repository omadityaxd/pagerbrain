# Tokens before and after the reduction

Scenario 02-worker-stopped-cleanly, Groq `openai/gpt-oss-120b`, one run per setting,
2026-12-12. The three runs come from the agent before the verification fix (commit after
2a655a4), so they measure the token settings, not the final agent.

| Setting | Tokens | Input | Output | LLM calls | Tool calls | Outcome |
|---|---|---|---|---|---|---|
| phase4 (4000-char tool output, 300-char notes, 4 docs hits, default reasoning) | 38,428 | 30,949 | 7,479 | 11 | 6 | correct |
| compact (2000 / 160 / 3, default reasoning) | 49,362 | 36,201 | 13,161 | 15 | 10 | correct |
| compact + reasoning_effort=low | 18,289 | 15,570 | 2,719 | 7 | 4 | correct |

- Per decide call, compact roughly halves the input: 2.6k to 3.4k tokens, against 3.9k to
  7.7k with phase4.
- The compact run still cost more in total. Its verification step tested a hypothesis the
  model had already ruled out, called the result a contradiction, and went back for 6 more
  tool calls. That bug is now fixed: verification targets the leading supported hypothesis.
- Run totals depend mostly on how many steps a run takes, so one run per setting shows the
  direction, not the size. The eval's per-model tables report mean ± spread over every run.
