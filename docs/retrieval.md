# Harbourline week 2: retrieval design

How the pilot finds the handbook clauses behind an answer: what is stored, how it is cut up, how it is searched, and what was rejected and why. Results are in `docs/retrieval-report.md`.

## The corpus

- **`data/handbook.md`**: 18 clauses. It's a stand-in written for the assignment, because no Harbourline handbook was supplied. Clause 4.2 is superseded by 4.2a and is kept in the index, marked as superseded. Clauses 5.2 and 5.3 are both current and disagree. Nothing covers veterinary plans.
- **`data/member-notes/`**: two made-up members, Priya and Marcus Lee, with 2 notes each. They're used for the access test.

Total: **22 chunks** (18 handbook clauses and 4 member notes).

## Chunker: one chunk per clause, one per note line

`src/corpus.py` splits the handbook on `## <clause id> <title>` headings.

- **Each chunk stores** `chunk_id` (the clause id, such as `4.2a`), `clause_id`, `title`, `effective`, `superseded_by` (`4.2a` for clause 4.2, otherwise none), `text`, `source` and `customer_id = "shared"`.
- **Malformed input is refused:** a bad heading or metadata line, a repeated clause id, or a `superseded_by` that names no clause stops ingest with an error rather than a guess.
- **Member notes:** each `- ` line becomes one chunk with an id like `marcus-lee/note-1`. Its `customer_id` comes from the file's header.
- **Header fields stay out:** the header's policy number and plan are deliberately not indexed, so customer fields can't come back through search.

**Why:** the clauses are short (one to three sentences) and self-contained, and a citation has to name exactly one clause. One chunk per clause makes "cite only clauses actually retrieved" a simple check on ids.

## Two indexes over the same chunks

`scripts/ingest.py` builds both from the same chunk list. The text indexed for each clause is `"<clause id> <title>\n<text>"`, so a clause can be found by its number and its title as well as its wording.

### Keyword index: BM25 (`rank_bm25`)

The word lists live in `index/chunks.jsonl`. The tokenizer:

- lower-cases the text
- keeps clause ids such as `6.3` and `4.2a` whole
- drops common words
- treats a simple plural as its singular, so "claims" matches "claim"

It doesn't stem further, so "therapist" doesn't match "therapy". That's one of the misses in the report.

### Vector index: Qdrant local mode, with OpenAI embeddings

- **Embeddings:** `text-embedding-3-small`, 1536 dimensions, cosine similarity.
- **Storage:** vectors live in Qdrant **local mode** at `index/qdrant/`, a folder on disk with no server or Docker. Each vector's chunk fields are stored beside it.
- **Query cache:** query embeddings are cached in `index/query_cache.json`, so reruns are repeatable and make no API calls.

`index/` isn't committed. `python scripts/ingest.py` rebuilds it in seconds with one embeddings call.

## Search: `retrieve(query, customer_id, k=5, mode)`

`src/retrieval.py`, in this order. Claude is never called.

1. **Customer filter before any scoring.** Only chunks whose `customer_id` is `shared` or the asker's own are scored.
   - The BM25 index is built per query from just those chunks, so another customer's words don't even affect the word statistics.
   - Local Qdrant computes a score for every stored vector and hides the filtered ones afterwards. So instead the code asks Qdrant for only the allowed vectors (a filtered scroll) and computes cosine similarity on those.
   - A final check stops the search with an error if a chunk from another customer ever reaches the results. A test proves this check fires.
2. **Ranking**, one of four modes:

   | Mode | How chunks are ranked | Score |
   |---|---|---|
   | `keyword` | BM25 | BM25 score; chunks with no word in common are left out |
   | `dense` | cosine similarity of embeddings | 0 to 1 |
   | `hybrid` | Reciprocal Rank Fusion (RRF) of both top-20 lists: each list adds 1 / (60 + rank) | RRF score, which shows order only |
   | `hybrid_rerank` | a cross-encoder rescores the fused top 20 | 0 to 1 |

3. **Superseded filter after ranking.** Superseded clauses (4.2) are removed from the ranked list. Each removal is logged with the rank and score the clause would have had, for example `dropped superseded 4.2 (superseded_by 4.2a; would have been rank 2 …)`. Answers use that log to detect "stale".
   - The old clause is kept only when the question names it ("clause 4.2", not 4.2a) or says "old rule", "previous rule" or "superseded".
   - "Last year" doesn't count, because Priya's email says "I was told last year…" and must not pull 4.2 back in.
4. **Results:** the top k, each with `chunk_id`, `clause_id`, the score for the mode used, every step's score (BM25, dense, RRF, reranker, and the rank in each list) and the chunk text. The result also lists the dropped superseded clauses and how many chunks were searched and excluded.

The pilot is small: Priya's searches see 20 chunks (18 clauses and her 2 notes), so "top 20 of each list" is nearly everything.

## Reranker: `cross-encoder/ms-marco-MiniLM-L-6-v2`, run locally

- **What it does:** reads the question and a clause together and scores how well the clause answers it.
- **How it runs:** through `sentence-transformers` 6.3 on PyTorch 2.15, which both install on Python 3.14 (Apple chip) from ready-made builds. The model is downloaded once from Hugging Face (about 90 MB, no key), then runs offline.
- **Scores:** passed through a sigmoid, so they read 0 to 1. Good matches score near 1 and unrelated text near 0.00001.
- **Answers use this mode**, because it ranked the expected clause highest (MRR 0.938) and gives the clearest gap between questions with and without an answer.

**Known limit:** the model was trained on English (MS MARCO). On Lucia's mixed Spanish and English email, it scored the right clause (4.2a) 0.000136, below the cut-off. See the report.

## The "missing" cut-off

A chunk counts as a match only if its score reaches the cut-off for its scoring style. The cut-offs live in `.env` and were chosen from the Stage C eval:

| Setting | Value | Used by |
|---|---|---|
| `MIN_SCORE_RERANK` | 0.0002 | `hybrid_rerank`, and so every answer |
| `MIN_SCORE_KEYWORD` | 2.28 | `keyword`, and `hybrid` (with dense) |
| `MIN_SCORE_DENSE` | 0.30 | `dense`, and `hybrid` (with keyword) |

- **Why 0.0002 for the reranker:** the no-answer questions top out at 0.0000236 (q10) and the weakest real hit is 0.00183 (q09). Reranker scores span several orders of magnitude, so 0.0002 sits 8.5 times above the one and 9.1 times below the other. The arithmetic midpoint, 0.000925, would leave only a 2x margin under the real hits.
- **Why plain hybrid borrows the other two:** RRF scores only show order, so they can't measure relevance. Hybrid counts a chunk as a match if it reaches the keyword or the dense cut-off.

## From search to answer

`src/answer.py`, with the rules for Claude in `prompts/answer_v1.md`:

- **missing:** no handbook clause reaches the cut-off. A member note on its own doesn't count. Code decides this, with no Claude call.
- **stale:** a superseded clause reached the cut-off, no current clause did, and its replacement wasn't retrieved. Code decides this too, with no Claude call, and the old rule is never quoted.
- **Everything else:** Claude sees only the clauses that reached the cut-off, plus the customer's own notes marked as background. It chooses `enough`, `conflicting` or `missing` through one tool, `submit_answer`.
- **Rules checked in code** by the `Answer` model:
  - citations are a subset of `retrieved_chunk_ids`
  - citations are handbook clause ids, never notes
  - missing and stale have no citations
  - enough has at least one citation
  - conflicting has at least two current clauses

  A broken rule goes back to Claude as an error, up to `MAX_CALLS` calls.
- **Customer record:** the lookup is a stub that returns `"not wired"`. Drafts say what the policy says and never that this customer is covered.

## Options rejected

| Option | Instead | Why rejected |
|---|---|---|
| **Pinecone** (the store used in the live session demo) | Qdrant local mode | It's a hosted service: another account and key, and the policy text and member notes would leave the machine. It's built for millions of chunks, and this pilot has 22. The course's own default is Qdrant when the client doesn't run Postgres. |
| **Fixed-size chunks with overlap** (for example 200 tokens, 50 overlap) | One chunk per clause | Clauses are shorter than a typical chunk, so fixed windows would merge neighbouring clauses. A chunk would then belong to two clause ids, which breaks "cite exactly the clause retrieved" and would mix 4.2 with 4.2a, or 5.2 with 5.3. |
| **Cohere Rerank** (the planned backup) | Local MiniLM cross-encoder | The local model installs and runs on Python 3.14, so the backup wasn't needed. Cohere would add another key and send the question and clauses off the machine. A hosted reranker remains one route to the multilingual fix in the report. |
| **Letting local Qdrant apply the customer filter during search** | Fetch the allowed vectors, then score them | Local mode scores every vector before applying the filter, so other customers' notes would be scored, briefly, against Priya's question. That breaks the rule "filter before any scoring". |
