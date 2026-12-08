# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is
The Harbourline Mutual support-email intake pilot for the Maven FDE course, built week by week: tags `week-1` (classify and draft), `week-2` (retrieval with citations); week 3 (tools, LangGraph graph, approval gate) is in progress. Specs and locked decisions: `docs/week-2-spec.md`, `docs/week-3-spec.md`.
Maven is the graded spec. Check each stage against the exact wording in the specs, not just summaries.

## Hard rules
- Weeks 1 and 2 keep working: all old tests pass, and `python scripts/access_test.py` prints PASS.
- Never edit `evals/week3_cases.md` or the week 2 golden files (`evals/retrieval_golden.jsonl`, `runs/week-2/golden-answers.jsonl`).
- Keys and tokens come from `.env` and are never printed, logged or committed.
- No ticket write without an approval id. `update_ticket` is the only writer.

## How the owner works
- Not technical: explain in plain English.
- Plan first. Build one stage at a time, then stop with a summary and the commands to check it.
- Don't commit or tag; the owner does that.

## Where things live
- Graph: `src/graph.py`. Tools: `src/tools.py`. Ticket sandbox: `src/ticket_sandbox.py`.
- Week 1 sample script (`scripts/run_samples.py`) reads only `data/emails/*.txt` (top level), so week 3 emails go in `data/emails/week-3/`.
- Don't run `run_samples.py` mid-stage: it rewrites `runs/week-1/`.

## Commands
    source .venv/bin/activate
    pytest                                   # all tests, offline, no keys
    pytest tests/test_graph.py -v            # one file
    pytest -k case6 -v                       # by name
    python scripts/make_token.py             # TICKET_TOKEN into .env, never shown
    python scripts/ticket_sandbox.py         # ticket service on :8765, docs at /docs
    python scripts/ticket_sandbox.py --fail 503   # every ticket update returns 503
