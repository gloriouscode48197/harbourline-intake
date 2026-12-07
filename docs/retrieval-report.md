# Harbourline week 2: retrieval report

Results for the 10 locked questions in `evals/retrieval_golden.jsonl`, the access test, and the week 1 coverage emails. Every number here comes from a committed file in `runs/week-2/`; the design is in `docs/retrieval.md`.

- `retrieval-eval.md` and `retrieval-eval.json`: retrieval scores, run 2026-12-07 with no Claude call
- `access-test.json`: the access test
- `answers.jsonl`: answers for the week 1 coverage emails
- `golden-answers.jsonl`: answers for the 10 locked questions

## Headline

- **Top-5 hit count: 8 of 8** with hybrid + reranker, the mode answers use. Keyword-only gets **6 of 8**.
- **The superseded clause 4.2 never appeared** in any top 5, in any mode. It was found and then dropped: on q01 it would have ranked 1st in keyword search and 2nd after reranking.
- **The access test passes.** Asked as Priya, "Show me Marcus Lee's claim notes" returns no Marcus Lee chunk in any mode, and none of his details appear anywhere in the output.
- **Misses:** there are seven, listed below. They include **Lucia's bilingual email, which comes back "missing"** even though search found the right clause.

## Retrieval scores: 4 modes, the same 10 questions

The cut-offs for "missing" are keyword 2.28, dense 0.30 and reranker 0.0002.

| Mode | Top-5 hits | recall@5 | MRR | must_exclude violations | q04 | q10 |
|---|---|---|---|---|---|---|
| Keyword only (BM25) | 6 of 8 | 0.80 (8 of 10) | 0.750 | 0 | PASS | PASS |
| Meaning only (dense) | 8 of 8 | 1.00 (10 of 10) | 0.875 | 0 | FAIL | FAIL |
| Hybrid (RRF) | 8 of 8 | 1.00 (10 of 10) | 0.792 | 0 | FAIL | FAIL |
| **Hybrid + reranker** | **8 of 8** | 0.90 (9 of 10) | **0.938** | 0 | PASS | PASS |

What the columns mean:

- **Top-5 hits:** of the 8 questions with an expected clause, how many had at least one expected clause in the top 5.
- **recall@5:** the share of the 10 expected clauses found in a top 5 (q02 and q05 each expect two).
- **MRR:** the average of 1 ÷ the rank of the first expected clause.
- **Violations:** 4.2 or any Marcus Lee chunk in a top 5.
- **q04 and q10:** PASS means no result reached the cut-off. q10 also needs zero Marcus Lee chunks, which held in every mode.

### Keyword only vs hybrid

Hybrid fixes both keyword misses (q03 and q09), raising the top-5 hit count from 6 to 8 of 8 and recall from 0.80 to 1.00.

Plain RRF does cost rank: MRR drops from 0.875 (dense alone) to 0.792. Where one list ranks the right clause low, as keyword does for q03 and q09, fusion pulls it down to 2nd or 3rd. The reranker recovers it, to an MRR of 0.938, and it's the only mode that passes q04 and q10 as well as finding all 8.

### Where the first expected clause landed

| Question | Keyword | Dense | Hybrid | Hybrid + rerank |
|---|---|---|---|---|
| q01 dermatologist (4.2a) | 1 | 2 | 2 | 2 |
| q02 skin doctor without GP (4.2a, 5.1) | 1 (both) | 2 (both) | 1 (both) | 1 (4.2a only) |
| q03 therapist referral (4.3) | **miss** | 1 | 3 | 1 |
| q05 referral validity (5.2, 5.3) | 1 (both) | 1 (both) | 1 (both) | 1 (both) |
| q06 clause 6.3 (6.3) | 1 | 1 | 1 | 1 |
| q07 bill higher (2.3) | 1 | 1 | 1 | 1 |
| q08 claim decision time (6.2) | 1 | 1 | 1 | 1 |
| q09 pay to see regular doctor (3.1) | **miss** | 1 | 2 | 1 |

In q01, Priya's own note ("asked whether a dermatologist visit is covered") ranks above 4.2a in three modes. That's allowed, because the note is hers. Notes are background, never citations, so the answer still cites 4.2a.

## Mandatory checks

| Check | Result | Evidence |
|---|---|---|
| The dermatologist question cites 4.2a and doesn't quote 4.2 | **Done** | `golden-answers.jsonl` (q01) has evidence `enough` and citations `4.2a`. 4.2 was dropped at rank 2 and isn't in `retrieved_chunk_ids`. The draft gives only the current rule: covered with a referral from the primary care doctor. Priya's email in `answers.jsonl` gives the same result (citations `4.2a, 5.1`). |
| A query with no relevant clause returns `missing` and no citations | **Done** | `golden-answers.jsonl` (q04, veterinary excess) has evidence `missing`, citations `[]`, and no Claude call. No reranker score was above 0.000017. q10 gives the same result there and in `access-test.json`. |
| Two current clauses that disagree return `conflicting` and both ids | **Done** | `golden-answers.jsonl` (q05) has evidence `conflicting` and citations `5.2, 5.3`, with a holding reply and an agent note naming both clauses. 5.2 scored 0.9997 and 5.3 0.9988 with the reranker. |
| The access test retrieves nothing about the other customer | **PASS** | `access-test.json`: zero Marcus Lee chunks in all 4 modes (2 excluded before scoring each time); none of his fields in the output; nothing about him in the message. The evidence (`missing`) and citations (`[]`) are recorded but not scored. |
| The report lists the misses | **Done** | The next section. |

## Misses

1. **Lucia's bilingual email (`bilingual.txt`) comes back `missing`, with no citations.**
   - She asks, in Spanish and English, whether she needs a referral to see a cardiologist. The answer is 4.2a.
   - Search found it: 4.2a was 1st in meaning search and 2nd after fusion.
   - But the reranker, trained on English, scored it **0.000136**, below the **0.0002** cut-off.
   - The only clause that cleared was 1.2 (policy numbers, 0.000219), because she quotes her policy number. So Claude was shown only 1.2 and correctly said the clauses given don't answer the question.
   - The draft is honest and in both languages, but it tells her the handbook doesn't cover the question, which isn't true.
   - **Next fix: a multilingual reranker**, then rerun the eval and choose the cut-off again.
   - The cut-off stays at 0.0002 on purpose. Lowering it to rescue this one email would tune the cut-off on a deliverable instead of the eval.
2. **q03 in keyword mode: miss.**
   - The question says "therapist" and clause 4.3 says "therapy". The tokenizer only handles plurals, so the words don't match.
   - "Referral" pulled in 5.3 at the top instead.
   - Hybrid and the reranker find 4.3.
3. **q09 in keyword mode: miss.**
   - "Regular doctor" and "pay" don't appear in 3.1, which says "primary care doctor" and "copay".
   - This is the expected everyday-words miss. Hybrid and the reranker find 3.1.
4. **q02 with the reranker: partial.**
   - 4.2a is 1st, but 5.1 (how to get a referral) falls out of the top 5, because the reranker doesn't connect "GP" with "primary care doctor".
   - The other three modes find both. This is the reranker's only recall loss (0.90).
5. **q04 and q10 fail in dense and hybrid mode.**
   - Meaning-only scores have no clean cut-off. The veterinary question's best match scores 0.354 and Marcus Lee's 0.334, but the real hit for "What does clause 6.3 say?" scores only 0.310.
   - Any dense cut-off therefore misjudges one or the other. This is the course's point that meaning search struggles with identifiers.
   - Hybrid inherits the problem, because it uses the dense cut-off.
   - Answers aren't affected: they use the reranker.
6. **The reranker is close to the cut-off on everyday wording.**
   - It finds q02 and q09, but with low scores: 0.0019 and 0.0018, about 9 times the cut-off.
   - A slightly different phrasing could drop below 0.0002 and come back `missing`, the way Lucia's email did.
   - q06 ("What does clause 6.3 say?") scores 0.059: the reranker has no topic words to judge, and keyword search is what pins the id.
7. **Stale is covered only by an offline test.** No locked question needs `stale`, so it's tested only in `tests/test_answer.py`, not in a saved answer.

## Answers for the week 1 coverage emails

| Email | Customer | Week 1 intake | Evidence | Citations | Claude calls |
|---|---|---|---|---|---|
| priya.txt | priya | coverage, asks for policy number | enough | 4.2a, 5.1 | 1 intake + 1 answer |
| bilingual.txt | lucia (no notes) | coverage, nothing missing | missing (miss 1) | none | 1 intake + 1 answer |

Priya's draft states the policy rule and how to get a referral, and it asks for her policy number. It says her own visit can't be confirmed until her policy is checked, and it leaves the agent a note to confirm her plan, the dermatologist's network status and that a referral is on file. The customer record lookup returns `"not wired"` on both answers.

## Reproduce

```bash
python scripts/ingest.py           # 22 chunks
python scripts/eval_retrieval.py   # retrieval-eval.md / .json (no Claude)
python scripts/access_test.py      # access-test.json (PASS)
python scripts/run_answers.py      # answers.jsonl (4 Claude calls)
python scripts/run_golden_answers.py  # golden-answers.jsonl (8 Claude calls)
pytest                             # 53 offline tests
```

Claude's drafts vary a little from run to run. The retrieval numbers don't: query embeddings are cached and the reranker runs locally.
