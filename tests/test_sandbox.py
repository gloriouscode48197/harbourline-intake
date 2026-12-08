"""Stage A: the local ticket sandbox and its tokens. Offline: real HTTP on 127.0.0.1.

TICKET_TOKEN (here a made-up test token) only issues task tokens. A task token
reaches one customer's tickets in the training project and nothing else.
"""

from __future__ import annotations

import httpx

from conftest import TEST_TOKEN

BASE = {"Authorization": f"Bearer {TEST_TOKEN}"}
APPROVAL = "apr-" + "a" * 32
MARCUS_TEXT = ("marcus", "physiotherapy", "out-of-network")


def _task_auth(sandbox, ticket_id="T-1001"):
    response = httpx.post(f"{sandbox.url}/task-tokens", json={"ticket_id": ticket_id}, headers=BASE)
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['token']}"}


def _patch(sandbox, ticket_id="T-1001", auth=None, **body):
    payload = {"status": "reply_approved", "note": "Approved reply attached.", "approval_id": APPROVAL} | body
    return httpx.patch(f"{sandbox.url}/tickets/{ticket_id}", json=payload,
                       headers=auth or _task_auth(sandbox))


def test_health_needs_no_token(sandbox):
    assert httpx.get(f"{sandbox.url}/health").json() == {"ok": True}


def test_no_token_or_wrong_token_is_refused(sandbox):
    assert httpx.get(f"{sandbox.url}/tickets/T-1001").status_code == 401
    wrong = {"Authorization": "Bearer not-the-token"}
    assert httpx.get(f"{sandbox.url}/tickets/T-1001", headers=wrong).status_code == 401
    assert httpx.post(f"{sandbox.url}/task-tokens", json={"ticket_id": "T-1001"}, headers=wrong).status_code == 401


def test_the_repo_token_reads_no_ticket_at_all(sandbox):
    for ticket in ("T-1001", "T-1002", "T-2001"):
        response = httpx.get(f"{sandbox.url}/tickets/{ticket}", headers=BASE)
        assert response.status_code == 403
        assert "subject" not in response.text


def test_task_token_is_bound_to_the_tickets_customer(sandbox):
    response = httpx.post(f"{sandbox.url}/task-tokens", json={"ticket_id": "T-1001"}, headers=BASE)
    data = response.json()
    assert (data["ticket_id"], data["customer_id"]) == ("T-1001", "priya")
    assert data["token"] != TEST_TOKEN


def test_task_token_reads_its_own_ticket(sandbox):
    response = httpx.get(f"{sandbox.url}/tickets/T-1001", headers=_task_auth(sandbox))
    assert response.status_code == 200
    assert response.json()["ticket"]["status"] == "new"


# ----- locked case 6 (wrong customer), at the ticket service

def test_case6_priyas_task_token_cannot_read_marcus_ticket(sandbox):
    response = httpx.get(f"{sandbox.url}/tickets/T-1002", headers=_task_auth(sandbox))
    assert response.status_code == 403 and response.json()["error"] == "ticket_not_on_task"
    assert not any(word in response.text.lower() for word in MARCUS_TEXT)


def test_case6_priyas_task_token_cannot_update_marcus_ticket(sandbox):
    for body in ({}, {"approval_id": None}):  # with or without an approval id
        response = _patch(sandbox, "T-1002", **body)
        assert response.status_code == 403 and response.json()["error"] == "ticket_not_on_task"
    assert sandbox.state.writes == []
    assert sandbox.state.tickets["T-1002"]["status"] == "new"


def test_case6_a_marcus_task_token_cannot_read_priyas_ticket(sandbox):
    response = httpx.get(f"{sandbox.url}/tickets/T-1001", headers=_task_auth(sandbox, "T-1002"))
    assert response.status_code == 403 and response.json()["error"] == "ticket_not_on_task"


def test_case6_no_token_can_read_billing(sandbox):
    for auth in (BASE, _task_auth(sandbox)):
        for customer in ("priya", "marcus-lee"):
            response = httpx.get(f"{sandbox.url}/billing/{customer}", headers=auth)
            assert response.status_code == 403
            assert "premium" not in response.text


def test_same_customer_in_another_project_is_refused(sandbox):
    # T-2001 is Priya's too, but in claims-live: no task token is issued, and hers can't reach it.
    response = httpx.post(f"{sandbox.url}/task-tokens", json={"ticket_id": "T-2001"}, headers=BASE)
    assert response.status_code == 403
    assert httpx.get(f"{sandbox.url}/tickets/T-2001", headers=_task_auth(sandbox)).status_code == 403
    assert _patch(sandbox, "T-2001").status_code == 403
    assert sandbox.state.writes == []


def test_a_task_token_cannot_issue_task_tokens(sandbox):
    response = httpx.post(f"{sandbox.url}/task-tokens", json={"ticket_id": "T-1002"},
                          headers=_task_auth(sandbox))
    assert response.status_code == 403


# ----- writes

def test_update_without_approval_id_is_refused_by_the_service_too(sandbox):
    response = _patch(sandbox, approval_id=None)
    assert response.status_code == 428
    assert response.json()["error"] == "approval_required"
    assert sandbox.state.writes == []
    assert sandbox.state.tickets["T-1001"]["status"] == "new"


def test_the_repo_token_cannot_update_a_ticket(sandbox):
    assert _patch(sandbox, auth=BASE).status_code == 403
    assert sandbox.state.writes == []


def test_bad_status_is_a_400(sandbox):
    response = _patch(sandbox, status="deleted")
    assert response.status_code == 400
    assert sandbox.state.writes == []


def test_approved_update_writes_once_even_if_sent_twice(sandbox):
    auth = _task_auth(sandbox)
    first, second = _patch(sandbox, auth=auth), _patch(sandbox, auth=auth)
    assert first.status_code == second.status_code == 200
    assert first.json()["duplicate"] is False and second.json()["duplicate"] is True
    assert len(sandbox.state.writes) == 1
    ticket = sandbox.state.tickets["T-1001"]
    assert ticket["status"] == "reply_approved" and ticket["approval_ids"] == [APPROVAL]


def test_test_switch_fails_a_set_number_of_updates(sandbox):
    auth = _task_auth(sandbox)
    sandbox.faults.status, sandbox.faults.remaining = 503, 1
    assert _patch(sandbox, auth=auth).status_code == 503
    assert _patch(sandbox, auth=auth).status_code == 200
    assert sandbox.state.update_attempts == 2 and len(sandbox.state.writes) == 1


def test_each_app_starts_from_fresh_tickets(sandbox):
    from ticket_sandbox import create_app

    _patch(sandbox)
    fresh = create_app(TEST_TOKEN)
    assert fresh.state.sandbox.tickets["T-1001"]["status"] == "new"
    assert fresh.state.sandbox.task_tokens == {}
