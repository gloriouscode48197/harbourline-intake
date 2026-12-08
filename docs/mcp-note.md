# MCP note: what a server could expose later, and what stays private

Not built in week 3. This note records the boundary for when it is.

An MCP server would let other model clients (another agent, a desktop assistant) call Harbourline tools. Whatever it exposes, any connected model can call whenever it decides to. So the test for each tool is: is it safe for a model to call this on its own judgment?

## Could be exposed (read-only, scoped)

| Tool | Why it is safe | Conditions |
|---|---|---|
| `search_policy(query)` | Reads the shared handbook. The customer filter runs before scoring, so another customer's notes are never returned. | The server sets the customer from the session, never from a tool argument. |
| `lookup_customer(policy_number)` | Returns one record, refusing numbers that are not on the task or belong to another customer. | Same: the task's policy number and customer come from the session. |
| `get_ticket(ticket_id)` | A read-only view of the task's own ticket. | Only through a task token for that ticket's customer. |

## Stays a private API

| What | Why |
|---|---|
| `update_ticket` (the write) | It is the only write, and it must stay behind a person's approval. If an MCP tool could write, any connected model could write. At most, MCP could offer "propose an update": it creates a pending approval and writes nothing. |
| Approving (minting an approval id) | An approval is a person's act. It happens in the approval step of the graph (today, the terminal in `scripts/run_week3.py`), never in a tool a model can call. |
| `start_task` and both tokens | The token exchange is the dispatcher's job. Tokens stay on the server side and are never sent to a model or an MCP client. See the honest limit in `docs/audit-log.md`. |
| Billing | No token in this repo can read it, and nothing about a coverage question needs it. |
| The sandbox's test switch (`Faults`) | A testing control, set in code or on the command line, never over HTTP. |
| The customers file and the search index | Reached only through the scoped tools, never as raw files or resources. |

Every exposed tool would keep its week 3 behaviour: typed inputs, named errors returned as values, and one audit line per call.
