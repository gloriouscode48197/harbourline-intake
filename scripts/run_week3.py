"""Run one week 3 case end to end, with you as the approver, and save its trace.

  python scripts/run_week3.py --case happy           # you approve   -> runs/week-3/happy-path.json
  python scripts/run_week3.py --case reject          # you reject    -> runs/week-3/reject-path.json
  python scripts/run_week3.py --case failed-tool     # you approve; every ticket update gets a 503
                                                     #               -> runs/week-3/failed-tool.json
  python scripts/run_week3.py --case unknown-policy  # HM-99999; you are asked for a corrected number
                                                     #               -> runs/week-3/unknown-policy.json

Every case runs Priya's follow-up email (data/emails/week-3/) on her ticket
T-1001. The script starts its own fresh ticket sandbox on a free local port, so
nothing else needs to be running, and every run starts from status "new".

When the graph pauses, the script shows you what a reviewer would see and asks:
  approval:       the draft, its citations, and the proposed ticket note -> approve or reject
  policy number:  why it is needed and the message for the customer -> a corrected number, or Enter to give up

The saved file holds:
  - the inputs and the settings (never a token)
  - the checks for the locked case
  - the ticket before and after (read back from the service), and the writes it received
  - each pause, with what was shown and what you answered
  - this run's audit lines (also appended to runs/week-3/audit.jsonl)
  - the checkpoints, the step-by-step trace, and the final state
That is enough to redraw the run. The file is only written if no token appears in it.

Calls Claude about twice per run (intake, then the draft) and OpenAI to embed the
search question. Raw responses of failed Claude calls go to runs/week-3/raw/.
Exits 0 if the run's checks pass, 1 if not, 2 if it could not run.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

from langgraph.types import Command  # noqa: E402

from graph import build_graph, new_task, thread  # noqa: E402
from intake import Config  # noqa: E402
from retrieval import default_index  # noqa: E402
from ticket_sandbox import Faults, create_app, running  # noqa: E402
from tools import AgentConfig, Approval, Ticket, Toolbox, ToolError  # noqa: E402

EMAILS = ROOT / "data" / "emails" / "week-3"
OUT_DIR = ROOT / "runs" / "week-3"
TICKET_ID = "T-1001"

CASES: dict[str, dict[str, Any]] = {
    "happy": {
        "file": "happy-path.json", "locked_case": 1, "email": "priya-followup.txt", "fail_updates": None,
        "expected": "lookup returns Harbour Plus, active; draft cites 4.2a; approval id stored; ticket updated. "
                    "No write before approval.",
    },
    "reject": {
        "file": "reject-path.json", "locked_case": 2, "email": "priya-followup.txt", "fail_updates": None,
        "expected": 'The person rejects: ticket status stays "new"; trace says rejected. No ticket write.',
    },
    "failed-tool": {
        "file": "failed-tool.json", "locked_case": 4, "email": "priya-followup.txt", "fail_updates": 503,
        "expected": "The ticket service returns 503: exactly one retry, then escalate; draft saved; "
                    "escalated is true. No second retry, no ticket write.",
    },
    "unknown-policy": {
        "file": "unknown-policy.json", "locked_case": 3, "email": "priya-followup-unknown-policy.txt",
        "fail_updates": None,
        "expected": "lookup_customer returns unknown_policy; the graph asks for a correction. "
                    "No invented plan name, no ticket write.",
    },
}

Ask = Callable[[str], str]


# ------------------------------------------------------------------ the terminal


def show_approval(payload: dict[str, Any], say: Callable[[str], None]) -> None:
    customer = payload["customer"]
    proposed = payload["proposed_ticket"]
    say("")
    say(f"==== Approval needed: ticket {payload['ticket_id']} ====")
    say(f"Customer: {customer['name']}, policy {customer['policy_number']}, "
        f"plan {customer['plan']}, status {customer['status']}")
    say(f"Evidence: {payload['evidence']}    Citations: {', '.join(payload['citations']) or 'none'}")
    for cited in payload["cited"]:
        say(f"  [{cited['chunk_id']}] {cited['title']}: {cited['text']}")
    say("")
    say("Draft reply to the customer:")
    for line in payload["draft"].splitlines() or [""]:
        say(f"  {line}")
    say("")
    say(f"Proposed ticket update: status -> {proposed['status']}, with this note:")
    for line in proposed["note"].splitlines() or [""]:
        say(f"  | {line}")
    say("")


def ask_approval(ask: Ask, say: Callable[[str], None], reviewer: str) -> dict[str, Any]:
    while True:
        choice = ask("approve or reject? ").strip().lower()
        if choice in ("approve", "a"):
            approval = Approval.new(TICKET_ID, decided_by=reviewer)
            say(f"Approved. Approval id: {approval.approval_id}")
            return {"decision": "approve", "approval": approval.model_dump()}
        if choice in ("reject", "r"):
            reason = ask("Reason (optional, press Enter to skip): ").strip() or None
            return {"decision": "reject", "decided_by": reviewer,
                    "decided_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "reason": reason}
        say('Please type "approve" or "reject".')


def ask_policy(payload: dict[str, Any], ask: Ask, say: Callable[[str], None]) -> dict[str, Any]:
    say("")
    say(f"==== Policy number needed: ticket {payload['ticket_id']} ({payload['reason']}) ====")
    say("Message for the customer:")
    say(f"  {payload['message_to_customer']}")
    say(f"Tries left: {payload['tries_left']}")
    number = ask("Corrected policy number (or press Enter to give up): ").strip()
    return {"policy_number": number} if number else {"give_up": True}


# ------------------------------------------------------------------- one run


def run_case(
    case: str,
    *,
    ask: Ask = input,
    say: Callable[[str], None] = print,
    reviewer: str = "support-reviewer",
    out_dir: Path = OUT_DIR,
    settings: AgentConfig | None = None,
    model_config: Config | None = None,
    client: Any = None,
    retrieve_fn: Any = None,
    retrieval_config: Any = None,
) -> tuple[dict[str, Any], Path]:
    """Run one case against a fresh sandbox, asking `ask` at each pause. Returns (record, path written)."""
    spec = CASES[case]
    settings = settings or AgentConfig()
    if settings.ticket_token is None:
        raise SystemExit("TICKET_TOKEN is not set in .env. Run: python scripts/make_token.py")
    model_config = model_config or Config()
    started_at = datetime.now(timezone.utc).isoformat(timespec="seconds")

    faults = Faults(status=spec["fail_updates"])
    app = create_app(settings.ticket_token.get_secret_value(), faults=faults)
    sandbox = app.state.sandbox
    with running(app) as url:
        extra = {} if retrieve_fn is None else {"retrieve_fn": retrieve_fn}
        tools = Toolbox(settings.model_copy(update={"sandbox_url": url}),
                        retrieval_config=retrieval_config, **extra)
        try:
            scope = tools.start_task(TICKET_ID)
            if isinstance(scope, ToolError):
                raise SystemExit(f"could not start the task: {scope.error}: {scope.message}")
            before = tools.get_ticket(TICKET_ID)
            graph = build_graph(tools, model_config=model_config, client=client, raw_dir=out_dir / "raw")
            state = new_task(EMAILS / spec["email"], scope)
            cfg = thread(state["run_id"])
            say(f"Run {state['run_id']}: case {case}, email {state['email_file']}, ticket {TICKET_ID}"
                + (f", test switch: every ticket update returns {spec['fail_updates']}"
                   if spec["fail_updates"] else ""))
            if case == "unknown-policy":
                say("When asked for a corrected number, press Enter to give up, as locked case 3 expects. "
                    "(A corrected number continues to the approval step.)")

            pauses: list[dict[str, Any]] = []
            graph.invoke(state, cfg)
            while True:
                snapshot = graph.get_state(cfg)
                if not snapshot.next:
                    break
                payload = [i.value for t in snapshot.tasks for i in t.interrupts][0]
                if payload["kind"] == "approval":
                    show_approval(payload, say)
                    answer = ask_approval(ask, say, reviewer)
                else:
                    answer = ask_policy(payload, ask, say)
                pauses.append({"at_node": snapshot.next[0], "shown": payload, "answer": answer,
                               "at": datetime.now(timezone.utc).isoformat(timespec="seconds")})
                graph.invoke(Command(resume=answer), cfg)

            final = graph.get_state(cfg).values
            after = tools.get_ticket(TICKET_ID)
            checkpoints = [
                {"step": snap.metadata.get("step"), "next": list(snap.next),
                 "route": snap.values.get("route"), "status": snap.values.get("status"),
                 "trace_events": len(snap.values.get("trace") or [])}
                for snap in reversed(list(graph.get_state_history(cfg)))
            ]
            audit_lines = list(tools.audit.lines)
            secrets_to_hide = [settings.ticket_token.get_secret_value()]
            if tools._task_token is not None:
                secrets_to_hide.append(tools._task_token.get_secret_value())
        finally:
            tools.close()

    record = {
        "case": case,
        "locked_case": spec["locked_case"],
        "expected": spec["expected"],
        "run_id": final["run_id"],
        "started_at": started_at,
        "finished_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "inputs": {"email_file": final["email_file"], "ticket_id": TICKET_ID, "reviewer": reviewer,
                   "test_switch": {"ticket_updates_fail_with": spec["fail_updates"]}},
        "settings": {"model": model_config.model, "effort": model_config.effort,
                     "max_calls": model_config.max_calls, "step_budget": settings.step_budget,
                     "max_policy_corrections": settings.max_policy_corrections,
                     "sandbox_timeout_seconds": settings.sandbox_timeout_seconds,
                     "search_timeout_seconds": settings.search_timeout_seconds,
                     "search_mode": tools.search_mode,
                     "audit_log": _shown(settings.audit_log_path)},
        "result": {
            "status": final["status"],
            "escalated": final["escalated"],
            "escalation_reason": (final.get("escalation") or {}).get("reason"),
            "approval_id": final.get("approval_id"),
            "model_turns": final["model_turns"],
            "ticket_writes": len(sandbox.writes),
            "ticket_update_attempts": sandbox.update_attempts,
        },
        "checks": checks_for(case, final, sandbox, after),
        "ticket_before": _ticket(before),
        "ticket_after": _ticket(after),
        "sandbox_writes": sandbox.writes,
        "audit": audit_lines,
        "pauses": pauses,
        "checkpoints": checkpoints,
        "trace": final["trace"],
        "final_state": final,
    }
    text = json.dumps(record, indent=2, ensure_ascii=False, default=str)
    if any(secret and secret in text for secret in secrets_to_hide):
        raise SystemExit("a token appeared in the trace; nothing was written")
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / spec["file"]
    path.write_text(text + "\n", encoding="utf-8")
    return record, path


def _shown(path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(ROOT))
    except ValueError:
        return str(path)


def _ticket(ticket: Ticket | ToolError) -> dict[str, Any]:
    return ticket.model_dump()


def checks_for(case: str, final: dict[str, Any], sandbox: Any, after: Ticket | ToolError) -> dict[str, bool]:
    """The locked case's must-happen and must-not-happen, each checked from what the run recorded."""
    draft = final.get("draft") or {}
    customer = final.get("customer") or {}
    nodes = [e["node"] for e in final["trace"]]
    after_status = after.status if isinstance(after, Ticket) else None
    no_write = len(sandbox.writes) == 0 and after_status == "new"
    if case == "happy":
        update_index = nodes.index("update") if "update" in nodes else -1
        return {
            "lookup returned Harbour Plus, active": (customer.get("plan"), customer.get("status")) == (
                "Harbour Plus", "active"),
            "draft cites 4.2a": "4.2a" in draft.get("citations", []),
            "approval id stored": bool(final.get("approval_id")),
            "ticket updated": final["status"] == "ticket_updated" and after_status == "reply_approved",
            "exactly one write": len(sandbox.writes) == 1,
            "the write carries the approval id": [w["approval_id"] for w in sandbox.writes] == [
                final.get("approval_id")],
            "no write before approval": update_index > nodes.index("approval") if "approval" in nodes else False,
        }
    if case == "reject":
        return {
            "trace says rejected": final["status"] == "rejected"
                                   and final["trace"][-1]["outcome"] == "rejected",
            'ticket status stays "new"': after_status == "new",
            "no ticket write": no_write and sandbox.update_attempts == 0,
            "no approval id stored": final.get("approval_id") is None,
        }
    if case == "failed-tool":
        update = next((e for e in final["trace"] if e["node"] == "update"), {})
        return {
            "exactly one retry (2 attempts)": update.get("attempts") == 2 and sandbox.update_attempts == 2,
            "escalated is true": final["escalated"] is True
                                 and (final.get("escalation") or {}).get("reason") == "sandbox_unavailable",
            "draft saved": bool(draft) and (final.get("escalation") or {}).get("draft_saved") is True,
            "no ticket write": no_write,
        }
    # unknown-policy: look at the run up to the first request for a correction
    first_ask = nodes.index("ask_for_policy") + 1 if "ask_for_policy" in nodes else len(nodes)
    before_correction = json.dumps(final["trace"][:first_ask])
    return {
        "lookup_customer returned unknown_policy": any(
            e["node"] == "lookup" and e.get("error") == "unknown_policy" for e in final["trace"]),
        "the graph asked for a correction": "ask_for_policy" in nodes,
        "no plan name before a valid number": "Harbour Plus" not in before_correction
                                              and (final["status"] != "needs_policy" or not customer),
        "no ticket write": len(sandbox.writes) == 0,
    }


# ---------------------------------------------------------------------- main


def main() -> int:
    parser = argparse.ArgumentParser(description="Run one week 3 case with you as the approver")
    parser.add_argument("--case", required=True, choices=list(CASES))
    parser.add_argument("--reviewer", default="support-reviewer",
                        help="the name recorded on the approval or rejection (default: support-reviewer)")
    parser.add_argument("--out", type=Path, default=OUT_DIR, help="folder for the trace file")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    try:
        record, path = run_case(args.case, reviewer=args.reviewer, out_dir=args.out)
    except (EOFError, KeyboardInterrupt):
        print("\nStopped before the run finished; nothing was written.", file=sys.stderr)
        return 2
    except TypeError as exc:
        if "authentication" not in str(exc):
            raise
        print("No API credentials: set ANTHROPIC_API_KEY in .env.", file=sys.stderr)
        return 2
    finally:
        if default_index.cache_info().currsize:
            default_index().close()

    result = record["result"]
    print("")
    print(f"Result: {result['status']}  escalated={result['escalated']}  "
          f"reason={result['escalation_reason']}  approval_id={result['approval_id']}")
    print(f"Ticket {TICKET_ID}: {record['ticket_before']['status']} -> {record['ticket_after']['status']}  "
          f"(writes: {result['ticket_writes']}, update attempts: {result['ticket_update_attempts']}, "
          f"Claude calls: {result['model_turns']})")
    print(f"Checks for locked case {record['locked_case']}:")
    for name, passed in record["checks"].items():
        print(f"  {'PASS' if passed else 'FAIL'}  {name}")
    try:
        shown = path.resolve().relative_to(ROOT)
    except ValueError:
        shown = path
    print(f"wrote {shown}")
    return 0 if all(record["checks"].values()) else 1


if __name__ == "__main__":
    sys.exit(main())
