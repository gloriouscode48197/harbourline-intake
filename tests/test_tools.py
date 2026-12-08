"""Stage A: the three week 3 tools and their named errors. Offline: no Claude, no OpenAI."""

from __future__ import annotations

import json
import socket

import pytest

from conftest import TEST_TOKEN, make_config
from retrieval import Hit, MissingKeyError, RetrievalConfig, RetrievalResult
from tools import Approval, LookupOk, SearchOk, TaskScope, Ticket, TicketOk, ToolError, Toolbox

PRIYA = "HM-20418"
MARCUS = "HM-48213-77"
MARCUS_FIELDS = ("Marcus", "marcus-lee", MARCUS, "48213")
NOTE = "Approved reply attached (cites 4.2a)."


# ----------------------------------------------------------- lookup_customer

def test_lookup_returns_priya():
    result = Toolbox(make_config("http://unused")).lookup_customer(PRIYA, task_policy_number=PRIYA)
    assert isinstance(result, LookupOk)
    assert (result.customer.customer_id, result.customer.plan, result.customer.status) == (
        "priya", "Harbour Plus", "active")


def test_unknown_policy_is_a_named_error_not_a_close_match():
    box = Toolbox(make_config("http://unused"))
    for number in ("HM-99999", "HM-20419"):  # HM-20419 is one digit from Priya's
        result = box.lookup_customer(number, task_policy_number=number)
        assert isinstance(result, ToolError) and result.error == "unknown_policy"
        assert "Harbour Plus" not in result.model_dump_json()


# ----- locked case 6 (wrong customer): lookup, and Marcus's ticket T-1002 on Priya's task

def test_case6_lookup_refuses_a_policy_that_is_not_on_this_task(monkeypatch):
    box = Toolbox(make_config("http://unused"))
    monkeypatch.setattr(type(box.customers_path), "read_text",
                        lambda *a, **k: pytest.fail("the customers file must not be read"))
    result = box.lookup_customer(MARCUS, task_policy_number=PRIYA)
    assert isinstance(result, ToolError) and result.error == "policy_not_on_task"
    dumped = result.model_dump_json()
    assert not any(field in dumped for field in MARCUS_FIELDS)


def test_case6_lookup_refuses_another_customers_number_even_when_it_is_the_tasks_number():
    # Marcus's number written in an email on Priya's ticket: the task's customer is priya.
    result = Toolbox(make_config("http://unused")).lookup_customer(
        MARCUS, task_policy_number=MARCUS, task_customer_id="priya")
    assert isinstance(result, ToolError) and result.error == "policy_not_on_task"
    assert not any(field in result.model_dump_json() for field in MARCUS_FIELDS)


def test_case6_update_ticket_refuses_marcus_ticket_before_any_request(sandbox, toolbox):
    result = toolbox.update_ticket("T-1002", "reply_approved", NOTE, approval=Approval.new("T-1002", "tester"))
    assert isinstance(result, ToolError) and result.error == "ticket_not_on_task"
    assert result.attempts == 0 and sandbox.state.update_attempts == 0
    assert sandbox.state.writes == []


def test_case6_get_ticket_refuses_marcus_ticket(sandbox, toolbox):
    result = toolbox.get_ticket("T-1002")
    assert isinstance(result, ToolError) and result.error == "ticket_not_on_task"
    assert not any(field in result.model_dump_json() for field in MARCUS_FIELDS)


def test_case6_the_service_refuses_too_if_the_tool_check_is_bypassed(sandbox, toolbox):
    # Pretend the tool-side check was wrong: the task token itself still can't reach Marcus.
    toolbox.task = TaskScope(ticket_id="T-1002", customer_id="priya", expires_at="later")
    update = toolbox.update_ticket("T-1002", "reply_approved", NOTE, approval=Approval.new("T-1002", "tester"))
    assert isinstance(update, ToolError) and update.error == "ticket_not_on_task" and update.attempts == 1
    read = toolbox.get_ticket("T-1002")
    assert isinstance(read, ToolError) and read.error == "ticket_not_on_task"
    assert sandbox.state.writes == []
    assert not any(field in update.model_dump_json() + read.model_dump_json() for field in MARCUS_FIELDS)


def test_start_task_scopes_the_tools_to_the_tickets_customer(toolbox):
    assert (toolbox.task.ticket_id, toolbox.task.customer_id) == ("T-1001", "priya")
    ticket = toolbox.get_ticket("T-1001")
    assert isinstance(ticket, Ticket) and ticket.status == "new"


def test_tools_need_a_started_task(sandbox):
    box = Toolbox(make_config(sandbox.url))
    result = box.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    assert isinstance(result, ToolError) and result.error == "task_not_started"
    assert sandbox.state.update_attempts == 0
    box.close()


def test_lookup_checks_the_input_first():
    result = Toolbox(make_config("http://unused")).lookup_customer("20418", task_policy_number="20418")
    assert isinstance(result, ToolError) and result.error == "invalid_input"


# ------------------------------------------------------------- search_policy

CUT = RetrievalConfig(_env_file=None, min_score_rerank=0.0002)


def _hit(rank, chunk_id, score, superseded_by=None):
    note = "/" in chunk_id
    return Hit(rank=rank, chunk_id=chunk_id, clause_id=None if note else chunk_id,
               customer_id=chunk_id.split("/")[0] if note else "shared", title=None if note else "Specialist visits",
               superseded_by=superseded_by, score=score, scores={"rerank": score}, text=f"text of {chunk_id}")


def _fake_retrieve(hits, calls):
    def fake(query, customer_id, k=5, mode="hybrid_rerank"):
        calls.append((query, customer_id, mode))
        return RetrievalResult(query=query, customer_id=customer_id, mode=mode, k=k, hits=hits,
                               dropped_superseded=[], old_rule_requested=False,
                               chunks_searched=20, chunks_excluded=2)
    return fake


def test_search_returns_handbook_passages_that_clear_the_cutoff():
    calls = []
    hits = [_hit(1, "4.2a", 0.9), _hit(2, "priya/note-2", 0.5), _hit(3, "5.1", 0.0001)]
    box = Toolbox(make_config("http://unused"), retrieve_fn=_fake_retrieve(hits, calls), retrieval_config=CUT)
    result = box.search_policy("Is a dermatologist covered?", customer_id="priya")
    assert isinstance(result, SearchOk) and result.evidence == "found"
    assert [p.chunk_id for p in result.passages] == ["4.2a"]  # notes and weak clauses are not evidence
    assert calls == [("Is a dermatologist covered?", "priya", "hybrid_rerank")]
    assert result.result.chunk_ids == ["4.2a", "priya/note-2", "5.1"]


def test_search_says_missing_when_nothing_clears_the_cutoff():
    box = Toolbox(make_config("http://unused"), retrieve_fn=_fake_retrieve([_hit(1, "6.2", 0.00001)], []),
                  retrieval_config=CUT)
    result = box.search_policy("Do you cover pet insurance?", customer_id="priya")
    assert isinstance(result, SearchOk) and result.evidence == "missing" and result.passages == []


def test_search_failure_is_returned_not_raised():
    def broken(*args, **kwargs):
        raise MissingKeyError("OPENAI_API_KEY is not set")
    box = Toolbox(make_config("http://unused"), retrieve_fn=broken, retrieval_config=CUT)
    result = box.search_policy("Is a dermatologist covered?", customer_id="priya")
    assert isinstance(result, ToolError) and result.error == "search_failed"
    assert "MissingKeyError" in result.message


def test_search_checks_the_input_first():
    box = Toolbox(make_config("http://unused"), retrieve_fn=_fake_retrieve([], []), retrieval_config=CUT)
    result = box.search_policy("", customer_id="priya")
    assert isinstance(result, ToolError) and result.error == "invalid_input"


# ------------------------------------------------------------- update_ticket

def test_no_approval_means_approval_required_and_no_request(sandbox, toolbox):
    for approval in (None, {}, {"approval_id": ""}):
        result = toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=approval)
        assert isinstance(result, ToolError) and result.error == "approval_required"
        assert result.attempts == 0
    assert sandbox.state.update_attempts == 0 and sandbox.state.writes == []
    assert sandbox.state.tickets["T-1001"]["status"] == "new"


def test_approval_for_another_ticket_is_refused(sandbox, toolbox):
    result = toolbox.update_ticket("T-1001", "reply_approved", NOTE,
                                   approval=Approval.new("T-1002", decided_by="tester"))
    assert isinstance(result, ToolError) and result.error == "approval_mismatch"
    assert sandbox.state.update_attempts == 0


def test_approved_update_writes_once(sandbox, toolbox):
    approval = Approval.new("T-1001", decided_by="tester")
    result = toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=approval)
    assert isinstance(result, TicketOk) and result.attempts == 1
    assert result.ticket.status == "reply_approved" and result.ticket.approval_ids == [approval.approval_id]
    assert len(sandbox.state.writes) == 1


def test_one_503_is_retried_once(sandbox, toolbox):
    sandbox.faults.status, sandbox.faults.remaining = 503, 1
    result = toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    assert isinstance(result, TicketOk) and result.attempts == 2
    assert len(sandbox.state.writes) == 1


def test_503_twice_stops_after_exactly_one_retry(sandbox, toolbox):
    sandbox.faults.status = 503
    result = toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    assert isinstance(result, ToolError) and result.error == "sandbox_unavailable"
    assert result.attempts == 2 and sandbox.state.update_attempts == 2
    assert sandbox.state.writes == [] and sandbox.state.tickets["T-1001"]["status"] == "new"


def test_400_is_never_retried(sandbox, toolbox):
    sandbox.faults.status = 400
    result = toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    assert isinstance(result, ToolError) and result.error == "bad_request"
    assert result.attempts == 1 and sandbox.state.update_attempts == 1


def test_timeout_is_returned_and_not_retried(sandbox):
    sandbox.faults.delay_seconds = 0.5
    box = Toolbox(make_config(sandbox.url, timeout=0.1))
    assert isinstance(box.start_task("T-1001"), TaskScope)  # the test switch only slows updates
    result = box.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    assert isinstance(result, ToolError) and result.error == "timeout" and result.attempts == 1
    box.close()


def test_missing_token_is_a_named_error(sandbox):
    box = Toolbox(make_config(sandbox.url, token=None))
    started = box.start_task("T-1001")
    assert isinstance(started, ToolError) and started.error == "unauthorized"
    result = box.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    assert isinstance(result, ToolError) and result.error == "task_not_started"
    assert sandbox.state.update_attempts == 0


def test_unreachable_service_is_a_named_error():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]  # closed again before the request: nothing listens here
    box = Toolbox(make_config(f"http://127.0.0.1:{port}"))
    result = box.start_task("T-1001")
    assert isinstance(result, ToolError) and result.error == "sandbox_unreachable"


def test_tool_cannot_start_a_task_in_another_project(sandbox):
    box = Toolbox(make_config(sandbox.url))
    result = box.start_task("T-2001")
    assert isinstance(result, ToolError) and result.error == "forbidden"
    box.close()


def test_the_token_never_appears_in_a_result(sandbox, toolbox):
    sandbox.faults.status = 503
    outputs = [
        toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester")),
        toolbox.update_ticket("T-2001", "reply_approved", NOTE, approval=Approval.new("T-2001", "tester")),
        toolbox.get_ticket("T-2001"),
        toolbox.get_ticket("T-1001"),
        toolbox.update_ticket("T-1001", "reply_approved", NOTE, approval=None),
        toolbox.task,
    ]
    task_token = toolbox._task_token.get_secret_value()
    for output in outputs:
        dumped = output.model_dump_json()
        assert TEST_TOKEN not in dumped and task_token not in dumped
    assert TEST_TOKEN not in json.dumps(repr(toolbox.config))
    assert task_token not in repr(toolbox._task_token)
