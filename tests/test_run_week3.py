"""Stage C: the run script, driven offline with scripted answers, a fake Claude and a fake search."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from conftest import TEST_TOKEN
from intake import Config
from test_graph import CUT, COVERAGE, ENOUGH, FakeClaude, fake_retrieve
from tools import AgentConfig

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_week3  # noqa: E402


def _run(case, answers, tmp_path, claude=None):
    replies = list(answers)
    shown: list[str] = []

    def ask(prompt):
        shown.append(prompt)
        if not replies:
            pytest.fail(f"the script asked more than expected: {prompt!r}")
        return replies.pop(0)

    return run_week3.run_case(
        case, ask=ask, say=shown.append, out_dir=tmp_path, reviewer="test reviewer",
        settings=AgentConfig(_env_file=None, ticket_token=TEST_TOKEN),
        model_config=Config(_env_file=None),
        client=claude or FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH)),
        retrieve_fn=fake_retrieve, retrieval_config=CUT,
    ), shown


def test_happy_case_writes_happy_path_json(tmp_path):
    (record, path), shown = _run("happy", ["approve"], tmp_path)
    assert path == tmp_path / "happy-path.json"
    assert all(record["checks"].values()), record["checks"]
    assert record["ticket_before"]["status"] == "new" and record["ticket_after"]["status"] == "reply_approved"
    assert [p["at_node"] for p in record["pauses"]] == ["approval"]
    assert any("4.2a" in line for line in shown)  # the reviewer saw the citation
    saved = json.loads(path.read_text())
    assert saved["result"]["approval_id"] == record["final_state"]["approval_id"]


def test_reject_case(tmp_path):
    (record, path), _ = _run("reject", ["reject", "wrong tone"], tmp_path)
    assert path.name == "reject-path.json" and all(record["checks"].values()), record["checks"]
    assert record["final_state"]["decision"]["reason"] == "wrong tone"


def test_failed_tool_case(tmp_path):
    (record, path), _ = _run("failed-tool", ["approve"], tmp_path)
    assert path.name == "failed-tool.json" and all(record["checks"].values()), record["checks"]
    assert record["result"]["ticket_update_attempts"] == 2 and record["result"]["ticket_writes"] == 0


def test_unknown_policy_case_giving_up(tmp_path):
    (record, path), _ = _run("unknown-policy", [""], tmp_path, FakeClaude(("validate_intake", COVERAGE)))
    assert path.name == "unknown-policy.json" and all(record["checks"].values()), record["checks"]
    assert record["result"]["status"] == "needs_policy"


def test_a_decision_that_does_not_match_the_case_fails_its_checks(tmp_path):
    (record, _), _ = _run("happy", ["reject", ""], tmp_path)
    assert not record["checks"]["ticket updated"]


def test_unclear_answers_are_asked_again(tmp_path):
    (record, _), shown = _run("happy", ["maybe", "a"], tmp_path)
    assert any("Please type" in line for line in shown) and record["result"]["status"] == "ticket_updated"


def test_the_trace_file_holds_no_token_and_can_be_redrawn(tmp_path):
    (record, path), _ = _run("happy", ["approve"], tmp_path)
    text = path.read_text()
    assert TEST_TOKEN not in text
    trace = record["trace"]
    assert [e["node"] for e in trace] == ["intake", "lookup", "search", "draft", "approval", "update"]
    for event, following in zip(trace, trace[1:]):
        assert event["next"] == following["node"]
    assert record["checkpoints"][0]["next"] == ["__start__"] and record["checkpoints"][-1]["next"] == []
