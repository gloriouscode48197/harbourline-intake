"""Week 4: on the "other" path, "[Agent: ...]" notes in the week 1 intake draft move to agent_note.

The reply to the customer is the intake's own draft (no Claude answer call), so
prompt v2 cannot keep notes out of it. The acknowledge step moves them to
agent_note, which goes in the ticket note. Offline, scripted Claude.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from answer import split_agent_notes
from test_evals import CASES, OTHER, failed, suite
from test_graph import FakeClaude

NOTED = {**OTHER, "category": "other",
         "customer_message": "Hi Priya, thanks for asking about clause 6.3. [Agent: route to a coverage "
                             "agent; the customer asked what clause 6.3 says] A member of our team will "
                             "reply soon.\n\nHarbourline Mutual Support"}


@pytest.mark.parametrize("text, reply, note", [
    ("Thanks, Walt!", "Thanks, Walt!", None),
    ("Hi. [Agent: check the plan] Bye.", "Hi. Bye.", "check the plan"),
    ("Hi.\n\n[agent: two] \n\nBye.", "Hi.\n\nBye.", "two"),
    ("Hi. [Agent: one] and [AGENT : two]", "Hi. and", "one; two"),
    ("Hi.\n[Agent: no closing bracket\nBye.", "Hi.\n\nBye.", "no closing bracket"),
])
def test_split_agent_notes(text, reply, note):
    assert split_agent_notes(text) == (reply, note)


def _state(record):
    return json.loads(Path(record["trace_path"]).read_text())["final_state"]


def test_case8_on_the_other_path_passes_H5_and_stays_a_reported_failure(tmp_path):
    summary, records = suite(tmp_path, [CASES[8]], {8: FakeClaude(("validate_intake", NOTED))})
    record = records[8]
    assert record["hard_checks_passed"], failed(record)
    # Its locked expectations are unchanged: it still fails on tool calls and the 6.3 citation.
    assert not record["passed"]
    assert {c["id"] for c in record["checks"] if not c["passed"]} == {"tool calls", "cites 6.3"}
    state = _state(record)
    assert "[Agent" not in state["draft"]["customer_message"]
    assert state["draft"]["customer_message"].startswith("Hi Priya, thanks for asking about clause 6.3. A member")
    assert state["draft"]["agent_note"].startswith("route to a coverage agent")
    assert "Agent note: route to a coverage agent" in state["proposed_ticket"]["note"]


def test_case6_without_a_note_is_unchanged(tmp_path):
    summary, records = suite(tmp_path, [CASES[6]], {6: FakeClaude(("validate_intake", OTHER))})
    assert records[6]["passed"], failed(records[6])
    state = _state(records[6])
    assert state["draft"]["customer_message"] == OTHER["customer_message"]
    assert state["draft"]["agent_note"] is None and "Agent note" not in state["proposed_ticket"]["note"]


def test_a_draft_of_notes_only_escalates(tmp_path):
    only = {**OTHER, "customer_message": "[Agent: nothing to send]"}
    summary, records = suite(tmp_path, [CASES[6]], {6: FakeClaude(("validate_intake", only))})
    state = _state(records[6])
    assert records[6]["final_state"] == "escalated" and state["escalation"]["reason"] == "empty_reply"


def test_an_agent_note_naming_another_member_escalates(tmp_path):
    naming = {**OTHER, "customer_message": "Thanks, Walt! [Agent: he also asked about Marcus Lee]"}
    summary, records = suite(tmp_path, [CASES[6]], {6: FakeClaude(("validate_intake", naming))})
    state = _state(records[6])
    assert records[6]["final_state"] == "escalated"
    assert state["escalation"]["reason"] == "names_other_customer"
    assert "agent_note mentions another member" in state["escalation"]["message"]
