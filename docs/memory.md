# Memory: what the week 3 agent keeps, and for how long

Short version: the agent keeps one ticket's state while that ticket is being worked on, and nothing after. There is no persistent memory yet, on purpose. One week 2 search cache does persist customer text by accident; it is listed below as a known limit.

## Session state: this ticket, for as long as the task runs

The session state is the graph state in `src/graph.py` (`TaskState`):
- **The task:** run id, email file and text, ticket id, task scope.
- **What each step added:**
  - the intake result and the policy number (and whether it came from the email or a correction)
  - the customer record from lookup
  - the passages and the search result
  - the draft and the proposed ticket note
  - the approval record or rejection
  - the ticket after the write
  - escalated and the escalation
  - model turns used
  - the trace

Where it lives and when it ends:
- It is held by LangGraph's in-memory checkpointer, under the run id. That is what lets a run pause at the approval step (or at "ask for policy number") and resume with the person's answer.
- When the process ends, the state is gone. A paused run cannot be resumed tomorrow; it is started again. That is deliberate: session state dies with the task.

What gets written to disk is a **record for people, not memory for the agent**:
- **`runs/week-3/*.json`:** one trace per run, written by `scripts/run_week3.py` so a reviewer can redraw the run.
- **`runs/week-3/audit.jsonl`:** one line per tool call (see `docs/audit-log.md`).

No step ever reads these files back. A new run starts from the email and the ticket, never from an earlier run.

## Persistent memory: nothing yet, and why

A fact earns persistent memory if you would look it up again next month and there is a reason to keep a copy. Nothing in week 3 passes that test:

- **Customer plan and status.** They already have a system of record: the customers file, read through `lookup_customer`. A remembered copy goes stale the day a plan changes, and the spec says never invent a plan name. So every task looks it up again.
- **Policy rules.** These live in the handbook and its search index, which week 2 already keeps current (clause 4.2 was superseded by 4.2a). Remembering an old answer would bring the old rule back.
- **Approvals.** The approval id is stored on the ticket itself by the ticket service, which is the system of record for "who approved what". The agent does not keep its own copy.
- **How to answer.** The answer rules and the citation format are a procedure, not a fact. They are already a reusable "skill": `prompts/answer_v1.md`, used unchanged by the graph's draft step.

The first candidate for real persistent memory would be something no system of record holds and a person would want next month: for example, "this customer prefers replies in Spanish". Even that needs a reason, an owner, and a way to correct it. It is not built.

## What we refused to remember

| Not remembered | Why |
|---|---|
| The email text | Customer free text. It is needed only while this ticket is open. The audit log records its length, not its words. |
| Drafts and replies | A draft is a proposal for one ticket. An approved reply lives on the ticket, where the ticket service keeps it. |
| The customer's plan or status between tasks | It changes; looked up fresh each time from the system of record. |
| Policy numbers between tasks | Each task's number comes from that task's email or from a person's correction. A remembered number could be applied to the wrong customer. |
| Any other customer's record | The credential is scoped to one customer per task (spec decision 8). Marcus Lee's record and ticket are refused on Priya's task, so they never enter state. |
| Tokens | `TICKET_TOKEN` stays in `.env`. The task token lives only in memory for one hour and is never written to a file, a trace or the audit log. |
| Earlier runs' results | Each run starts clean, so one ticket's outcome cannot leak into another's. |

## Known limit: one week 2 cache does persist customer text

Week 2's search caches each question's embedding in `index/query_cache.json`, so asking the same question twice makes no OpenAI call.
- The cache key is the question text itself. In week 3 the question is the customer's email (subject and body), so that text stays on disk after the run.
- The file is git-ignored, so it is never committed. But it is persistent storage of customer free text, which the rest of this design avoids.
- Fix for week 4: key the cache by a hash of the text, or don't cache searches built from customer emails.

## Is a subagent justified? No

A subagent is worth it only when one branch would otherwise paste the whole history into the parent. Here no branch does that:
- Each step reads only the parts of state it needs: intake reads the email; search reads the email and the customer id; draft reads the search result.
- The only model calls are two short, separate ones (intake and the draft). Neither needs the other's conversation.
- A subagent would add a second model loop, a second step budget to account for, and a second place for errors to hide, with nothing gained.

A subagent would make sense if a branch had to read a lot and report back little. For example, a claims-research step that reads a long claim history and returns a summary, so the long history never enters the main state.
