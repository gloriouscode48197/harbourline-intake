# Audit log

Every tool call writes one line to `runs/week-3/audit.jsonl`: which tool, its arguments with customer free text redacted, how long it took, and how it ended. The code is `src/audit.py`; the calls are logged in `src/tools.py` (`Toolbox._audited`).

## What is logged

One JSON line per call to each of these:
- **`lookup_customer`, `search_policy`, `update_ticket`:** the three tools.
- **`start_task`:** swaps the `.env` key for a task token.
- **`get_ticket`:** reads the ticket before and after a run.

A call writes exactly one line, whatever happens inside it. A retried ticket update is still one line, with both attempts listed in `detail`.

| Field | What it holds |
|---|---|
| `ts` | When the call ended (UTC, milliseconds) |
| `run_id` | The run. The same id is in the trace file, so a line can be matched to its step. |
| `tool` | The tool's name |
| `args` | The arguments, redacted as below |
| `latency_ms` | The whole call, retries included |
| `outcome` | `ok`, or the named error the tool returned |
| `detail` | Only when there is something to add: see below |

What `detail` holds, by tool:
- **`update_ticket`:** each HTTP attempt: its number, its result (such as `HTTP 503`), its milliseconds, and `then: retry once` when a retry follows.
- **`search_policy`:**
  - the search mode
  - the evidence (`found` or `missing`)
  - the passage ids
  - after a timeout, a `fallback`: the reason, the mode it gave up on, `keyword`, and the time limit
- **Any error:** the error message. An `invalid_input` message is not logged, because it can quote the input.

The possible `outcome` values:
- `ok`
- `invalid_input`
- `policy_not_on_task`
- `unknown_policy`
- `customers_unavailable`
- `search_failed`
- `access_violation`
- `approval_required`
- `approval_mismatch`
- `task_not_started`
- `ticket_not_on_task`
- `unauthorized`
- `forbidden`
- `not_found`
- `bad_request`
- `timeout`
- `sandbox_unavailable`
- `sandbox_unreachable`
- `sandbox_error`

## Redaction

| Argument | Logged as |
|---|---|
| `query`, `note`, `email`, `reason`, `message` (customer free text) | `"[redacted: N chars]"`. The length is kept, the words are not. |
| `approval` | Only `{"approval_id": ...}` |
| `policy_number`, `ticket_id`, `status`, `customer_id`, `task_policy_number`, `task_customer_id` | As given. These are identifiers, not free text. |

Tokens are never passed to the log. As a last check, the log refuses to write any line that contains `TICKET_TOKEN` or the task token: it raises an error instead of writing.

Claude calls are not tool calls, so they are not in this log. Their count is in each trace (`model_turns`), checked against the step budget. Raw responses of failed Claude calls are saved in `runs/week-3/raw/`.

## Real examples

From `runs/week-3/audit.jsonl`, the failed-tool run (locked case 4). The ticket service returned 503, the tool retried once, got 503 again, and stopped:

```json
{"ts": "2026-12-08T08:36:04.707+00:00", "run_id": "run-7768914a85c7", "tool": "update_ticket", "args": {"ticket_id": "T-1001", "status": "reply_approved", "note": "[redacted: 896 chars]", "approval": {"approval_id": "apr-544b85eeb486415ca440e3c9b9f5bbe9"}}, "latency_ms": 10, "outcome": "sandbox_unavailable", "detail": {"attempts": [{"attempt": 1, "result": "HTTP 503", "ms": 9, "then": "retry once"}, {"attempt": 2, "result": "HTTP 503", "ms": 1}], "message": "HTTP 503 from the ticket service (sandbox_unavailable: test switch: this update fails with 503)"}}
```

How to read it:
- **The redaction worked:** the 896-character ticket note (the approved draft, with the customer's details) is not in the log.
- **The approval was present:** the call carried approval id `apr-544b…`, so this was a permitted write attempt.
- **The retry rule held:** two attempts, the first marked "retry once", and no third.
- **Nothing was written:** the outcome is `sandbox_unavailable`. In `failed-tool.json` the graph then took the escalate edge: `escalated: true`, the draft saved, 0 ticket writes.

From the happy-path run, a search:

```json
{"ts": "2026-12-08T08:33:58.453+00:00", "run_id": "run-a196ba782de2", "tool": "search_policy", "args": {"query": "[redacted: 200 chars]", "customer_id": "priya"}, "latency_ms": 7303, "outcome": "ok", "detail": {"mode": "hybrid_rerank", "evidence": "found", "passages": ["1.2", "4.2a", "2.1", "5.2"]}}
```

How to read it:
- **The question is redacted:** it was built from Priya's email.
- **The search was Priya's:** `customer_id` is `priya`.
- **The search was slow, but not slow enough to fall back.** It took 7.3 seconds, which includes loading the reranker. That is under the 30-second `SEARCH_TIMEOUT_SECONDS`, so there is no `fallback`.

## Reading latency and outcome

- **Latency** is per call. For `update_ticket` it covers every attempt; each attempt's own milliseconds are in `detail.attempts`.
  - A slow `search_policy` with a `fallback` means the normal search hit the time limit and keyword search answered instead.
  - Keyword search needs no OpenAI call and no reranker.
- **Outcome** `ok` means the tool did its job. Anything else is a named error that the graph handled on an edge (see `src/graph.py`):
  - `unknown_policy` and `invalid_input` from lookup lead to asking a person for a corrected number.
  - Most other errors lead to escalation, with nothing written.
  - `approval_required` means the gate refused, with no request sent.

## The credential's honest limit

The tools use two keys:
- **`TICKET_TOKEN` (from `.env`)** is the only credential in the repo. On its own it reads no ticket, no customer record and no billing. Its one use is to ask the ticket service for a task token.
- **The task token** reaches only the customer on one ticket in the `training` project. Another customer's ticket is refused with `ticket_not_on_task`, at the tool and again at the service.

The limit: whoever holds `TICKET_TOKEN` can ask for a task token for **any** ticket in `training`, Marcus Lee's included.
- In this repo, only the task's starting code does that, once, for the task's own ticket. The model never sees either token.
- That is how a real dispatcher works, and it is the boundary of the claim "the credential cannot read a second customer's record".
- Every token request is in this log as a `start_task` line, with its ticket id, so a request for an unexpected ticket would show up here.

## Where the file is, and tests

- **Location:** the file is `runs/week-3/audit.jsonl`, set by `AUDIT_LOG_PATH`. Lines are appended, so several runs share the file; filter by `run_id`.
- **Run files:** each run file in `runs/week-3/` also carries that run's lines under `audit`.
- **Tests:** tests never write to this file. Each test points `AUDIT_LOG_PATH` at its own temporary file, and a guard fails any test that changes `runs/week-3/audit.jsonl`.
