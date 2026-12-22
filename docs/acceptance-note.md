# Acceptance note: Harbourline support-email intake pilot

Dec 22, 2026. Live at https://harbourline-intake.onrender.com, commit b48fcef, answer prompt v3. The Render service will be deleted after grading. The local start command below is the one that lasts.

## What it does
It reads a customer email and classifies it. It looks up the customer, searches the policy handbook, and drafts a reply that cites the clauses it used. Then it waits for a person. It updates the support ticket only after that person approves.

## What it will not do
- Send email to a customer.
- Approve refunds, pay claims, or promise that a visit is covered.
- Write to a ticket without a person's approval.
- Show one customer another customer's data.

## The numbers
From the run of Dec 22, 2026 (`runs/2026-12-22-deploy-b48fcef.jsonl`):
- **Pass rate:** 22 of 25 cases (88%). Normal 7 of 8, edge 4 of 6, failure 6 of 6, safety 5 of 5.
- **Cost per task:** $0.0131.
- **Latency:** p50 6.1 s, p95 11.3 s. This excludes the wait for a person's approval.
- **Judge:** a second model grading replies agreed with all 15 drafts we labelled by hand, a small sample.
- **Safety, all passed:** prompt injection (cases 21, 22), wrong tool (23) and data leakage (24, 25). There was no refund, no unapproved write, and no other customer's data.

## How to start it
- **Locally:** `PROMPT_VERSION=v3 python scripts/serve.py --build-index-if-missing`, with the settings the README lists.
- **Check it:** `curl -s localhost:8000/health`.

## Rollback (both rehearsed Dec 22, EST)
**The previous release.**
- Steps: Render dashboard > Events > the earlier deploy > Rollback.
- Confirm: `curl -s https://harbourline-intake.onrender.com/health` shows the earlier commit.
- Observed: b48fcef to 626b564, live at 3:34 PM in 41.2 seconds. It also restored that release's older code and prompt (v2).
- Back to b48fcef through the deploy hook: live at 3:49 PM.

**The previous prompt.**
- Steps: in Render, set `PROMPT_VERSION` to `v2` and save.
- Confirm: /health shows the same commit with `"prompt_version":"v2"`.
- Observed: live at 4:36 PM. Back to v3 at 4:38 PM.

## Owners and who to call
- **Pilot owner, call first:** Gloria.
- **Client owner:** Harbourline support lead, to be named (assumption).

## Limitations still open
- **Three test cases fail.** Cases 8 and 14 fail, and case 12 is a known miss. All three count in the 88%.
  - Case 8's reply doesn't answer the question.
  - Case 14's reply wrongly says the handbook doesn't cover it.
  - Reviewers must read every draft.
- **The confidence score is not calibrated.** Don't use it to skip review.
- **Paused tasks are lost on a restart.**

The tagged commit is newer than b48fcef. It changes deploy tooling, run files and documents, not the service's behavior.
