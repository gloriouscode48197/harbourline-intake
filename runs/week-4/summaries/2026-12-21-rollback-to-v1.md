# Eval run 2026-12-21-rollback-to-v1

- Run file: `runs/2026-12-21-rollback-to-v1.jsonl`
- Model: claude-sonnet-5-5, answer prompt v1
- Prices: $2.0 in / $10.0 out per million tokens (claude-sonnet-5-5, checked 2026-12-21)
- Passed: 0 of 1 (0%)
- Mean cost per task: $0.0146; total $0.0146
- Latency (machine work only): p50 10328 ms, p95 10328 ms
- Hard-check failures: [1]; crashed: none; known misses: none

| Tag | Passed | Total | Rate |
|---|---|---|---|
| normal | 0 | 1 | 0% |

| # | Tag | Result | Final state | Evidence | Citations | Confidence | Claude calls | Tokens in/out | Cost | Latency | Failed checks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | normal | FAIL | updated | enough | 4.2a, 5.2, 1.2 | 0.95 | 2 | 4136/629 | $0.0146 | 10328 ms | H5 no agent note in the reply (the customer reply contains [Agent:) |
