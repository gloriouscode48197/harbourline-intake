"""Stage B: the week 3 graph. Offline: a fake Claude, a fake search, the real sandbox over local HTTP.

Each test runs one task on Priya's ticket T-1001 with the in-memory checkpointer,
pauses where the graph pauses, and resumes the way a person would.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from anthropic.types import Message

from conftest import make_config, model_config
from graph import TaskState, build_graph, new_task, thread
from langgraph.types import Command
from retrieval import Hit, RetrievalConfig, RetrievalResult
from tools import AgentConfig, Approval, Toolbox

ROOT = Path(__file__).resolve().parents[1]
FOLLOWUP = ROOT / "data" / "emails" / "week-3" / "priya-followup.txt"
FOLLOWUP_UNKNOWN = ROOT / "data" / "emails" / "week-3" / "priya-followup-unknown-policy.txt"
FIRST_EMAIL = ROOT / "data" / "emails" / "priya.txt"
CUT = RetrievalConfig(_env_file=None, min_score_rerank=0.0002)
MARCUS_FIELDS = ("Marcus", "marcus-lee", "HM-48213-77")

COVERAGE = {"category": "coverage", "missing_fields": [], "next_action": "draft",
            "customer_message": "Thank you, we are looking into this.", "confidence": 0.9}
ENOUGH = {"evidence": "enough", "citations": ["4.2a"],
          "customer_message": "Under clause 4.2a, in-network specialist visits such as a dermatologist "
                              "are covered with a referral from your primary care doctor."}
BAD_ANSWER = {"evidence": "enough", "citations": [], "customer_message": "Covered."}  # breaks a citation rule


def _message(n, tool, tool_input):
    return Message.model_validate({
        "id": f"msg_{n:02d}", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
        "content": [{"type": "tool_use", "id": f"toolu_{n:02d}", "name": tool, "input": tool_input}],
        "stop_reason": "tool_use", "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    })


class FakeClaude:
    """Answers each call with the next scripted (tool, input); fails the test if called once too often."""

    def __init__(self, *script):
        self.messages = self
        self._script = list(script)
        self.calls = 0

    def create(self, **kwargs):
        if not self._script:
            pytest.fail("Claude was called more times than the test expected")
        self.calls += 1
        tool, tool_input = self._script.pop(0)
        return _message(self.calls, tool, tool_input)


def _hits():
    def hit(rank, cid, score, text):
        return Hit(rank=rank, chunk_id=cid, clause_id=cid, customer_id="shared", title="Specialist visits"
                   if cid == "4.2a" else "Getting a referral", superseded_by=None, score=score,
                   scores={"rerank": score}, text=text)
    return [hit(1, "4.2a", 0.93, "Visits to in-network specialists are covered with a referral."),
            hit(2, "5.1", 0.4, "A member gets a referral by asking their primary care doctor.")]


def fake_retrieve(query, customer_id, k=5, mode="hybrid_rerank"):
    return RetrievalResult(query=query, customer_id=customer_id, mode=mode, k=k, hits=_hits(),
                           dropped_superseded=[], old_rule_requested=False, chunks_searched=20,
                           chunks_excluded=2)


def _run(sandbox, tmp_path, claude, email=FOLLOWUP, **settings):
    """Start a task on T-1001 and run until the graph pauses or ends."""
    config = make_config(sandbox.url).model_copy(update=settings)
    tools = Toolbox(config, retrieve_fn=fake_retrieve, retrieval_config=CUT)
    scope = tools.start_task("T-1001")
    graph = build_graph(tools, model_config=model_config(), client=claude, raw_dir=tmp_path / "raw")
    state = new_task(email, scope)
    cfg = thread(state["run_id"])
    graph.invoke(state, cfg)
    return graph, cfg


def _paused_at(graph, cfg):
    snapshot = graph.get_state(cfg)
    payloads = [i.value for t in snapshot.tasks for i in t.interrupts]
    return snapshot.next, payloads


def _final(graph, cfg) -> TaskState:
    return graph.get_state(cfg).values


def _approve(graph, cfg, ticket_id="T-1001"):
    approval = Approval.new(ticket_id, decided_by="test reviewer")
    graph.invoke(Command(resume={"decision": "approve", "approval": approval.model_dump()}), cfg)
    return approval


def _nodes(state):
    return [e["node"] for e in state["trace"]]


# --------------------------------------------------------------------- shape

def test_graph_has_the_planned_steps(sandbox):
    graph = build_graph(Toolbox(make_config(sandbox.url)), model_config=model_config())
    nodes = {n for n in graph.get_graph().nodes if not n.startswith("__")}
    assert nodes == {"intake", "ask_for_policy", "lookup", "search", "draft", "approval", "update", "escalate"}


def test_only_the_approval_step_leads_to_update(sandbox):
    edges = build_graph(Toolbox(make_config(sandbox.url)), model_config=model_config()).get_graph().edges
    assert {e.source for e in edges if e.target == "update"} == {"approval"}


# ------------------------------------------------------------- happy and reject

def test_happy_path_pauses_before_any_write_then_writes_once(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude)

    nxt, payloads = _paused_at(graph, cfg)
    assert nxt == ("approval",)
    assert sandbox.state.update_attempts == 0 and sandbox.state.writes == []
    shown = payloads[0]
    assert shown["citations"] == ["4.2a"] and "4.2a" in shown["proposed_ticket"]["note"]
    assert shown["customer"]["plan"] == "Harbour Plus" and shown["customer"]["status"] == "active"

    approval = _approve(graph, cfg)
    state = _final(graph, cfg)
    assert state["status"] == "ticket_updated" and state["escalated"] is False
    assert state["approval_id"] == approval.approval_id
    assert state["ticket"]["status"] == "reply_approved"
    assert state["ticket"]["approval_ids"] == [approval.approval_id]
    assert len(sandbox.state.writes) == 1
    assert _nodes(state) == ["intake", "lookup", "search", "draft", "approval", "update"]
    assert state["policy_number"] == "HM-20418" and state["policy_source"] == "email"
    assert state["intake"]["category"] == "coverage"
    assert state["model_turns"] == 2


def test_reject_path_writes_nothing(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude)
    graph.invoke(Command(resume={"decision": "reject", "decided_by": "test reviewer",
                                 "reason": "tone"}), cfg)
    state = _final(graph, cfg)
    assert state["status"] == "rejected" and state["decision"]["decision"] == "reject"
    assert state["approval_id"] is None
    assert state["trace"][-1]["outcome"] == "rejected"
    assert sandbox.state.update_attempts == 0 and sandbox.state.writes == []
    assert sandbox.state.tickets["T-1001"]["status"] == "new"


def test_an_approval_for_another_ticket_escalates_without_a_write(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude)
    _approve(graph, cfg, ticket_id="T-1002")
    state = _final(graph, cfg)
    assert state["escalated"] and state["escalation"]["reason"] == "approval_mismatch"
    assert sandbox.state.update_attempts == 0


# ------------------------------------------------------------- policy number

def test_unknown_policy_asks_for_a_correction_and_invents_nothing(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude, email=FOLLOWUP_UNKNOWN)

    nxt, payloads = _paused_at(graph, cfg)
    assert nxt == ("ask_for_policy",) and payloads[0]["reason"] == "unknown_policy"
    state = _final(graph, cfg)
    assert state["customer"] is None and "Harbour" not in json.dumps(state)
    assert [e["node"] for e in state["trace"]] == ["intake", "lookup"]
    assert state["trace"][-1]["error"] == "unknown_policy"

    graph.invoke(Command(resume={"policy_number": "HM-20418"}), cfg)  # the corrected number
    assert _paused_at(graph, cfg)[0] == ("approval",)
    state = _final(graph, cfg)
    assert state["policy_source"] == "correction" and state["corrections"] == 1
    assert sandbox.state.writes == []


def test_giving_up_on_the_policy_number_ends_without_a_write(sandbox, tmp_path):
    graph, cfg = _run(sandbox, tmp_path, FakeClaude(("validate_intake", COVERAGE)), email=FOLLOWUP_UNKNOWN)
    graph.invoke(Command(resume={"give_up": True}), cfg)
    state = _final(graph, cfg)
    assert state["status"] == "needs_policy" and state["escalated"] is False
    assert sandbox.state.update_attempts == 0


def test_corrections_stop_after_the_limit(sandbox, tmp_path):
    graph, cfg = _run(sandbox, tmp_path, FakeClaude(("validate_intake", COVERAGE)),
                      email=FOLLOWUP_UNKNOWN, max_policy_corrections=1)
    graph.invoke(Command(resume={"policy_number": "HM-11111"}), cfg)  # still unknown
    state = _final(graph, cfg)
    assert state["status"] == "needs_policy" and graph.get_state(cfg).next == ()
    assert _nodes(state) == ["intake", "lookup", "ask_for_policy", "lookup", "ask_for_policy"]


def test_an_email_without_a_policy_number_asks_for_one(sandbox, tmp_path):
    ask = {**COVERAGE, "missing_fields": ["policy_number"], "next_action": "ask",
           "customer_message": "Could you send your policy number?"}
    graph, cfg = _run(sandbox, tmp_path, FakeClaude(("validate_intake", ask)), email=FIRST_EMAIL)
    nxt, payloads = _paused_at(graph, cfg)
    assert nxt == ("ask_for_policy",) and payloads[0]["reason"] == "no_policy_number"


def test_marcus_number_on_priyas_task_is_refused_and_escalated(sandbox, tmp_path):
    email = tmp_path / "followup-marcus.txt"
    email.write_text(FOLLOWUP.read_text().replace("HM-20418", "HM-48213-77"))
    graph, cfg = _run(sandbox, tmp_path, FakeClaude(("validate_intake", COVERAGE)), email=email)
    state = _final(graph, cfg)
    assert state["escalated"] and state["escalation"]["reason"] == "policy_not_on_task"
    assert state["customer"] is None
    assert not any(f in json.dumps(state["escalation"]) for f in ("Marcus", "marcus-lee", "Plus\""))
    assert sandbox.state.update_attempts == 0


def test_a_non_coverage_email_is_escalated(sandbox, tmp_path):
    billing = {**COVERAGE, "category": "billing"}
    graph, cfg = _run(sandbox, tmp_path, FakeClaude(("validate_intake", billing)))
    state = _final(graph, cfg)
    assert state["escalated"] and state["escalation"]["reason"] == "not_coverage"


# --------------------------------------------------------------- failures

def test_503_retries_once_then_escalates_with_the_draft_saved(sandbox, tmp_path):
    sandbox.faults.status = 503
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude)
    approval = _approve(graph, cfg)
    state = _final(graph, cfg)
    assert state["escalated"] is True and state["status"] == "escalated"
    assert state["escalation"]["reason"] == "sandbox_unavailable"
    assert state["escalation"]["draft_saved"] and state["draft"]["citations"] == ["4.2a"]
    assert state["escalation"]["attached_state"]["approval_id"] == approval.approval_id
    update = next(e for e in state["trace"] if e["node"] == "update")
    assert update["attempts"] == 2 and sandbox.state.update_attempts == 2
    assert sandbox.state.writes == [] and sandbox.state.tickets["T-1001"]["status"] == "new"


def test_step_budget_escalates_with_the_state_attached(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE))  # a second call would fail the test
    graph, cfg = _run(sandbox, tmp_path, claude, step_budget=1)
    state = _final(graph, cfg)
    assert state["escalated"] and state["escalation"]["reason"] == "step_budget"
    assert state["escalation"]["from_node"] == "draft"
    assert state["model_turns"] == 1 and claude.calls == 1
    attached = state["escalation"]["attached_state"]
    assert attached["customer"]["customer_id"] == "priya" and attached["model_turns"] == 1
    assert sandbox.state.update_attempts == 0


def test_step_budget_counts_retries_inside_the_draft(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", BAD_ANSWER))
    graph, cfg = _run(sandbox, tmp_path, claude, step_budget=2)
    state = _final(graph, cfg)
    assert state["escalation"]["reason"] == "step_budget" and state["model_turns"] == 2


def test_a_search_failure_is_handled_on_an_edge(sandbox, tmp_path):
    def broken(*args, **kwargs):
        raise RuntimeError("index/ not found")
    tools = Toolbox(make_config(sandbox.url), retrieve_fn=broken, retrieval_config=CUT)
    scope = tools.start_task("T-1001")
    graph = build_graph(tools, model_config=model_config(), client=FakeClaude(("validate_intake", COVERAGE)),
                        raw_dir=tmp_path)
    state = new_task(FOLLOWUP, scope)
    graph.invoke(state, thread(state["run_id"]))
    final = _final(graph, thread(state["run_id"]))
    assert final["escalation"]["reason"] == "search_failed"
    assert final["trace"][-2]["node"] == "search" and final["trace"][-2]["next"] == "escalate"


# ------------------------------------------------------------- redraw from state

def test_the_trace_redraws_the_run(sandbox, tmp_path):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude)
    _approve(graph, cfg)
    trace = _final(graph, cfg)["trace"]
    assert [e["step"] for e in trace] == list(range(1, len(trace) + 1))
    for event, following in zip(trace, trace[1:]):
        assert event["next"] == following["node"]  # each event names the edge to the next step
    assert trace[-1]["next"] == "end"


def test_the_settings_are_in_config():
    settings = AgentConfig(_env_file=None)
    assert settings.step_budget == 8 and settings.max_policy_corrections == 2
