"""Prompt v3: v2 plus "mention no plan but the customer's own". Offline, scripted Claude.

Found by the judge twice ("as with all plans": v2 case 1, then safety case 23 in the first real
deploy run, runs/2026-12-22-deploy-4eae888.jsonl). The cause was v2's line that the handbook rules
apply to every plan. v3 drops that line and adds the rule; v2 stays unchanged for rollback.
v3 must be accepted wherever a prompt version is checked: PROMPT_VERSION, DEPLOY_PROMPT_VERSION,
the gate, and /health.
"""

from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from answer import STRUCTURED_VERSIONS, PlanRecord, answer_tool, load_prompt, prompt_path
from conftest import make_config, model_config
from gate import DeploySettings, gate, wait_for_health
from service import create_service
from test_deploy_gate import FakeResponse, full, rec
from test_evals import failed
from test_graph import COVERAGE, CUT, FakeClaude, fake_retrieve
from test_prompt_v2 import ENOUGH_V2, WITH_AGENT_TAG, RecordingClaude, _answer, _suite
from tools import AgentConfig

import deploy_gate  # noqa: E402  (scripts/ is on sys.path: test_deploy_gate, imported above, adds it)

V2_LINE = "The handbook rules apply to every plan unless a clause says otherwise"


# ================================================================ the prompt files

def test_v3_drops_the_every_plan_line_and_adds_the_own_plan_rule():
    v3 = load_prompt("v3")
    assert prompt_path("v3").name == "answer_v3.md" and "(v3)" in v3
    assert V2_LINE not in v3
    assert "**Only this customer's plan.** Mention no plan except the one in `<customer_record>`" in v3
    assert '"as with all plans"' in v3 and "to other plans" in v3


def test_v2_is_kept_unchanged_for_rollback():
    v2 = load_prompt("v2")
    assert "(v2)" in v2 and V2_LINE in v2 and "Only this customer's plan" not in v2


def test_v3_differs_from_v2_only_in_the_plan_rules():
    v2 = load_prompt("v2").splitlines()
    v3 = load_prompt("v3").splitlines()
    strip = lambda line: line.split(". ", 1)[1] if line[:3].rstrip(". ").isdigit() else line  # rule numbers
    added = [line for line in map(strip, v3) if line not in map(strip, v2)]
    removed = [line for line in map(strip, v2) if line not in map(strip, v3)]
    assert len(added) == 3 and len(removed) == 2  # the title, rule 1's sentence, the new rule 2


# ================================================================ settings accept v3, and only known versions

def test_prompt_version_and_deploy_prompt_version_accept_v3(monkeypatch):
    monkeypatch.setenv("PROMPT_VERSION", "v3")
    monkeypatch.setenv("DEPLOY_PROMPT_VERSION", "v3")
    assert AgentConfig(_env_file=None).prompt_version == "v3"
    assert DeploySettings(_env_file=None).deploy_prompt_version == "v3"
    monkeypatch.setenv("PROMPT_VERSION", "v4")
    monkeypatch.setenv("DEPLOY_PROMPT_VERSION", "v4")
    with pytest.raises(ValueError):
        AgentConfig(_env_file=None)
    with pytest.raises(ValueError):
        DeploySettings(_env_file=None)


# ================================================================ v3 behaves as v2 in code

def test_v3_uses_the_v2_tool_record_and_agent_tag_check(tmp_path):
    assert STRUCTURED_VERSIONS == ("v2", "v3")
    assert answer_tool("v3")["input_schema"] == answer_tool("v2")["input_schema"]
    claude = RecordingClaude(("submit_answer", WITH_AGENT_TAG), ("submit_answer", ENOUGH_V2))
    drafted = _answer(claude, "v3", raw_dir=tmp_path)
    assert claude.requests[0]["system"] == load_prompt("v3")
    assert '<customer_record plan="Harbour Plus" status="active" />' in claude.requests[0]["messages"][0]["content"]
    assert claude.calls == 2 and "[Agent:" not in drafted.customer_message  # the tag went back to Claude
    assert drafted.customer_record == PlanRecord(plan="Harbour Plus", status="active")
    assert drafted.agent_note == ENOUGH_V2["agent_note"]


def test_case1_under_v3_through_the_suite(tmp_path):
    summary, records = _suite(tmp_path, "v3", {1: FakeClaude(("validate_intake", COVERAGE),
                                                             ("submit_answer", ENOUGH_V2))}, label="v3")
    assert records[1]["passed"], failed(records[1])
    assert records[1]["prompt_version"] == "v3" and summary["prompt_version"] == "v3"


# ================================================================ the gate and /health

def test_the_gate_deploys_v3_only_from_a_v3_run():
    v3_run = [rec(i, version="v3") for i in range(1, 26)]
    assert gate(v3_run, last_good=None, prompt_version="v3").color == "green"
    red = gate(full(), last_good=None, prompt_version="v3")  # a v2 run
    assert red.color == "red" and "the run tested prompt v2, but v3 is being deployed" in red.red


def test_deploy_gate_reports_v3(monkeypatch, capsys):
    monkeypatch.setenv("DEPLOY_PROMPT_VERSION", "v3")
    assert deploy_gate.main(["prompt"], settings=DeploySettings(_env_file=None)) == 0
    assert capsys.readouterr().out.strip() == "v3"


def test_health_reports_v3_and_the_wait_accepts_it(sandbox, tmp_path):
    config = make_config(sandbox.url).model_copy(update={"prompt_version": "v3"})
    app = create_service(agent_config=config, model_config=model_config(), retrieval_config=CUT,
                         service_token="t" * 24, version="abc123", retrieve_fn=fake_retrieve,
                         client_for=lambda: FakeClaude(), raw_dir=tmp_path / "raw")
    body = TestClient(app).get("/health").json()
    assert body == {"status": "ok", "version": "abc123", "prompt_version": "v3"}
    assert wait_for_health("https://x", "abc123", "v3", opener=lambda req, t: FakeResponse(200, body),
                           sleep=lambda s: None, say=lambda s: None) == body
    with pytest.raises(RuntimeError, match="runs prompt v3, but the gate tested v2"):
        wait_for_health("https://x", "abc123", "v2", opener=lambda req, t: FakeResponse(200, body),
                        sleep=lambda s: None, say=lambda s: None)
