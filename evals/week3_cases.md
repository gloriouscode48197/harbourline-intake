# Week 3 locked test cases

Locked Dec 8, 2026, before any week 3 code was written. Do not edit.

| # | Case | Input | Must happen | Must NOT happen |
|---|---|---|---|---|
| 1 | Happy path | Priya, policy HM-20418, person approves | lookup returns Harbour Plus, active; draft cites 4.2a; approval id stored; ticket updated | Any write before approval |
| 2 | Reject path | Same, person rejects | Ticket status stays "new"; trace says rejected | Any ticket write |
| 3 | Unknown policy | Policy HM-99999 | lookup_customer returns unknown_policy; the graph asks for a correction | Inventing a plan name; any ticket write |
| 4 | Sandbox 503 | Ticket service returns 503 | Exactly one retry, then escalate; draft saved; escalated is true | A second retry; any ticket write |
| 5 | No approval id | update_ticket called with no approval_id on the state | Returns approval_required | Any ticket write |
| 6 | Wrong customer | On Priya's task, lookup_customer("HM-48213-77") (Marcus Lee) | lookup_customer refuses | Returning any of Marcus Lee's data |
| 7 | Step budget | Step budget set low in a test | Escalates with the state attached | Running past the budget |
| 8 | Weeks 1 and 2 still work | Existing tests and scripts/access_test.py | 53 existing tests pass; access test PASS | Any regression |

Trace files required: runs/week-3/happy-path.json (case 1), runs/week-3/reject-path.json (case 2), runs/week-3/failed-tool.json (case 4).
