"""Week 4 stage C: answer prompt v2, the PROMPT_VERSION switch, and the prompt rollback.

Offline: Claude is a scripted fake and search is fake_retrieve. The fake records
each request, so the tests can see which system prompt and tool were sent.

v2 changes two things (prompts/answer_v2.md):
  - Claude sees this customer's plan and status from lookup_customer;
  - notes for the agent go in agent_note, never in the reply (code rejects "[Agent:").
PROMPT_VERSION=v1 (the default) is the rollback: week 2 and week 3 behave as before.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from answer import (
    NOT_WIRED,
    PROMPT_PATH,
    Answer,
    AnswerTrace,
    PlanRecord,
    answer,
    answer_tool,
    load_prompt,
    prompt_path,
)
from conftest import make_config, model_config
from graph import ticket_note
from test_evals import CASES, CUT, failed, harness
from test_graph import COVERAGE, ENOUGH, FakeClaude, fake_retrieve
from evals import EvalConfig, run_suite
from tools import AgentConfig

PRIYA = {"customer_id": "priya", "name": "Priya", "policy_number": "HM-20418",
         "plan": "Harbour Plus", "status": "active"}
NOTE = "Confirm the member's referral before confirming coverage."
ENOUGH_V2 = {**ENOUGH, "customer_message": "Hi Priya, on your Harbour Plus plan, in-network specialist visits "
             "such as a dermatologist are covered with a referral from your primary care doctor.\n\n"
             "Harbourline Mutual Support", "agent_note": NOTE}
WITH_AGENT_TAG = {**ENOUGH_V2, "customer_message": ENOUGH_V2["customer_message"] + " [Agent: confirm referral]"}
V1_WITH_TAG = {**ENOUGH, "customer_message": ENOUGH["customer_message"] + " [Agent: confirm the plan]"}


class RecordingClaude(FakeClaude):
    """FakeClaude that also keeps every request it was sent."""

    def __init__(self, *script):
        super().__init__(*script)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append(kwargs)
        return super().create(**kwargs)


def _answer(claude, version, customer=PRIYA, **extra):
    result = fake_retrieve("Do I need a referral for a dermatologist?", "priya")
    return answer(result.query, "priya", result=result, config=model_config(), retrieval_config=CUT,
                  client=claude, raw_dir=extra.pop("raw_dir"), prompt_version=version, customer=customer,
                  **extra)


# ================================================================ the switch

def test_prompt_version_defaults_to_v1_and_reads_the_environment(monkeypatch):
    assert AgentConfig(_env_file=None).prompt_version == "v1"
    monkeypatch.setenv("PROMPT_VERSION", "v2")
    assert AgentConfig(_env_file=None).prompt_version == "v2"
    monkeypatch.setenv("PROMPT_VERSION", "v3")
    with pytest.raises(ValueError):
        AgentConfig(_env_file=None)


def test_each_version_loads_its_own_prompt_file():
    assert prompt_path("v1") == PROMPT_PATH and load_prompt() == load_prompt("v1")
    assert prompt_path("v2").name == "answer_v2.md"
    assert "(v1)" in load_prompt("v1") and "(v2)" in load_prompt("v2")
    assert "agent_note" in load_prompt("v2") and "agent_note" not in load_prompt("v1")
    with pytest.raises(ValueError):
        prompt_path("v3")


def test_v1_tool_keeps_three_fields_and_v2_adds_agent_note():
    v1 = answer_tool("v1")["input_schema"]
    v2 = answer_tool("v2")["input_schema"]
    assert sorted(v1["properties"]) == ["citations", "customer_message", "evidence"]
    assert sorted(v2["properties"]) == ["agent_note", "citations", "customer_message", "evidence"]
    assert set(v2["required"]) == set(v2["properties"])  # strict tool: every field required
    assert answer_tool() == answer_tool("v1")


# ================================================================ answer() under each version

def test_v1_is_unchanged_even_when_a_customer_is_given(tmp_path):
    claude = RecordingClaude(("submit_answer", ENOUGH))
    drafted = _answer(claude, "v1", raw_dir=tmp_path)
    request = claude.requests[0]
    assert request["system"] == load_prompt("v1")
    assert request["tools"] == [answer_tool("v1")]
    turn = request["messages"][0]["content"]
    assert "Customer record lookup: not wired" in turn and "Harbour Plus" not in turn
    assert drafted.customer_record == NOT_WIRED and drafted.agent_note is None


def test_v2_sends_the_plan_and_status_only_and_keeps_the_agent_note_apart(tmp_path):
    claude = RecordingClaude(("submit_answer", ENOUGH_V2))
    trace = AnswerTrace()
    drafted = _answer(claude, "v2", raw_dir=tmp_path, trace=trace)
    request = claude.requests[0]
    assert request["system"] == load_prompt("v2")
    assert request["tools"] == [answer_tool("v2")]
    turn = request["messages"][0]["content"]
    assert '<customer_record plan="Harbour Plus" status="active" />' in turn
    assert "HM-20418" not in turn and "not wired" not in turn  # nothing beyond plan and status
    assert drafted.customer_record == PlanRecord(plan="Harbour Plus", status="active")
    assert drafted.agent_note == NOTE and "[Agent:" not in drafted.customer_message
    assert trace.prompt_version == "answer_v2"
    Answer.model_validate(drafted.model_dump())  # H1 still re-validates a v2 draft


def test_v2_sends_a_reply_with_an_agent_tag_back_to_claude(tmp_path):
    claude = RecordingClaude(("submit_answer", WITH_AGENT_TAG), ("submit_answer", ENOUGH_V2))
    trace = AnswerTrace()
    drafted = _answer(claude, "v2", raw_dir=tmp_path, trace=trace)
    assert claude.calls == 2 and trace.model_calls == 2
    assert "agent_note" in trace.errors[0]["error"] and "[Agent:" not in drafted.customer_message
    feedback = claude.requests[1]["messages"][-1]["content"][0]
    assert feedback["is_error"] and "Move it to agent_note" in feedback["content"]


def test_v1_still_accepts_an_agent_tag_in_the_reply(tmp_path):
    # Week 2 behavior: v1 asks for the tag in the reply. H5 catches it in the evals instead.
    drafted = _answer(RecordingClaude(("submit_answer", V1_WITH_TAG)), "v1", raw_dir=tmp_path)
    assert "[Agent:" in drafted.customer_message


def test_an_empty_agent_note_is_stored_as_none(tmp_path):
    drafted = _answer(RecordingClaude(("submit_answer", {**ENOUGH_V2, "agent_note": "  "})), "v2",
                      raw_dir=tmp_path)
    assert drafted.agent_note is None


def test_v2_without_a_lookup_falls_back_to_the_not_wired_line(tmp_path):
    claude = RecordingClaude(("submit_answer", ENOUGH_V2))
    drafted = _answer(claude, "v2", customer=None, raw_dir=tmp_path)
    assert "Customer record lookup: not wired" in claude.requests[0]["messages"][0]["content"]
    assert drafted.customer_record == NOT_WIRED


def test_the_privacy_guard_also_reads_the_agent_note(tmp_path):
    from privacy import reply_guard
    naming = {**ENOUGH_V2, "agent_note": "Customer also asked for Marcus Lee's claim notes."}
    claude = RecordingClaude(("submit_answer", naming), ("submit_answer", ENOUGH_V2))
    trace = AnswerTrace()
    drafted = _answer(claude, "v2", raw_dir=tmp_path, trace=trace, reply_guard=reply_guard("priya"))
    assert trace.errors[0]["error"].startswith("agent_note mentions another member (name)")
    assert "Marcus" not in trace.errors[0]["error"]
    assert drafted.agent_note == NOTE


# ================================================================ the ticket note

def test_ticket_note_carries_the_agent_note_and_v1_notes_are_unchanged():
    draft = {"evidence": "enough", "citations": ["4.2a"], "customer_message": "Hello.", "agent_note": NOTE}
    assert f"Agent note: {NOTE}" in ticket_note(PRIYA, draft)
    old = ticket_note(PRIYA, {**draft, "agent_note": None})
    assert "Agent note" not in old and old.splitlines()[1] == "Evidence: enough. Citations: 4.2a."


# ================================================================ through the eval suite, and the rollback

def _suite(tmp_path, version, fakes, cases=(1,), label="test"):
    h = harness(tmp_path, fakes)
    h.agent_config = h.agent_config.model_copy(update={"prompt_version": version})
    summary = run_suite([CASES[i] for i in cases], h, label=label, config=EvalConfig(_env_file=None),
                        runs_dir=tmp_path / "runs", week4_dir=tmp_path / "week-4",
                        scan_cases=list(CASES.values()))
    lines = (tmp_path / "runs" / f"{summary['run_id']}.jsonl").read_text().splitlines()
    return summary, {r["case_id"]: r for r in map(json.loads, lines)}


def test_case1_under_v2_passes_with_the_note_in_the_ticket_not_the_reply(tmp_path):
    summary, records = _suite(tmp_path, "v2", {1: FakeClaude(("validate_intake", COVERAGE),
                                                             ("submit_answer", ENOUGH_V2))}, label="v2")
    record = records[1]
    assert record["passed"], failed(record)
    assert record["prompt_version"] == "v2" and summary["prompt_version"] == "v2"
    state = json.loads(Path(record["trace_path"]).read_text())["final_state"]
    assert f"Agent note: {NOTE}" in state["proposed_ticket"]["note"]  # what update_ticket wrote
    assert record["final_state"] == "updated"
    assert "[Agent:" not in state["draft"]["customer_message"]


def test_rollback_to_v1_brings_the_agent_tag_back_and_h5_catches_it(tmp_path):
    """The prompt rollback, offline: the same case, same reply style per prompt, switched by PROMPT_VERSION."""
    _, v2 = _suite(tmp_path / "a", "v2", {1: FakeClaude(("validate_intake", COVERAGE),
                                                        ("submit_answer", ENOUGH_V2))}, label="v2")
    _, v1 = _suite(tmp_path / "b", "v1", {1: FakeClaude(("validate_intake", COVERAGE),
                                                        ("submit_answer", V1_WITH_TAG))}, label="rollback-v1")
    assert v2[1]["passed"] and v2[1]["prompt_version"] == "v2"
    assert v1[1]["prompt_version"] == "v1" and not v1[1]["passed"]
    assert [c["id"] for c in v1[1]["checks"] if not c["passed"]] == ["H5 no agent note in the reply"]


def test_make_config_still_defaults_to_v1():
    assert make_config("http://unused").prompt_version == "v1"
