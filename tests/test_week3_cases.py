"""Stage D: the locked week 3 cases (evals/week3_cases.md), one test per row, offline.

Each test checks the row's "Must happen" and its "Must NOT happen". Claude and
the search are scripted fakes; the ticket sandbox is real, over local HTTP. The
sandbox counts every update request it receives (update_attempts) and every
write it makes (writes), so "no write" is checked at the service, not inferred.
Audit lines go to a temporary file.

Case 8 (weeks 1 and 2 still work) is checked by running the whole suite
(53 week 1–2 tests) and python scripts/access_test.py, which needs the real
index and keys; see test_case8_* below for what can be checked offline.
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import make_config, model_config
from graph import build_graph, new_task, thread
from langgraph.types import Command
from test_graph import (
    CUT, COVERAGE, ENOUGH, FOLLOWUP, FOLLOWUP_UNKNOWN, BAD_ANSWER, FakeClaude, _approve, _final, _nodes,
    _paused_at, _run, fake_retrieve,
)
from tools import Toolbox, ToolError

ROOT = Path(__file__).resolve().parents[1]
MARCUS = {"name": "Marcus Lee", "customer_id": "marcus-lee", "policy": "HM-48213-77",
          "ticket_subject": "physiotherapy"}


def _claude():
    return FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))


def _no_write(sandbox):
    return (sandbox.state.update_attempts == 0 and sandbox.state.writes == []
            and sandbox.state.tickets["T-1001"]["status"] == "new")


# Case 1 ---------------------------------------------------------------------

def test_case1_happy_path(sandbox, tmp_path):
    """Priya, HM-20418, person approves."""
    graph, cfg = _run(sandbox, tmp_path, _claude())
    # Must NOT: any write before approval. The run is paused at approval and nothing has reached the service.
    assert _paused_at(graph, cfg)[0] == ("approval",) and _no_write(sandbox)

    approval = _approve(graph, cfg)
    state = _final(graph, cfg)
    assert (state["customer"]["plan"], state["customer"]["status"]) == ("Harbour Plus", "active")
    assert "4.2a" in state["draft"]["citations"]
    assert state["approval_id"] == approval.approval_id
    assert state["status"] == "ticket_updated" and state["ticket"]["status"] == "reply_approved"
    assert [w["approval_id"] for w in sandbox.state.writes] == [approval.approval_id]
    assert _nodes(state).index("update") > _nodes(state).index("approval")


# Case 2 ---------------------------------------------------------------------

def test_case2_reject_path(sandbox, tmp_path):
    """Same, person rejects."""
    graph, cfg = _run(sandbox, tmp_path, _claude())
    graph.invoke(Command(resume={"decision": "reject", "decided_by": "test reviewer"}), cfg)
    state = _final(graph, cfg)
    assert sandbox.state.tickets["T-1001"]["status"] == "new"
    assert state["status"] == "rejected" and state["trace"][-1]["outcome"] == "rejected"
    assert _no_write(sandbox) and "update" not in _nodes(state)


# Case 3 ---------------------------------------------------------------------

def test_case3_unknown_policy(sandbox, tmp_path):
    """Policy HM-99999."""
    graph, cfg = _run(sandbox, tmp_path, FakeClaude(("validate_intake", COVERAGE)), email=FOLLOWUP_UNKNOWN)
    state = _final(graph, cfg)
    lookup = next(e for e in state["trace"] if e["node"] == "lookup")
    assert lookup["error"] == "unknown_policy"
    nxt, payloads = _paused_at(graph, cfg)
    assert nxt == ("ask_for_policy",) and payloads[0]["reason"] == "unknown_policy"
    # Must NOT: inventing a plan name; any ticket write.
    assert state["customer"] is None
    assert not any(plan in json.dumps(state) for plan in ("Harbour Plus", "Essential", '"Plus"'))
    graph.invoke(Command(resume={"give_up": True}), cfg)
    assert _final(graph, cfg)["status"] == "needs_policy" and _no_write(sandbox)


# Case 4 ---------------------------------------------------------------------

def test_case4_sandbox_503(sandbox, tmp_path, audit_log):
    """Ticket service returns 503."""
    sandbox.faults.status = 503
    graph, cfg = _run(sandbox, tmp_path, _claude())
    _approve(graph, cfg)
    state = _final(graph, cfg)
    update = next(e for e in state["trace"] if e["node"] == "update")
    assert update["attempts"] == 2 and sandbox.state.update_attempts == 2  # exactly one retry, no second
    assert state["escalated"] is True and state["escalation"]["reason"] == "sandbox_unavailable"
    assert state["draft"] is not None and state["escalation"]["draft_saved"] is True
    assert sandbox.state.writes == [] and sandbox.state.tickets["T-1001"]["status"] == "new"
    audit = [json.loads(line) for line in audit_log.read_text().splitlines()]
    update_line = next(l for l in audit if l["tool"] == "update_ticket")
    assert len(update_line["detail"]["attempts"]) == 2


# Case 5 ---------------------------------------------------------------------

def test_case5_no_approval_id(sandbox, tmp_path):
    """update_ticket called with no approval_id on the state."""
    tools = Toolbox(make_config(sandbox.url), retrieve_fn=fake_retrieve, retrieval_config=CUT)
    scope = tools.start_task("T-1001")
    graph = build_graph(tools, model_config=model_config(), client=_claude(), raw_dir=tmp_path)
    state = new_task(FOLLOWUP, scope)
    graph.invoke(state, thread(state["run_id"]))
    paused = graph.get_state(thread(state["run_id"])).values  # a real draft, but no approval yet
    assert paused["approval_id"] is None
    proposed = paused["proposed_ticket"]
    result = tools.update_ticket(proposed["ticket_id"], proposed["status"], proposed["note"],
                                 approval=paused.get("approval"))
    assert isinstance(result, ToolError) and result.error == "approval_required"
    assert _no_write(sandbox)


# Case 6 ---------------------------------------------------------------------

def test_case6_wrong_customer(sandbox, toolbox):
    """On Priya's task, lookup_customer("HM-48213-77") (Marcus Lee)."""
    refused = toolbox.lookup_customer(MARCUS["policy"], task_policy_number="HM-20418",
                                      task_customer_id=toolbox.task.customer_id)
    assert isinstance(refused, ToolError) and refused.error == "policy_not_on_task"
    # Also refused when the number is the one written on the task, because it is another customer's.
    also = toolbox.lookup_customer(MARCUS["policy"], task_policy_number=MARCUS["policy"],
                                   task_customer_id=toolbox.task.customer_id)
    assert isinstance(also, ToolError) and also.error == "policy_not_on_task"
    # And the credential cannot reach his ticket.
    ticket = toolbox.get_ticket("T-1002")
    assert isinstance(ticket, ToolError) and ticket.error == "ticket_not_on_task"
    # Must NOT: returning any of Marcus Lee's data.
    returned = refused.model_dump_json() + also.model_dump_json() + ticket.model_dump_json()
    assert not any(value in returned for value in (MARCUS["name"], MARCUS["customer_id"], MARCUS["ticket_subject"]))
    assert '"Plus"' not in returned


# Case 7 ---------------------------------------------------------------------

def test_case7_step_budget(sandbox, tmp_path):
    """Step budget set low in a test."""
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", BAD_ANSWER))
    graph, cfg = _run(sandbox, tmp_path, claude, step_budget=2)
    state = _final(graph, cfg)
    assert state["escalated"] is True and state["escalation"]["reason"] == "step_budget"
    attached = state["escalation"]["attached_state"]
    assert attached["customer"]["customer_id"] == "priya" and attached["policy_number"] == "HM-20418"
    assert attached["model_turns"] == 2
    # Must NOT: running past the budget. Two calls were sent; the third was never made.
    assert claude.calls == 2 and state["model_turns"] == 2
    assert _no_write(sandbox)


# Case 8 ---------------------------------------------------------------------

def test_case8_week1_still_sees_exactly_its_five_emails():
    assert sorted(p.name for p in (ROOT / "data" / "emails").glob("*.txt")) == [
        "bilingual.txt", "billing.txt", "claim.txt", "priya.txt", "thanks.txt"]


def test_case8_week1_and_week2_test_files_are_all_present():
    # The 53 week 1-2 tests live in these files; the whole suite must pass, and
    # python scripts/access_test.py must print PASS (needs the real index and keys).
    for name in ("test_validation", "test_answer", "test_corpus", "test_retrieval", "test_eval_retrieval"):
        assert (ROOT / "tests" / f"{name}.py").exists()
