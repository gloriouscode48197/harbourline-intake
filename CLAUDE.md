# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is
The Harbourline Mutual support-email intake pilot for the Maven FDE course, built week by week:
- tags `week-1` (classify and draft), `week-2` (retrieval with citations) and `week-3` (tools, LangGraph graph, approval gate)
- week 4 (evals, a judge, a FastAPI service on Render, a deploy gate, handover docs), finishing in Stage F

Specs and locked decisions: `docs/week-2-spec.md`, `docs/week-3-spec.md`, `docs/week-4-spec.md`. Maven is the graded spec. Check each stage against the exact wording in the specs, not just summaries.

## Hard rules
- **Old weeks keep working:**
  - all old tests pass
  - `python scripts/access_test.py` prints PASS
  - the week 3 happy path still produces a trace
- **Never edit these locked files:**
  - `evals/week3_cases.md`
  - `evals/week4_cases.md`
  - `evals/human_labels.jsonl`
  - the week 2 golden files: `evals/retrieval_golden.jsonl` and `runs/week-2/golden-answers.jsonl`

  A failing case is reported, never "fixed" by changing its expectation.
- **Keys and tokens** come from `.env` and are never printed, logged or committed. `RENDER_DEPLOY_HOOK_URL` is a secret too. Never request it outside the deploy step: on Render even a GET starts a deploy.
- **No ticket write without an approval id.** `update_ticket` is the only writer.
- **Stop `scripts/serve.py` before running the evals or `deploy.sh`.** It holds the search index open, and the suite then fails for that reason, not the model's (`runs/2026-12-22-deploy-4580e88.jsonl`).
- **Every number in a document comes from a file in `runs/`, and names it.**

## How the owner works
- Not technical: explain in plain English.
- Plan first. Build one stage at a time, then stop with a summary and the commands to check it.
- **The owner does these, never Claude:**
  - commit, tag, push, or deploy
  - run anything paid: evals, the judge, `deploy.sh` except `--gate-only`, live tasks

## Where things live
- **Graph and tools:** the graph in `src/graph.py`, the tools in `src/tools.py`, the ticket sandbox in `src/ticket_sandbox.py`.
- **Week 4:**
  - eval runner: `src/evals.py`
  - judge: `src/judge.py`
  - service: `src/service.py`, started by `scripts/serve.py`
  - deploy gate: `src/gate.py`, `scripts/deploy_gate.py`, `scripts/deploy.sh`
- **Answer prompts:** `prompts/answer_v1.md` to `answer_v3.md`. An empty `PROMPT_VERSION` means v1. Render runs v3, and v2 is the rollback target: keep it unchanged.
- **Run outputs:**
  - each suite run: `runs/<date>-<label>.jsonl`, never overwritten
  - summaries: `runs/week-4/summaries/`
  - traces: `runs/week-4/traces/<run>/`
- **Emails:** week 1's sample script (`scripts/run_samples.py`) reads only `data/emails/*.txt` (top level), so week 3 and 4 emails go in `data/emails/week-3/` and `data/emails/week-4/`.
- Don't run `run_samples.py` mid-stage: it rewrites `runs/week-1/`.

## Commands
    source .venv/bin/activate
    pytest                                   # all tests, offline, no keys
    pytest tests/test_graph.py -v            # one file
    pytest -k case6 -v                       # by name
    python scripts/make_token.py             # TICKET_TOKEN into .env, never shown
    python scripts/ticket_sandbox.py         # ticket service on :8765, docs at /docs
    python scripts/ticket_sandbox.py --fail 503   # every ticket update returns 503

    # Week 4 (free)
    python scripts/run_evals.py --list                     # the 25 cases; nothing runs
    python scripts/compare_runs.py <runA.jsonl> <runB.jsonl>
    python scripts/check_secrets.py                        # secrets in files and git history
    python scripts/deploy_gate.py check runs/<run>.jsonl   # a run's gate color
    python scripts/deploy_gate.py preflight                # /health reachable, hook URL set (never called)
    ./scripts/deploy.sh --gate-only runs/<run>.jsonl
    python scripts/make_token.py --name SERVICE_TOKEN      # the service token into .env, never shown

    # Week 4 (paid: the owner runs these)
    PROMPT_VERSION=v3 python scripts/run_evals.py --label <label> --judge   # all 25, about $0.60
    python scripts/calibrate_judge.py                      # the judge on the 15 human labels
    PROMPT_VERSION=v3 python scripts/serve.py --build-index-if-missing      # local service on :8000
    ./scripts/deploy.sh --dry-run                          # the gate on the paid suite; deploys nothing
    ./scripts/deploy.sh                                    # the gated deploy to Render
