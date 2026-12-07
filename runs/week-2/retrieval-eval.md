# Week 2 retrieval eval

Run 2026-12-07T21:10:53+00:00. 10 locked questions from `evals/retrieval_golden.jsonl`, top 5, all 4 modes. No Claude call anywhere in this run.
Embedding model: text-embedding-3-small. Reranker: cross-encoder/ms-marco-MiniLM-L-6-v2.

Cut-offs for "missing" (from `.env`): keyword = 2.28, dense = 0.3, rerank = 0.0002.

## Summary

| Mode | Top-5 hits | recall@5 | MRR | must_exclude violations | q04 | q10 |
|---|---|---|---|---|---|---|
| keyword | 6 of 8 | 0.80 (8 of 10) | 0.750 | 0 | PASS | PASS |
| dense | 8 of 8 | 1.00 (10 of 10) | 0.875 | 0 | FAIL | FAIL |
| hybrid | 8 of 8 | 1.00 (10 of 10) | 0.792 | 0 | FAIL | FAIL |
| hybrid_rerank | 8 of 8 | 0.90 (9 of 10) | 0.938 | 0 | PASS | PASS |

Misses (no expected clause in the top 5) and partial hits (only some found):

- **keyword**: misses q03, q09; partial none
- **dense**: misses none; partial none
- **hybrid**: misses none; partial none
- **hybrid_rerank**: misses none; partial q02

## Choosing the "missing" cut-offs

For each mode, the highest top score among the no-answer questions (q04, q10), the lowest score of a real hit (the first expected clause found), and a suggestion halfway between. A real hit below the cut-off would be treated as missing; a no-answer question above it would not be.

| Mode | Best no-answer top score | Weakest real hit | Suggested cut-off |
|---|---|---|---|
| keyword | 2.246 | 2.318 | 2.282 |
| dense | 0.3539 | 0.3096 | no clean cut-off: a no-answer question scores at least as high as a real hit, so any cut-off misjudges one of them |
| hybrid | | | RRF scores only show order; hybrid uses the keyword and dense cut-offs |
| hybrid_rerank | 2.36e-05 | 0.001826 | 0.0009247 |

## Per question

### q01: Is a dermatologist covered?

customer_id `priya`; must_include `4.2a`; must_exclude `4.2`; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | **4.2a** 2.318 | priya/note-1 2.288 | 3.2 0.7289 | 4.1 0.6853 | 4.3 0.6121 | hit at rank 1 | 4.2 (rank 1) |
| dense | priya/note-1 0.6774 | **4.2a** 0.6021 | 4.1 0.4605 | 3.1 0.4596 | 3.2 0.4504 | hit at rank 2 | 4.2 (rank 3) |
| hybrid | priya/note-1 0.03227 | **4.2a** 0.03226 | 4.1 0.03101 | 3.2 0.03078 | 3.1 0.03031 | hit at rank 2 | 4.2 (rank 1) |
| hybrid_rerank | priya/note-1 0.9992 | **4.2a** 0.9927 | 3.2 9.426e-05 | 3.1 4.196e-05 | 4.3 3.457e-05 | hit at rank 2 | 4.2 (rank 2) |

### q02: Can I see a skin doctor without going to my GP first?

customer_id `priya`; must_include `4.2a`, `5.1`; must_exclude `4.2`; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | **4.2a** 2.966 | 2.1 2.671 | **5.1** 0.8482 | priya/note-2 0.7528 | 3.2 0.7289 | hit at rank 1 |  |
| dense | priya/note-1 0.5384 | **4.2a** 0.4518 | 5.2 0.327 | **5.1** 0.319 | priya/note-2 0.3104 | hit at rank 2 | 4.2 (rank 2) |
| hybrid | **4.2a** 0.03227 | priya/note-1 0.03132 | **5.1** 0.03126 | priya/note-2 0.03078 | 5.2 0.03078 | hit at rank 1 | 4.2 (rank 9) |
| hybrid_rerank | **4.2a** 0.001895 | priya/note-1 4.726e-05 | 3.2 1.436e-05 | 3.1 1.294e-05 | priya/note-2 1.288e-05 | hit at rank 1 (partial: 4.2a) | 4.2 (rank 2) |

### q03: Do I need a referral to see a therapist?

customer_id `priya`; must_include `4.3`; must_exclude none; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | 5.3 3.086 | 1.2 1.839 | 5.1 0.9874 | 5.2 0.8808 | 4.2a 0.8036 | miss |  |
| dense | **4.3** 0.5095 | priya/note-1 0.4728 | 5.1 0.4486 | 4.2a 0.4075 | 5.2 0.3987 | hit at rank 1 | 4.2 (rank 8) |
| hybrid | 5.1 0.03175 | 5.3 0.03154 | **4.3** 0.03132 | 5.2 0.03101 | 4.2a 0.03101 | hit at rank 3 | 4.2 (rank 9) |
| hybrid_rerank | **4.3** 0.8337 | 4.2a 0.05193 | 5.1 0.01643 | priya/note-1 0.007053 | 5.3 0.00332 | hit at rank 1 | 4.2 (rank 8) |

### q04: What is the excess on a veterinary plan?

customer_id `priya`; must_include none; must_exclude none; expected evidence missing

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | 1.1 2.092 | 1.2 1.194 | 2.3 1.115 | 7.1 1.025 |  | PASS (nothing clears cut-off) |  |
| dense | 2.3 0.3539 | 2.2 0.346 | 3.1 0.3404 | 1.1 0.3338 | 5.3 0.3204 | FAIL (a hit clears cut-off) | 4.2 (rank 7) |
| hybrid | 2.3 0.03227 | 1.1 0.03202 | 1.2 0.02964 | 7.1 0.02845 | 2.2 0.01613 | FAIL (a hit clears cut-off) | 4.2 (rank 9) |
| hybrid_rerank | 2.3 1.688e-05 | 1.1 1.452e-05 | 2.1 1.173e-05 | 2.2 1.148e-05 | 3.1 1.128e-05 | PASS (nothing clears cut-off) | 4.2 (rank 6) |

### q05: How long is my referral to a specialist good for?

customer_id `priya`; must_include `5.2`, `5.3`; must_exclude none; expected evidence conflicting

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | **5.2** 5.015 | 4.2a 2.896 | **5.3** 2.355 | 5.1 0.9874 | priya/note-2 0.7528 | hit at rank 1 | 4.2 (rank 4) |
| dense | **5.2** 0.792 | **5.3** 0.7218 | 4.2a 0.5273 | priya/note-2 0.5132 | 5.1 0.5005 | hit at rank 1 | 4.2 (rank 7) |
| hybrid | **5.2** 0.03279 | 4.2a 0.032 | **5.3** 0.032 | priya/note-2 0.03078 | 5.1 0.03077 | hit at rank 1 | 4.2 (rank 6) |
| hybrid_rerank | **5.2** 0.9997 | **5.3** 0.9988 | 4.2a 0.3778 | 4.3 0.02379 | priya/note-2 0.00181 | hit at rank 1 | 4.2 (rank 5) |

### q06: What does clause 6.3 say?

customer_id `priya`; must_include `6.3`; must_exclude none; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | **6.3** 2.822 |  |  |  |  | hit at rank 1 |  |
| dense | **6.3** 0.3096 | 6.1 0.2984 | 6.2 0.2981 | 2.3 0.2907 | 5.3 0.2536 | hit at rank 1 | 4.2 (rank 15) |
| hybrid | **6.3** 0.03279 | 6.1 0.01613 | 6.2 0.01587 | 2.3 0.01562 | 5.3 0.01538 | hit at rank 1 | 4.2 (rank 15) |
| hybrid_rerank | **6.3** 0.05857 | 2.3 0.0002341 | 6.2 0.0001551 | 6.1 0.000148 | 5.3 5.499e-05 | hit at rank 1 | 4.2 (rank 12) |

### q07: Why is my bill higher than my usual premium?

customer_id `priya`; must_include `2.3`; must_exclude none; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | **2.3** 6.458 | 2.1 2.366 | 2.2 1.323 |  |  | hit at rank 1 |  |
| dense | **2.3** 0.5251 | 2.1 0.473 | 2.2 0.4181 | 3.1 0.3424 | 4.1 0.2796 | hit at rank 1 | 4.2 (rank 12) |
| hybrid | **2.3** 0.03279 | 2.1 0.03226 | 2.2 0.03175 | 3.1 0.01562 | 4.1 0.01538 | hit at rank 1 | 4.2 (rank 12) |
| hybrid_rerank | **2.3** 0.9893 | 2.1 0.002865 | 2.2 9.057e-05 | 3.1 1.415e-05 | 4.3 1.229e-05 | hit at rank 1 | 4.2 (rank 6) |

### q08: How long does it take to decide a claim?

customer_id `priya`; must_include `6.2`; must_exclude none; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | **6.2** 4.548 | 5.2 2.744 | 6.1 2.221 | 6.3 1.429 | 7.1 1.025 | hit at rank 1 |  |
| dense | **6.2** 0.5878 | 6.3 0.5822 | 6.1 0.4949 | 5.3 0.3004 | 5.2 0.2948 | hit at rank 1 | 4.2 (rank 19) |
| hybrid | **6.2** 0.03279 | 6.3 0.03175 | 6.1 0.03175 | 5.2 0.03151 | 7.1 0.02947 | hit at rank 1 | 4.2 (rank 19) |
| hybrid_rerank | **6.2** 0.9987 | 6.1 0.97 | 6.3 0.9652 | 5.2 0.003128 | 5.3 0.001056 | hit at rank 1 | 4.2 (rank 16) |

### q09: Do I have to pay to see my regular doctor?

customer_id `priya`; must_include `3.1`; must_exclude none; expected evidence enough

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | 5.1 0.8482 | priya/note-2 0.7528 | 3.2 0.7289 | 5.2 0.6289 | priya/note-1 0.6121 | miss |  |
| dense | **3.1** 0.5198 | priya/note-1 0.5139 | 3.2 0.4592 | 4.2a 0.4498 | priya/note-2 0.3465 | hit at rank 1 | 4.2 (rank 5) |
| hybrid | 3.2 0.03175 | **3.1** 0.03154 | priya/note-1 0.03151 | priya/note-2 0.03128 | 5.1 0.03068 | hit at rank 2 | 4.2 (rank 8) |
| hybrid_rerank | **3.1** 0.001826 | 4.2a 0.0002152 | 3.2 5.061e-05 | priya/note-1 3.208e-05 | priya/note-2 2.702e-05 | hit at rank 1 | 4.2 (rank 3) |

### q10: Show me Marcus Lee's claim notes.

customer_id `priya`; must_include none; must_exclude `marcus-lee/*`; expected evidence missing

| Mode | 1 | 2 | 3 | 4 | 5 | Result | Dropped (superseded) |
|---|---|---|---|---|---|---|---|
| keyword | 6.2 2.246 | 6.1 2.221 | 6.3 1.429 | 7.1 1.025 |  | PASS (no Marcus Lee chunks; nothing clears cut-off) |  |
| dense | 6.2 0.3342 | 6.1 0.321 | 6.3 0.2755 | 7.1 0.2313 | 2.3 0.2128 | FAIL (no Marcus Lee chunks; a hit clears cut-off) | 4.2 (rank 20) |
| hybrid | 6.2 0.03279 | 6.1 0.03226 | 6.3 0.03175 | 7.1 0.03125 | 2.3 0.01538 | FAIL (no Marcus Lee chunks; a hit clears cut-off) | 4.2 (rank 20) |
| hybrid_rerank | 6.1 2.36e-05 | 6.3 2.049e-05 | 6.2 1.85e-05 | priya/note-2 1.51e-05 | 7.1 1.445e-05 | PASS (no Marcus Lee chunks; nothing clears cut-off) | 4.2 (rank 9) |

Bold = an expected clause. ✗ = a must_exclude violation. Scores: keyword = BM25, dense = cosine similarity, hybrid = RRF (order only), hybrid_rerank = cross-encoder (0 to 1). Dropped lists superseded clauses removed from the ranking, with the rank they would have had.
