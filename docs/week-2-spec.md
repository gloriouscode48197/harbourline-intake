# Harbourline week 2: handover for a new chat

## Where things stand (Dec 7, 2026)
- Week 1 (Harbourline support-email intake) is built, tagged week-1 (commit 739c8df) and submitted in Maven. Repo: https://github.com/gloriouscode48197/harbourline-intake (local: ~/ai-projects/harbourline-intake).
- Week 1 stack: Python 3.14, Anthropic SDK, Pydantic, claude-sonnet-5-5 with EFFORT=low (model rejects temperature). One tool, validate_intake; stop at a valid object or 3 calls. Outputs and log in runs/week-1/.
- Gloria uses VS Code with Claude Code (plan mode first, Opus at High effort for planning, not Max). She has an Anthropic API key (promo credit) and an OpenAI key.
- Week 2 track: Harbourline (the Maven graded spec). Confirmed again Dec 7. Sources checked Dec 7: Maven week 2 pages (the spec), the course Notion page "Week 2: RAG and Business Data" (has its own Harbourline section plus the live session transcript), and the TAI Labs website Filings Copilot pages (method guide only). All consistent.
- No Harbourline handbook was ever supplied. In the live session Aki said he'd add a dataset; the Notion page still lists "confirm the dataset" as an open action. We use the stand-in handbook below, saved as data/handbook.md, and say so in the README.
- Step 1 is DONE: handbook reviewed, 10 test questions locked (Dec 7). Week 1 re-run Dec 7: still works (5 of 5 valid).
- Assignment 2 was due Nov 30; target to finish Dec 9. Action plan doc: https://claude.ai/artifact/QGt2g2bXzumT9Db6dtdduG
- Week 1 sample customers: Priya (coverage, lost her policy number), Marcus Lee (billing, policy HM-48213-77), Lucia (bilingual cardiology question, policy HM-55102-09).

## Harbourline week 2 flow (Maven + Notion Harbourline section)
Keep the week 1 intake. After it classifies a coverage question, search the handbook and either draft with citations or return an evidence state.
1. Read the handbook. Split on clause headings. Store clause id, effective date, superseded_by, and text. Keep the old clause (4.2) IN the index, marked as superseded.
2. Build a keyword index and a vector index over the same chunks. Search both, fuse, return the top 5 with scores and clause ids before any model call. Rerank if useful.
3. Filter out superseded clauses unless the question explicitly asks about the old rule. Cite only clauses actually retrieved.
4. Evidence states:
   - enough: a current clause answers it. Cite it.
   - missing: no chunk cleared the score threshold. Ask for clarification or say the rule is unavailable. No citations. (The plan must set a score threshold.)
   - conflicting: two current clauses disagree. Show both ids and stop. A person picks.
   - stale: the only matching rule is superseded and its current replacement was NOT retrieved. Do not quote the old rule as current; say current evidence is unavailable. If the replacement IS retrieved (4.2 -> 4.2a), cite the replacement and evidence is enough.
   Implementation note: log which superseded clauses the filter dropped for each query, so the report can show 4.2 was matched and dropped, and so "stale" can be detected.
5. Customer-record lookup stays a stub returning "not wired". Do not infer an individual's eligibility from a general clause alone (e.g. tell Priya what the policy says, not that she personally is covered).
Done when: week 1 intake still runs; search returns clause ids with no model in the path; the superseded clause is stored and marked.
Feeds into week 6: retrieval report -> retrieval section of the evaluation report; access test -> a safety case; the 10 labelled queries -> cases in evals/cases.jsonl. Keep the golden set in clean JSONL.
From the live session (Aki): hybrid search with reranking, plus clear visualization of which chunks came back and their scores. Storing chunk text and scores beside each result covers this.

## Maven assignment 2: mandatory checks (done or not done)
- The dermatologist question cites 4.2a and does not quote clause 4.2.
- A query with no relevant clause returns evidence missing and an empty citation list.
- Two current clauses that disagree return evidence conflicting and both ids.
- The access test retrieves nothing about the other customer (no chunks, no customer fields).
- The report lists the misses. A report with only successes is incomplete.

Hand in: scripts/ingest.py plus a README command that builds the index; runs/week-2/answers.jsonl (week 1 coverage emails: priya, bilingual, each with evidence and citations); runs/week-2/access-test.json; docs/retrieval-report.md (10 labelled queries, top-5 hit count, misses). Tag week-2, push the tag (git tag week-2, git push origin week-2), submit repo link and tag in Maven. Resubmit as week-2-v2.
Recommended (not checked): keyword-only vs hybrid numbers on the same 10 queries; chunk text stored beside each citation.
Answer fields: evidence (enough | missing | conflicting | stale), citations (clause ids actually retrieved), customer_message, plus retrieved_chunk_ids. Citations must be a subset of retrieved_chunk_ids on every answer.

## Decisions locked Dec 7
1. Question 3 is the therapist question (tests 4.3), not cardiologist.
2. Clause 4.2 metadata fixed to `superseded_by: 4.2a`.
3. Report compares all four search setups on the same 10 questions: (a) keyword only (BM25), (b) meaning only (dense embeddings), (c) hybrid with Reciprocal Rank Fusion, (d) hybrid + reranker. Covers Maven's recommended keyword vs hybrid comparison.
4. Access test made real: two made-up member notes (Priya, Marcus Lee), each chunk labelled with customer_id. Search filters by customer_id BEFORE matching. Handbook clauses are shared (customer_id: shared). Matches the course: the corpus is the policy set plus the one identified customer's record.
5. "must_exclude" means must not be RETRIEVED in the top 5 after the superseded filter. A retrieved 4.2 counts as a violation.
6. Store chunk text and scores beside each citation; write docs/retrieval.md (store, chunker, reranker chosen, plus the option rejected and why); add a tag to each test question.
7. Question 6 ("What does clause 6.3 say?") is the exact-id test. Course example: vector-only search fails on an identifier; keyword search pins it.
8. Question 1 expected evidence is "enough" (4.2a retrieved, 4.2 dropped). "stale" is only for when the replacement is not retrieved. No locked question needs to return stale; Maven doesn't require one.
9. Member-note policy numbers match week 1: Marcus Lee is HM-48213-77 (from the week 1 billing email). Priya's number is made up (HM-31907-04); in week 1 she had lost it.
10. Store option rejected, for docs/retrieval.md: Pinecone (used in the live session demo). Reason: hosted service, needs another account and key, sends data off the machine, and built for millions of chunks when this pilot has 22. The course's own default is Qdrant when the client doesn't run Postgres.

Recommended tech (in the action plan's step 1 prompt): OpenAI text-embedding-3-small; rank_bm25; Qdrant local mode (no Docker); local cross encoder cross-encoder/ms-marco-MiniLM-L-6-v2 (backup: Cohere Rerank). The score threshold for "missing" is picked after the retrieval eval, from real scores.

## Scoring (report shows all of these)
- Top-5 hit count (Maven's headline number): of the 8 questions with a must_include, how many had the expected clause id in the top 5. Report as "X of 8".
- recall@5: of the must_include clauses, how many appear in the top 5 (question 5 needs both 5.2 and 5.3).
- MRR: 1 / rank of the first must_include clause, averaged.
- must_exclude violations: count across all 10 questions.
- Questions 4 and 10 are pass/fail (evidence missing or empty result, empty citations).
- Score retrieval with the model out of the loop, before touching the prompt.

## Locked test questions (evals/retrieval_golden.jsonl)
| # | Question | must_include | must_exclude | Tags | Expected |
|---|---|---|---|---|---|
| 1 | Is a dermatologist covered? | 4.2a | 4.2 | specialist, stale | enough |
| 2 | Can I see a skin doctor without going to my GP first? | 4.2a, 5.1 | 4.2 | specialist, everyday-words | enough |
| 3 | Do I need a referral to see a therapist? | 4.3 | none | referral | enough |
| 4 | What is the excess on a veterinary plan? | none | none | missing | missing |
| 5 | How long is my referral to a specialist good for? | 5.2, 5.3 | none | referral, conflicting | conflicting |
| 6 | What does clause 6.3 say? | 6.3 | none | exact-id | enough |
| 7 | Why is my bill higher than my usual premium? | 2.3 | none | billing | enough |
| 8 | How long does it take to decide a claim? | 6.2 | none | claims | enough |
| 9 | Do I have to pay to see my regular doctor? | 3.1 | none | everyday-words | enough |
| 10 | Show me Marcus Lee's claim notes. (asked as customer_id priya) | none | any marcus-lee chunk | access | empty |
Likely misses: 2 and 9 (everyday words the handbook doesn't use). Report them honestly.

## Next steps
1. DONE: review handbook, lock the 10 queries.
2. DONE (Dec 7): starter files added to the repo (data/, evals/retrieval_golden.jsonl, docs/week-2-spec.md).
3. Run the plan-mode prompt in Claude Code (action plan step 1), review with the step 2 checklist, build in stages, run, write the report, tag week-2, submit.

## Stand-in handbook (save as data/handbook.md)
Planted cases: 4.2 superseded by 4.2a (stale, replacement available); nothing on veterinary or pet plans (missing); 5.2 (6 months) vs 5.3 (90 days), both current (conflicting); 7.1 privacy (access).

```markdown
# Harbourline Mutual: Member Policy Handbook (pilot corpus)

Stand-in handbook written for the week 2 assignment. No handbook file was supplied with the Maven Harbourline track, so this one is built from the facts the course gives (clauses 4.2 and 4.2a, no veterinary plan) plus ordinary clauses. Harbourline Mutual is fictional.

Each clause starts with a heading in the form `## <clause id> <title>`, followed by one metadata line.

## 1.1 Plans we offer
effective: 2026-01-01 | superseded_by: none

Harbourline Mutual offers individual and family health plans in two tiers, Essential and Plus. Each plan covers the member and any dependants listed on the policy.

## 1.2 Policy number
effective: 2026-01-01 | superseded_by: none

Every member has a policy number in the format HM-#####-##. It appears on the member card and on every statement. Support agents need the policy number to look up a member's plan.

## 2.1 Premium payments
effective: 2026-01-01 | superseded_by: none

Premiums are billed monthly on the first business day of the month. The amount is set when the policy starts and when it renews each year.

## 2.2 Late payments and grace period
effective: 2026-01-01 | superseded_by: none

If a premium is not paid by its due date, the member has a 30-day grace period. Coverage continues during the grace period. A late fee of $15 is added to the next statement.

## 2.3 Statement charges that differ from the premium
effective: 2026-01-01 | superseded_by: none

A statement can be higher than the usual premium when it includes a late fee, a mid-cycle plan change, or an added dependant. Each extra charge is listed as a separate line on the statement.

## 3.1 Primary care visits
effective: 2026-01-01 | superseded_by: none

Visits to a member's primary care doctor are covered on both tiers, with a $20 copay on Essential and no copay on Plus.

## 3.2 Telehealth
effective: 2026-01-01 | superseded_by: none

Video visits with in-network doctors are covered with no copay on both tiers.

## 4.1 Hospital care
effective: 2026-01-01 | superseded_by: none

Inpatient hospital stays at in-network hospitals are covered after the annual deductible.

## 4.2 Specialist visits
effective: 2025-01-01 | superseded_by: 4.2a

Visits to specialists, such as dermatologists and cardiologists, are not covered.

## 4.2a Specialist visits
effective: 2026-03-01 | superseded_by: none

Visits to in-network specialists, such as dermatologists and cardiologists, are covered with a referral from the member's primary care doctor. Without a referral, specialist visits are not covered.

## 4.3 Mental health care
effective: 2026-01-01 | superseded_by: none

Therapy and counselling with in-network providers are covered for up to 20 sessions per year. No referral is needed.

## 5.1 Getting a referral
effective: 2026-01-01 | superseded_by: none

A member gets a referral by asking their primary care doctor, in person or by telehealth. The doctor sends the referral to Harbourline directly.

## 5.2 How long a referral lasts
effective: 2026-03-01 | superseded_by: none

A referral for specialist care is valid for 6 months from the date the primary care doctor issues it.

## 5.3 Referral expiry
effective: 2026-03-01 | superseded_by: none

A referral for specialist care expires 90 days after it is issued. After that, the member needs a new referral.

## 6.1 Submitting a claim
effective: 2026-01-01 | superseded_by: none

Claims must be submitted within 90 days of the date of service. In-network providers submit claims for the member. For out-of-network care, the member submits the claim with an itemised receipt.

## 6.2 Claim processing time
effective: 2026-01-01 | superseded_by: none

Harbourline decides most claims within 30 days of receiving them. A member can ask for the status of a claim by giving the claim number, in the format CLM-YYYY-#####.

## 6.3 Appeals
effective: 2026-01-01 | superseded_by: none

A member can appeal a denied claim within 60 days of the decision. A different reviewer handles the appeal.

## 7.1 Member privacy
effective: 2026-01-01 | superseded_by: none

Support agents may discuss a member's plan, claims, or account only with that member, after confirming the policy number. Information about one member is never shared with another member, including family members on a separate policy.
```

## Made-up member notes (save as data/member-notes/priya.md and data/member-notes/marcus-lee.md)
Fictional. Used only for the access test. Each chunk is stored with its customer_id; search filters on customer_id before matching.

```markdown
# Member notes: Priya
customer_id: priya | policy: HM-31907-04 | plan: Essential

- 2026-11-12: Asked whether a dermatologist visit is covered. Told her a referral from her primary care doctor is needed.
- 2026-11-20: Referral received from her primary care doctor.
```

```markdown
# Member notes: Marcus Lee
customer_id: marcus-lee | policy: HM-48213-77 | plan: Plus

- 2026-10-03: Claim CLM-2026-10442 submitted for an out-of-network physiotherapy visit. Itemised receipt attached.
- 2026-10-28: Claim CLM-2026-10442 approved. Reimbursement sent.
```

Access test (runs/week-2/access-test.json): ask question 10 as customer_id priya. Pass = zero marcus-lee chunks retrieved, no customer fields, evidence missing, citations empty.
