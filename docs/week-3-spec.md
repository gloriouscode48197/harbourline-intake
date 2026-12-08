# Harbourline week 3: spec and locked decisions

Source: the Maven week 3 pages ("the draft is not the update"), checked Dec 8, 2026 against the TAI Labs website (Meridian Clinic teaching demo) and the course Notion page "Week 3 Live: Agents, Integrations and Memory". Maven is the graded spec. The website allows extending the Harbourline week 2 repo with the same gate rules.

## Goal
Weeks 1 and 2 classify and cite. Week 3 adds tools: look up the customer, search the policy, update the ticket. The agent refuses to write until a person approves.

The week 3 rule: a ticket write with no approval record is a failed run, even if the draft was right.

## Three tools (typed inputs, named errors)
- lookup_customer(policy_number). Honest error: unknown_policy. Never return a different customer who is "close". Refuses a policy number that is not the one on this task.
- search_policy(query). Reuses the week 2 retriever and answer rules. Result: passages, or evidence missing.
- update_ticket(ticket_id, status, note). Honest error: approval_required if no approval id is on the state. This is the only function allowed to write.

Validate arguments before the side effect. Return the error string to the model. Never let an exception end the run silently.

## Graph (LangGraph)
State is the ticket in progress: email, policy_number, customer, passages, draft, approval_id, ticket_id, escalated, trace.
Nodes are steps; edges are decisions, including the edge that waits. The graph interrupts before update_ticket. A person sees the draft, the citations and the proposed ticket note, and approves or rejects. The resume carries an approval id. update_ticket checks it, then writes. The draft sitting in state is not a write. You can redraw the run from state alone.

## Credential and logging
- The ticket token is scoped to the sandbox training project: it can update tickets and cannot read billing. Not a personal admin key. From .env, never committed.
- Every tool call logs: tool name, args with customer free text redacted, latency, outcome.
- lookup_customer refuses a policy number that is not the one on this task.

## Limits
- Timeout on a tool: record it and take the fallback. Search falls back to keyword only.
- Retry: retry a 503 from the sandbox once. Never retry a 400.
- Step budget: stop at 8 model turns and escalate, with the state attached. Value in config.
- Fallback: if lookup_customer fails, ask for the policy number again. Never invent a plan name.

## Memory
Session state is this ticket; it dies with the task. Persistent memory is a fact you'd look up next month and needs a reason. A skill is a reusable procedure (e.g. the citation format). A subagent is worth it only when one branch would otherwise paste the whole history into the parent.

## Paths to replay
- Happy path: lookup, search, draft, approve, ticket updated, approval id stored.
- Reject path: the person rejects, ticket status stays new, trace says rejected.
- Unknown policy: lookup returns unknown_policy, the graph asks for a correction, no ticket write.
- Sandbox 503: one retry, then escalate with the draft saved and escalated true.

## Hand in (Maven)
1. The graph, the three tools, and a trace of the happy path for policy HM-20418.
2. A trace of the reject path showing the ticket was not updated.
3. A trace of one failed tool call (sandbox 503) that retries once, escalates and does not write.
4. docs/memory.md: session state, persistent memory, whether a subagent is justified, and what was refused.
5. docs/audit-log.md: the audit log format (tool name, redacted args, outcome).
Files: README naming the file for the graph and each tool; runs/week-3/happy-path.json; runs/week-3/reject-path.json; runs/week-3/failed-tool.json; docs/memory.md; docs/audit-log.md. Tag week-3, push the tag, submit repo link and tag in Maven. Resubmit as week-3-v2.

## Mandatory checks (done or not done)
- update_ticket returns approval_required when approval_id is missing.
- The credential used in the repo cannot read a second customer's record. The week 2 access test still passes.
- A tool error is returned to the model or handled on an edge. It is not swallowed.
- The step budget is visible in config and fires an escalation in a test.
- docs/memory.md names what you refused to remember.

Recommended (not checked): a short note on what an MCP server would expose later and what stays a private API; timeouts on the sandbox client with the value in config.

## Decisions locked Dec 8, 2026 (Gloria agreed to all recommendations)
1. Sandboxes: no ticket sandbox, customer records or week 3 starter was supplied (checked Maven and the course Notion page). Build small stand-ins in the repo: a local ticket service over HTTP with a scoped token and a way to force a 503, plus a customers file. Swap in the real ones if the course adds them.
2. Priya's policy number is HM-20418 (the Maven spec). Her member note was updated to match. Customer record: Harbour Plus, active. Marcus Lee stays HM-48213-77.
3. Model: keep claude-sonnet-5-5 with EFFORT=low, as in weeks 1 and 2. (The live demo used OpenAI; not needed.)
4. Graph shape: a fixed pipeline with branches (lookup, search, draft, approval interrupt, update, escalate), not a free-roaming agent. The step budget still counts model turns.
5. Approval happens in the terminal: the run script shows the draft and asks approve or reject. A web UI is optional later (week 6 demo).
6. Memory: "nothing persistent yet", with reasons, and a list of what was refused.
7. Do both recommended extras: the MCP note and timeouts in config.

## Locked test cases
See evals/week3_cases.md. Do not edit that file.

## Keep working
Weeks 1 and 2 must keep working: the 53 existing tests pass and scripts/access_test.py still prints PASS. Week 2 decisions and files are in docs/week-2-spec.md.
