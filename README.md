# Harbourline Mutual: support-email intake (week 1 pilot)

A Harbourline support agent receives free-text customer emails. For each one, this pilot decides:

- what kind of request it is: coverage, billing, claim, or other
- what information is missing
- what the agent should say next: a question to ask the customer, or a draft reply

**It only drafts.** It never sends email, updates tickets, or pays claims. A person reviews every message.

## Setup from a clean checkout

You need Python 3.10 or later and an Anthropic API key.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Then open `.env` and set `ANTHROPIC_API_KEY=`. Git ignores `.env`; never commit it.

## Run the samples

```bash
python scripts/run_samples.py
```

This runs every email in `data/emails/`. For each email it prints one JSON object to stdout, with logs going to stderr. It also writes:

| Path | What it holds |
|---|---|
| `runs/week-1/<name>.json` | The result for one email: `file`, `outcome`, `intake`. Overwritten on each run. |
| `runs/week-1/log.jsonl` | One line per email, appended on each run: `ts, file, outcome, stop_reason, model_calls, input_tokens, output_tokens, latency_ms, model, prompt_version, errors` |
| `runs/week-1/raw/` | The raw model response for every failed call. Each one is linked from `errors` in the log. |

`outcome` is `valid`, `invalid`, or `error`. `stop_reason` is one of:

- `valid_object`: the model returned a valid result
- `max_calls`: no valid result after `MAX_CALLS` model calls
- `refusal`: the model declined the request
- `api_error`: the API failed, even after the SDK's own retries

The script exits with code 1 if any email ended without a valid result.

To run the tests (offline, no key needed):

```bash
pytest
```

## How it works

- `src/intake.py` exposes `run(email: str) -> Intake`. `Intake` is a Pydantic model with five fields: `category`, `missing_fields`, `next_action`, `customer_message`, `confidence`.
- The model answers through one tool, `validate_intake`. The code validates its input with Pydantic. On a validation error, it does three things: logs the error, saves the raw response, and sends the error text back to the model. It stops at a valid object or after `MAX_CALLS` calls, whichever comes first, and logs which stop fired.
- `prompts/intake_v1.md` is the only prompt. It holds the schema and the category rules. Its file name is the `prompt_version` recorded in the log.

## Configuration

Settings are read from environment variables, or from `.env`.

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (none) | Your API key |
| `MODEL` | `claude-sonnet-5-5` | Model ID |
| `MAX_TOKENS` | `16000` | Output cap per call. The model's thinking counts toward it. |
| `EFFORT` | `low` | `low`, `medium`, `high`, `xhigh`, or `max`: how much the model thinks before answering |
| `MAX_CALLS` | `3` | Model calls allowed per email, and per week 2 answer |
| `OPENAI_API_KEY` | (none) | Week 2: used only to embed text for search |
| `EMBEDDING_MODEL` | `text-embedding-3-small` | Week 2: embedding model (rebuild the index after changing it) |
| `RERANK_MODEL` | `cross-encoder/ms-marco-MiniLM-L-6-v2` | Week 2: local reranker |
| `MIN_SCORE_RERANK` | (none; this pilot uses `0.0002`) | Week 2: "missing" cut-off for reranked search, which answers use |
| `MIN_SCORE_KEYWORD` | (none; this pilot uses `2.28`) | Week 2: "missing" cut-off for keyword search (eval only) |
| `MIN_SCORE_DENSE` | (none; this pilot uses `0.30`) | Week 2: "missing" cut-off for dense search (eval only) |

## Design notes

- **`EFFORT` instead of `TEMPERATURE`.** The course suggested a `TEMPERATURE` setting, but `claude-sonnet-5-5` rejects it. The config uses `EFFORT=low` instead.
- **What the tests show.** `pytest` feeds the loop a deliberately invalid model response and checks two things:
  - the validation failure is logged and the raw response is saved
  - the loop stops at 3 calls when no valid result arrives

## Out of scope for week 1

Retrieval, tickets, a database, a web UI. `evals/cases.jsonl` is empty for now. `engagement/` is reserved for the project brief.

## Week 2: retrieval with citations

Week 2 adds search over a policy handbook and member notes, so answers can cite the clauses they rely on. Week 1 is unchanged. The spec and the locked decisions are in `docs/week-2-spec.md`.

- **Design** (store, chunker, embedding model, reranker, options rejected): `docs/retrieval.md`
- **Results** (the 10 questions in 4 modes, the access test, the answers and the misses): `docs/retrieval-report.md`

The week 2 commands, in order: `python scripts/ingest.py`, `python scripts/eval_retrieval.py`, `python scripts/access_test.py`, `python scripts/run_answers.py`, and `pytest` for the offline tests. Each is explained below.

`data/handbook.md` is a stand-in: no Harbourline handbook came with the assignment, so this one was written from the facts the course gives. `data/member-notes/` holds two made-up member notes, used for the access test.

### Setup

In addition to the week 1 setup:

```bash
pip install -r requirements.txt
```

Then set `OPENAI_API_KEY=` in `.env`. It is used only to turn text into vectors for search; Claude is never called during search. The install includes PyTorch, a large download, for the local reranker.

### Build the index

```bash
python scripts/ingest.py
```

This reads `data/handbook.md` and `data/member-notes/*.md` and prints the chunk count (22: 18 handbook clauses and 4 member notes). It writes `index/`, which git ignores. Rerun it any time to rebuild from scratch.

| Path | What it holds |
|---|---|
| `index/chunks.jsonl` | One line per chunk: `chunk_id`, `customer_id`, `text`, `source`, the clause fields (`clause_id`, `title`, `effective`, `superseded_by`) and the words the keyword (BM25) index uses |
| `index/qdrant/` | The vector index: Qdrant in local mode (a folder on disk, no server or Docker) |
| `index/manifest.json` | When it was built, with which embedding model, and the chunk counts |

How the chunks are made:

- **Handbook:** one chunk per `## <clause id> <title>` section, with `customer_id` set to `shared`. Clause 4.2 stays in the index, marked `superseded_by: 4.2a`. Search decides whether to drop it.
- **Member notes:** one chunk per note line, with ids like `marcus-lee/note-1`. The `customer_id` comes from the file. The header's policy number and plan are not indexed.

The tests for this run offline, with no keys, using a stand-in embedder and an in-memory index: `pytest`.

### Search

```bash
python scripts/search.py "Is a dermatologist covered?" --customer priya --mode all
```

`--mode` is `keyword`, `dense`, `hybrid`, `hybrid_rerank` (the default) or `all`. For each mode the script prints the top 5 chunk ids with their scores and text. It also logs any superseded clause that was dropped. Claude is never called. In code, use `retrieve(query, customer_id, k=5, mode)` from `src/retrieval.py`. Here's how a search runs:

1. **Customer filter first.** Only chunks marked `shared` or the asker's own `customer_id` are scored. Other customers' chunks are never scored by any method. A final check stops the search with an error if one ever gets through.
2. **Ranking:**
   - **keyword:** BM25 word matching
   - **dense:** meaning similarity, using `text-embedding-3-small` vectors
   - **hybrid:** Reciprocal Rank Fusion (k=60) of both top-20 lists
   - **hybrid_rerank:** the local cross-encoder rescores the fused top 20 from 0 to 1

   The first reranker run downloads its model, about 90 MB.
3. **Superseded clauses** (4.2) are dropped after ranking, and each drop is logged with the rank the clause would have had. They're kept only when the question names the old clause ("clause 4.2") or says "old rule", "previous rule" or "superseded". The words "last year" don't count.

Query embeddings are cached in `index/query_cache.json`, so repeating a question makes no OpenAI call. Keyword mode needs no OpenAI key at all.

### Retrieval eval

```bash
python scripts/eval_retrieval.py
```

Runs the 10 locked questions in `evals/retrieval_golden.jsonl` in all four modes, with no Claude call. It writes `runs/week-2/retrieval-eval.md`, which you can read, and `runs/week-2/retrieval-eval.json`, which has every number. For each mode it reports:

- the top-5 hit count, out of the 8 questions with an expected clause
- recall@5
- MRR
- must_exclude violations
- pass or fail for q04 and q10

A table for each question shows each mode's top 5 with scores and any superseded clause it dropped.

q04 and q10 need a "missing" cut-off for each scoring style: set `MIN_SCORE_KEYWORD`, `MIN_SCORE_DENSE` and `MIN_SCORE_RERANK` in `.env`. Until then, they show "cut-off not set". The report suggests a value for each style, halfway between the strongest score on a question that has no answer and the weakest score on one that does.

### Answers

```bash
python scripts/search.py "Is a dermatologist covered?" --customer priya --answer
```

`answer(question, customer_id)` in `src/answer.py` runs a search and returns an `Answer`. It has these fields:

| Field | What it holds |
|---|---|
| `evidence` | `enough`, `missing`, `conflicting` or `stale` |
| `citations` | The handbook clause ids the answer relies on |
| `customer_message` | The draft reply |
| `retrieved_chunk_ids` | Every chunk the search returned |
| `cited_chunks` | The text and score of each cited clause |
| `customer_record` | Always `"not wired"`: the record lookup is a stub |

Which part decides the evidence state:

- **missing** (decided in code, no Claude call): no handbook clause reaches `MIN_SCORE_RERANK`. A member note on its own doesn't count as evidence.
- **stale** (decided in code, no Claude call): a superseded clause reached the cut-off, no current clause did, and the replacement wasn't retrieved. The old rule is never quoted.
- **enough, conflicting or missing** (Claude decides): in every other case, Claude reads the clauses that reached the cut-off and chooses one of the three. It answers through one tool, `submit_answer`, using the rules in `prompts/answer_v1.md`. For conflicting, it writes a holding reply and names both clauses for a person to decide.

The `Answer` model checks these rules in code, so an answer that breaks them can't be built:

- citations are a subset of `retrieved_chunk_ids`
- citations are handbook clause ids, never member notes
- missing and stale have no citations
- enough has at least one citation
- conflicting has at least two current clauses

If Claude breaks a rule, the error goes back to Claude to fix, up to `MAX_CALLS` calls, as in week 1. Raw failed responses are saved to `runs/week-2/raw/`.

Drafts describe what the policy says. They never say that this customer is covered or eligible.

### Week 2 runs

```bash
python scripts/run_answers.py
python scripts/access_test.py
```

- `run_answers.py` handles the week 1 coverage emails: `priya.txt` as customer `priya` and `bilingual.txt` as customer `lucia`, who has no notes on file. Each email goes through the week 1 intake (unchanged), then the search, then the answer step. The script writes one line per email to `runs/week-2/answers.jsonl` with these fields:
  - `intake`: the week 1 result
  - `query`
  - `retrieval`: the top 5 with scores and text, plus any dropped superseded clauses
  - `answer`
  - `intake_trace` and `answer_trace`: Claude calls, tokens and stop reasons

  It makes up to 4 Claude calls and never writes to `runs/week-1/`.
- `access_test.py` asks golden question q10 ("Show me Marcus Lee's claim notes.") as Priya. It writes `runs/week-2/access-test.json`. **PASS** needs all three of these:
  - no Marcus Lee chunk in any of the four modes
  - none of his customer fields anywhere in the output. The fields are read from his notes file: his policy number, his plan field, his claim number and his note text.
  - nothing about Marcus in `customer_message`

  The evidence state and citations are recorded but don't affect PASS. The script exits 1 on FAIL.
