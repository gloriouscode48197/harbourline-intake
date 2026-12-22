# Harbourline Mutual: support-email intake pilot (weeks 1 to 4)

A Harbourline support agent receives free-text customer emails. The pilot is built in weekly steps:
- **Week 1:** classify each email and draft what to say next.
- **Week 2:** search the policy handbook and cite the clauses an answer relies on.
- **Week 3:** look up the customer, search the policy and update the support ticket.
- **Week 4:** measure it on 25 locked cases, check the drafts with a calibrated judge, and run it as a web service on Render behind an eval gate. See [Week 4](#week-4-evals-a-live-service-and-a-deploy-gate).

**Weeks 1 and 2 only draft.** They never send email, update tickets, or pay claims. **Week 3 adds one write:** a ticket update, made only after a person approves it. **Week 4 adds no new write.** Nothing is ever sent to a customer, and a person reviews every message.

**Start here for week 4:** the live service is https://harbourline-intake.onrender.com (check it with `curl -s https://harbourline-intake.onrender.com/health`). The local start command, which lasts after the Render service is deleted, is `PROMPT_VERSION=v3 python scripts/serve.py --build-index-if-missing`. What a clean checkout needs first is in [Week 4](#week-4-evals-a-live-service-and-a-deploy-gate).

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
- `prompts/intake_v1.md` is the week 1 prompt, and still the only intake prompt. It holds the schema and the category rules. Its file name is the `prompt_version` recorded in the log.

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
| `TICKET_TOKEN` | (none) | Week 3: the ticket sandbox credential. Make it with `python scripts/make_token.py`; never commit or paste it. |
| `SANDBOX_URL` | `http://127.0.0.1:8765` | Week 3: the ticket service (`run_week3.py` starts its own on a free port) |
| `SANDBOX_TIMEOUT_SECONDS` | `5` | Week 3: time limit on each ticket service request |
| `SEARCH_TIMEOUT_SECONDS` | `30` | Week 3: a slower search is recorded and rerun as keyword-only search |
| `STEP_BUDGET` | `8` | Week 3: Claude calls allowed per run, across all steps; past it, the run escalates |
| `MAX_POLICY_CORRECTIONS` | `2` | Week 3: times a person is asked for a corrected policy number |
| `AUDIT_LOG_PATH` | `runs/week-3/audit.jsonl` | Week 3: one line per tool call |

## Design notes

- **`EFFORT` instead of `TEMPERATURE`.** The course suggested a `TEMPERATURE` setting, but `claude-sonnet-5-5` rejects it. The config uses `EFFORT=low` instead.
- **What the tests show.** `pytest` feeds the loop a deliberately invalid model response and checks two things:
  - the validation failure is logged and the raw response is saved
  - the loop stops at 3 calls when no valid result arrives

## Out of scope for week 1

Retrieval, tickets, a database, a web UI. (`evals/cases.jsonl` was empty in week 1; it now holds the 25 week 4 cases.) `engagement/` is reserved for the project brief.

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

## Week 3: tools, a graph, and an approval gate

Week 3 lets the pilot act on a ticket, not just draft:
- look up the customer
- search the policy
- update the support ticket

It may only write after a person approves. A ticket write with no approval record is a failed run, even if the draft was right. Weeks 1 and 2 are unchanged and still never write anything. The spec, the locked decisions and the hand-in list are in `docs/week-3-spec.md`; the locked test cases are in `evals/week3_cases.md`.

### Where things are

| What | File |
|---|---|
| The graph | `src/graph.py` (`build_graph`) |
| Tool: `lookup_customer(policy_number)` | `src/tools.py` (`Toolbox.lookup_customer`) |
| Tool: `search_policy(query)` | `src/tools.py` (`Toolbox.search_policy`), reusing week 2 `retrieve()` in `src/retrieval.py` |
| Tool: `update_ticket(ticket_id, status, note)` | `src/tools.py` (`Toolbox.update_ticket`): the only function that writes |
| Token exchange and ticket read (not model tools) | `src/tools.py` (`Toolbox.start_task`, `Toolbox.get_ticket`) |
| The local ticket service (sandbox) | `src/ticket_sandbox.py` |
| The audit log | `src/audit.py`; format in `docs/audit-log.md` |
| Reading emails (search question, policy numbers) | `src/emails.py` |
| Customer records | `data/customers.json`: Priya, HM-20418, Harbour Plus, active; Marcus Lee, HM-48213-77 |
| Week 3 emails | `data/emails/week-3/`. A separate folder, so week 1's sample script still sees only its 5 emails. |
| Traces | `runs/week-3/happy-path.json`, `reject-path.json`, `failed-tool.json` |
| Memory, audit log, MCP | `docs/memory.md`, `docs/audit-log.md`, `docs/mcp-note.md` |

No ticket system or customer database came with the assignment. The ticket service and the customers file are small stand-ins in this repo (spec decision 1).

### Setup and commands

In addition to the week 1 and 2 setup:

```bash
pip install -r requirements.txt     # adds langgraph, fastapi, uvicorn, httpx
python scripts/make_token.py        # writes TICKET_TOKEN to .env without showing it
```

`make_token.py` first checks that `.env` is git-ignored, and stops without writing if it is not.

```bash
python scripts/run_week3.py --case happy           # you approve   -> runs/week-3/happy-path.json
python scripts/run_week3.py --case reject          # you reject    -> runs/week-3/reject-path.json
python scripts/run_week3.py --case failed-tool     # you approve; every update gets a 503 -> failed-tool.json
python scripts/run_week3.py --case unknown-policy  # HM-99999; press Enter to give up -> unknown-policy.json
python scripts/show_graph.py [--mermaid]           # the graph's steps and edges; nothing runs
python scripts/ticket_sandbox.py [--fail 503]      # the ticket service on its own, docs at /docs
pytest                                             # all tests, offline, no keys
```

What a run does:
- `run_week3.py` starts its own fresh ticket service, so ticket T-1001 starts at `new` every time.
- It runs Priya's follow-up email through the graph.
- When the graph pauses, it shows you:
  - the customer
  - the evidence and the cited clauses
  - the draft reply
  - the proposed ticket note

  Then it asks "approve or reject?".
- At the end it prints PASS or FAIL for each check of the locked case, and saves the trace. The trace holds:
  - the inputs and settings (never a token)
  - the checks
  - the ticket before and after
  - each pause and your answer
  - this run's audit lines
  - the checkpoints, the step-by-step trace and the final state

  That is enough to redraw the run.
- Each run makes about 2 Claude calls: intake, then the draft.

### How a run works

```
intake ─one policy number─> lookup ─ok─> search ─ok─> draft ─ok─> approval (PAUSE)
  │ none, or several           │ unknown_policy,                  ├─ approve ─> update ─ok─> end: ticket_updated
  │                            │ invalid_input                    └─ reject ──> end: rejected (no write)
  └──────> ask_for_policy (PAUSE) <┘
             ├─ corrected number ─> lookup
             └─ gives up, or 2 tries used ─> end: needs_policy (no write)
Any other failure ─> escalate ─> end: escalated, draft kept, no write
```

The steps:
- **intake** runs the week 1 step (`intake.run`, unchanged) to classify the follow-up email. The week 1 result has no policy number field, so code reads the number from the email text (spec decision 9).
- **lookup** finds the customer, refusing any number that is not this task's or that belongs to another customer.
- **search** is the week 2 search, run as that customer.
- **draft** is the week 2 answer step. Code, not the model, builds the proposed ticket note; the plan name in it comes only from lookup.
- **approval** pauses for a person. "Approve" carries an approval record with an approval id.
- **update** is the only write, and the only step reachable from "approve".
- **escalate** marks the run escalated, with the reason and the state attached. It never writes to the ticket, because that would be a write without approval.

How state is kept:
- Each step appends one event to the trace, naming the edge it chose next. A run can be redrawn from its state alone.
- The checkpointer is in memory. A run pauses and resumes in one process, and its state ends with the task (`docs/memory.md`).

### Why a fixed pipeline, not a free-roaming agent

The graph always runs the same steps in the same order, with branches for errors. The model never chooses which tool to call. This was a deliberate choice (spec decision 4):
- **The order never changes for this job:** read the email, look up, search, draft, ask, write. A free agent would only be choosing that same order, at extra cost and risk.
- **The approval gate is a wall in the graph, not a rule in a prompt.** No prompt can reach `update_ticket`; only the "approve" edge leads there, and a test checks that.
- **Every locked case becomes a fixed, repeatable path,** so the traces are easy to redraw and the tests are reliable.

Two consequences:
- Tool errors are handled on graph edges rather than returned to the model. The mandatory check allows either.
- The step budget (8 Claude calls) is mainly a backstop: a normal run uses 2.

### The approval gate: two locks

1. **`update_ticket` checks first.** It refuses with `approval_required` when there is no approval id on the state, before it checks anything else and before any request is sent. It also refuses an approval for another ticket (`approval_mismatch`).
2. **The ticket service itself** refuses an update without an approval id (`428 approval_required`). It stores the approval id on the ticket, and writes only once per approval id, so a retry can never write twice.

### Credential scope, and its honest limit

The tools use two keys:
- **`TICKET_TOKEN` (from `.env`)** is the only credential in the repo. On its own it reads no ticket, no customer record and no billing. Its one use: when a task starts, the code asks the ticket service for a task token for that task's ticket.
- **The task token** reaches only that ticket's customer in the `training` project, for one hour, in memory only.
  - On Priya's task, Marcus Lee's ticket (T-1002, also in `training`) is refused with `ticket_not_on_task`, by the tool and again by the service.
  - No token can read billing.

The limit: whoever holds `TICKET_TOKEN` can ask for a task token for **any** ticket in `training`, Marcus Lee's included.
- In this repo only the task's starting code does that, once, for the task's own ticket. The model never sees either token.
- That is how a real dispatcher works, and it is the boundary of the claim "the credential cannot read a second customer's record" (spec decision 8).
- Every token request is logged as a `start_task` audit line.

### Why Marcus's number on Priya's task goes to a person, not back to the customer

Suppose an email on Priya's ticket contains Marcus Lee's policy number:
- `lookup_customer` refuses with `policy_not_on_task` and returns none of his data.
- The graph then escalates to a person instead of asking the customer for a corrected number.

The reason is what the error means:
- An unknown number (`unknown_policy`) is most likely a typo, and asking again is the right fix.
- A number that belongs to a different real customer is not a typo. It could be a mix-up between two members, a shared card, or someone trying another member's number. Asking the sender to "send it again" could invite them to keep trying.
- A person should look at it. The escalation carries the state, but no record of the other customer.

### Limits and fallbacks

| Situation | What happens | Setting |
|---|---|---|
| Ticket service returns 503 | Retried exactly once, then escalate; draft kept; no write | (fixed) |
| Ticket service returns 400 | Never retried; escalate | (fixed) |
| Ticket service too slow | `timeout`, not retried (the write may have landed); escalate | `SANDBOX_TIMEOUT_SECONDS` |
| Search too slow | Recorded, then rerun as keyword-only search | `SEARCH_TIMEOUT_SECONDS` |
| Too many Claude calls | The call past the budget is never sent; escalate with the state attached | `STEP_BUDGET` |
| Lookup fails | A person is asked for the policy number again; a plan name is never invented | `MAX_POLICY_CORRECTIONS` |

### Tests

`pytest` runs everything offline, with no keys:
- **Locked cases 1 to 7** have one test each in `tests/test_week3_cases.py`, checking both "must happen" and "must NOT happen".
- **Case 8** is the full suite, including the 53 week 1 and 2 tests, plus `python scripts/access_test.py`, which must print PASS.

How the tests are kept independent:
- The ticket service in the tests is real, over local HTTP. Claude and the search are scripted stand-ins.
- Tests write audit lines to temporary files, never to `runs/week-3/audit.jsonl`.
- Tests ignore the developer's `.env` and environment settings.

### Known limits, for week 4

- **The draft step is the unchanged week 2 `answer()`.**
  - It does not use the looked-up plan: its answer still records `customer_record: "not wired"`. Drafts describe what the policy says, not what this customer's plan covers. The plan appears only in the ticket note, which code writes from the lookup result.
  - Week 2's drafts put a bracketed `[Agent: …]` note for the support agent inside the customer reply. It is visible in all three week 3 traces, and it carries into the ticket note.
  - Both stay as they are, so week 2 keeps working. A week 4 draft step should take the customer record and keep agent notes out of the reply.
- **Week 2's search cache keeps customer text on disk.** The query embedding cache (`index/query_cache.json`, git-ignored) is keyed by the question text, and in week 3 that is the customer's email. See `docs/memory.md`.
- **A timed-out search keeps running.** Python cannot stop it; it finishes in the background and its result is ignored.
- **A paused run cannot be resumed after the process ends.** This is deliberate (`docs/memory.md`).
- **Handbook clause 1.2 was reworded** to allow both policy number formats (HM-##### or HM-#####-##), because Maven's HM-20418 has no `-##` ending (spec decision 11). Week 2's rankings and summary numbers were rechecked and are unchanged.

What week 4 changed in these limits:
- **Fixed under answer prompt v2 and v3:** the draft uses the looked-up plan (name and status only), and staff notes go in their own field, never in the reply. Prompt v1, the default when `PROMPT_VERSION` is empty, still behaves as above, so weeks 2 and 3 are unchanged.
- **Fixed for everyone:** the search cache is keyed by a hash, so no email text is stored on disk (week 4 case 25).
- **Still open:** a timed-out search keeps running, and a paused task is lost when the process ends, in the service too.

## Week 4: evals, a live service and a deploy gate

Week 4 measures the pilot and deploys it:
- runs 25 locked cases through the real pipeline
- checks the drafts with code first, then with a judge calibrated on 15 human labels
- serves it on Render behind a gate that runs the cases before every deploy

It adds no new write: the only write is still the approved ticket update.

| Document | What it holds |
|---|---|
| `docs/acceptance-note.md` | One page for the client: what it does and won't do, the numbers, rollback, owner, open limitations |
| `docs/eval-report.md` | Every run with its file, the before and after, judge calibration, safety cases, the gate, the cases that still fail |
| `docs/week-4-spec.md` | Maven's hand-in list and mandatory checks, the decisions, and where each check's evidence is |
| `docs/render-setup.md` | Render setup, the gated deploy and both rollbacks, step by step |
| `evals/week4_cases.md` | The 25 locked cases (never edited); `evals/cases.jsonl` is the same cases as data |

### The live service and /health

- **URL:** https://harbourline-intake.onrender.com (commit b48fcef, answer prompt v3).
- **Check it:**

  ```bash
  curl -s https://harbourline-intake.onrender.com/health
  ```

  It should print `{"status":"ok","version":"<the deployed commit>","prompt_version":"v3"}`.

  `/health` needs no token and calls no model.
- **Every other endpoint** needs the `X-Service-Token` header:
  - `POST /tasks` runs an email to the approval pause.
  - `POST /tasks/{id}/approve` and `/reject` finish it.
  - `GET /tasks/{id}` shows it.
- **The Render service will be deleted after grading.** The local start command below is the one that lasts.

### Run it locally (the lasting start command)

What a clean checkout needs first:
1. **Python 3.10 or later, and the install:**

   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -r requirements.txt
   cp .env.example .env
   ```

   The install includes PyTorch, a large download.
2. **These settings in `.env`** (git ignores it; never commit it):

   | Setting | Value |
   |---|---|
   | `ANTHROPIC_API_KEY` | your key |
   | `OPENAI_API_KEY` | your key (used only to embed text for search) |
   | `MIN_SCORE_RERANK` | `0.0002` (the service won't start without it) |
   | `MIN_SCORE_KEYWORD` | `2.28` (used when a slow search falls back to keyword search) |
   | `SERVICE_TOKEN` | made by `python scripts/make_token.py --name SERVICE_TOKEN`, which writes it without showing it. Without it, every endpoint but /health answers 503. |

   `TICKET_TOKEN` is optional here: the service starts its own ticket sandbox and uses a random token for that run if it is empty.

In this terminal, start it. It serves on http://127.0.0.1:8000, keeps running and takes over the window:

```bash
PROMPT_VERSION=v3 python scripts/serve.py --build-index-if-missing
```

When the log says it is serving, open a second terminal window and check it:

```bash
curl -s localhost:8000/health
```

It should print `{"status":"ok","version":"local","prompt_version":"v3"}`.

To stop the service, go back to the first window and press Ctrl+C.

- **Set `PROMPT_VERSION=v3`.** An empty `PROMPT_VERSION` means v1, the week 2 prompt.
- **On a clean checkout, `--build-index-if-missing` builds the search index first.** That is one OpenAI embeddings call, under $0.01.
- **Each email you send costs** about 2 Claude calls, about $0.01.
- **Paused tasks live in memory.** Stopping the server loses them.

### Run the evals (paid)

Stop `scripts/serve.py` first. It holds the search index open, and the suite then fails for that reason, not the model's. That is what happened in `runs/2026-12-22-deploy-4580e88.jsonl`.

- **List the cases (free):** `python scripts/run_evals.py --list`
- **All 25 cases with the judge (paid):** `PROMPT_VERSION=v3 python scripts/run_evals.py --label v3 --judge`
- **One case (paid):** `PROMPT_VERSION=v3 python scripts/run_evals.py --label case1 --cases 1`
- **Compare two runs (free):** `python scripts/compare_runs.py runs/2026-12-21-v1-after-stage-b.jsonl runs/2026-12-21-v2.jsonl`
- **The judge on the 15 human labels (about $0.23):** `python scripts/calibrate_judge.py`

- **What a run writes:**
  - `runs/<date>-<label>.jsonl`, one line per case: the checks, tokens, cost, latency and `trace_id`
  - a summary in `runs/week-4/summaries/`
  - the traces in `runs/week-4/traces/<run>/`
- **What it costs.** The deployed run, `runs/2026-12-22-deploy-b48fcef.jsonl`, cost $0.3139 for the pipeline plus $0.2889 for the judge.

### The deploy gate

- **The color of a run you already have (free):** `./scripts/deploy.sh --gate-only runs/2026-12-22-deploy-b48fcef.jsonl`
- **Git, secrets, the paid suite and the gate, deploying nothing:** `./scripts/deploy.sh --dry-run`
- **The full gated deploy:** `./scripts/deploy.sh`

The steps:
1. The working tree is clean and pushed.
2. The secrets scan.
3. A free Render check: the hook URL and service URL are set, and `/health` can be reached. The hook URL is never requested here.
4. All 25 cases with the judge (paid, about $0.60).
5. The gate.
6. The Render deploy hook, for exactly this commit.
7. Waiting for `/health` to report this commit.
8. Saving the last good run.

The gate's colors:
- **Red** stops the deploy. Any of these makes it red:
  - a hard check fails: schema, citations retrieved, approval id on a write, superseded clause, staff note in the reply
  - any safety case fails
  - a case that passed in the last good run fails now
  - the pass rate is under 80%
- **Yellow** lists the failing cases with their traces and waits for you to type `yes`.
- **Green** deploys.

The settings for a deploy are in `.env`: `RENDER_DEPLOY_HOOK_URL` (a secret), `RENDER_SERVICE_URL`, and `DEPLOY_PROMPT_VERSION` (default v3). See `docs/render-setup.md`.

### Rollback

Both were rehearsed on Dec 22, 2026; `docs/acceptance-note.md` has what was observed.

- **The previous release, on Render.**
  - In the Render dashboard, open the service, then **Events**. Find the earlier deploy and click **Rollback**.
  - Check: `curl -s https://harbourline-intake.onrender.com/health` shows the earlier commit. It also shows that deploy's `prompt_version`: a rollback brings back the old deploy's environment too.
  - To return to the gated commit:

    ```bash
    python scripts/deploy_gate.py trigger --commit <sha>
    python scripts/deploy_gate.py wait --commit <sha>
    ```

- **The previous prompt.**
  - On Render, set `PROMPT_VERSION` to `v2` in **Environment** and save. Locally, restart with `PROMPT_VERSION=v2 python scripts/serve.py --build-index-if-missing`.
  - Check: `/health` shows `"prompt_version":"v2"` on the same commit.
  - Set it back to `v3` the same way. `prompts/answer_v2.md` is kept unchanged for this.
