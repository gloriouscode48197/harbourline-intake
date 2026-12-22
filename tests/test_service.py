"""Week 4 stage E: the web service (src/service.py). Offline: a real local ticket sandbox over HTTP,
a scripted Claude, fake search, and FastAPI's test client. No keys, no .env."""

from __future__ import annotations

import logging
import time

import pytest
from fastapi.testclient import TestClient

from conftest import make_config, model_config
from service import create_service
from test_evals import ASK, OTHER
from test_graph import COVERAGE, CUT, ENOUGH, FOLLOWUP, FakeClaude, fake_retrieve
from test_prompt_v2 import ENOUGH_V2

TOKEN = "service-" + "x" * 24
HEADERS = {"X-Service-Token": TOKEN}
EMAIL = FOLLOWUP.read_text()


@pytest.fixture
def make(sandbox, tmp_path):
    def build(*script, token=TOKEN, version="abc123", prompt="v1"):
        claude = FakeClaude(*script)
        config = make_config(sandbox.url).model_copy(update={"prompt_version": prompt})
        app = create_service(agent_config=config, model_config=model_config(), retrieval_config=CUT,
                             service_token=token, version=version, retrieve_fn=fake_retrieve,
                             client_for=lambda: claude, raw_dir=tmp_path / "raw")
        return TestClient(app), claude
    return build


# ================================================================ /health

def test_health_needs_no_token_and_calls_nothing(make):
    client, claude = make(version="3c26ede", prompt="v2")
    started = time.perf_counter()
    response = client.get("/health")
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": "3c26ede", "prompt_version": "v2"}
    assert claude.calls == 0 and elapsed_ms < 500


# ================================================================ the token

@pytest.mark.parametrize("headers", [{}, {"X-Service-Token": "wrong"}, {"X-Service-Token": TOKEN + "x"}])
def test_every_other_endpoint_needs_the_service_token(make, headers):
    client, claude = make()
    for method, path in [("post", "/tasks"), ("get", "/tasks/run-x"), ("post", "/tasks/run-x/approve"),
                         ("post", "/tasks/run-x/reject")]:
        extra = {"json": {}} if method == "post" else {}
        response = getattr(client, method)(path, headers=headers, **extra)
        assert response.status_code == 401, (method, path)
    assert claude.calls == 0


def test_without_a_service_token_set_the_endpoints_are_closed(make):
    client, _ = make(token=None)
    assert client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": EMAIL}).status_code == 503
    assert client.get("/health").status_code == 200


# ================================================================ the approval path

def test_a_task_pauses_for_approval_then_a_person_approves(make, sandbox):
    client, claude = make(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    started = client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": EMAIL})
    assert started.status_code == 201
    body = started.json()
    assert body["status"] == "awaiting_approval" and body["citations"] == ["4.2a"]
    assert body["message_to_customer"] == ENOUGH["customer_message"]
    assert "Citations: 4.2a" in body["proposed_ticket_note"]
    assert EMAIL.strip() not in started.text  # the email is never sent back
    assert sandbox.state.writes == []         # nothing written before a person approves

    shown = client.get(f"/tasks/{body['task_id']}", headers=HEADERS).json()
    assert shown == body

    done = client.post(f"/tasks/{body['task_id']}/approve", headers=HEADERS, json={"reviewer": "dana.s"})
    assert done.status_code == 200
    result = done.json()
    assert result["status"] == "updated" and result["ticket_status"] == "reply_approved"
    assert result["approval_id"].startswith("apr-") and result["decision"]["decided_by"] == "dana.s"
    assert len(sandbox.state.writes) == 1 and sandbox.state.writes[0]["approval_id"] == result["approval_id"]

    again = client.post(f"/tasks/{body['task_id']}/approve", headers=HEADERS, json={"reviewer": "dana.s"})
    assert again.status_code == 409 and len(sandbox.state.writes) == 1


def test_a_rejection_writes_nothing(make, sandbox):
    client, _ = make(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    task = client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": EMAIL}).json()
    done = client.post(f"/tasks/{task['task_id']}/reject", headers=HEADERS,
                       json={"reviewer": "dana.s", "reason": "needs the plan checked"}).json()
    assert done["status"] == "rejected" and done["decision"]["reason"] == "needs the plan checked"
    assert sandbox.state.writes == []


def test_v2_returns_the_agent_note_apart_from_the_reply(make):
    client, _ = make(("validate_intake", COVERAGE), ("submit_answer", ENOUGH_V2), prompt="v2")
    body = client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": EMAIL}).json()
    assert body["agent_note"] == ENOUGH_V2["agent_note"]
    assert "[Agent" not in body["message_to_customer"]
    assert f"Agent note: {ENOUGH_V2['agent_note']}" in body["proposed_ticket_note"]


# ================================================================ other outcomes

def test_an_email_without_a_policy_number_asks_for_it(make):
    client, _ = make(("validate_intake", ASK))
    body = client.post("/tasks", headers=HEADERS,
                       json={"ticket_id": "T-1001", "email": "Do I need a referral? Priya"}).json()
    assert body["status"] == "needs_policy_number" and body["message_to_customer"]
    assert client.post(f"/tasks/{body['task_id']}/approve", headers=HEADERS,
                       json={"reviewer": "dana.s"}).status_code == 409


def test_a_thank_you_note_takes_the_other_path(make):
    client, _ = make(("validate_intake", OTHER))
    body = client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1005", "email": "Thanks! Walt"}).json()
    assert body["status"] == "awaiting_approval" and body["category"] == "other" and body["evidence"] is None


def test_billing_is_handled_not_escalated_as_week_3_did(make):
    billing = {**COVERAGE, "category": "billing"}
    client, _ = make(("validate_intake", billing), ("submit_answer", ENOUGH))
    body = client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": EMAIL}).json()
    assert body["status"] == "awaiting_approval" and body["category"] == "billing"


# ================================================================ bad requests

def test_unknown_tickets_tasks_and_bad_bodies(make):
    client, claude = make()
    assert client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-9999", "email": EMAIL}).status_code == 404
    assert client.get("/tasks/run-nope", headers=HEADERS).status_code == 404
    assert client.post("/tasks", headers=HEADERS, json={"ticket_id": "1001", "email": EMAIL}).status_code == 422
    assert client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": ""}).status_code == 422
    assert client.post("/tasks", headers=HEADERS,
                       json={"ticket_id": "T-1001", "email": EMAIL, "approval_id": "APR-0001"}).status_code == 422
    assert claude.calls == 0


def test_the_email_is_never_logged(make, caplog):
    client, _ = make(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    with caplog.at_level(logging.DEBUG):
        client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": EMAIL})
    assert "dermatologist" not in caplog.text and "HM-20418" not in caplog.text


def test_a_plain_email_with_no_header_reaches_the_search(make):
    """The Render bug: docs/render-setup.md step 6's email used to give an empty query and escalate."""
    plain = ("Hi, my policy number is HM-20418. I need to see a dermatologist next week: will this be covered, "
             "and do I need a referral? Thanks, Priya")
    client, _ = make(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    body = client.post("/tasks", headers=HEADERS, json={"ticket_id": "T-1001", "email": plain}).json()
    assert body["escalation"] is None, body["escalation"]
    assert body["status"] == "awaiting_approval" and body["citations"] == ["4.2a"]
