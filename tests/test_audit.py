"""Stage D: the audit log and the search timeout. Offline; audit lines go to a temporary file."""

from __future__ import annotations

import json
import time

import pytest

from audit import AuditLog, TokenInAuditLine, redact
from conftest import TEST_TOKEN, make_config, model_config
from test_graph import CUT, COVERAGE, ENOUGH, FOLLOWUP, FakeClaude, fake_retrieve, _approve, _run
from retrieval import RetrievalConfig
from tools import Approval, SearchOk, ToolError, Toolbox

QUERY = "Re: Can I see a specialist this month? I need to see a dermatologist next week."
NOTE = "Coverage question. Customer: Priya. Reply draft approved by a person."


def _lines(path):
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


# ------------------------------------------------------------------ redaction

def test_free_text_is_redacted_and_ids_are_kept():
    approval = Approval.new("T-1001", "tester")
    out = redact({"query": QUERY, "note": NOTE, "policy_number": "HM-20418", "ticket_id": "T-1001",
                  "status": "reply_approved", "approval": approval, "customer_id": "priya"})
    assert out["query"] == f"[redacted: {len(QUERY)} chars]" and out["note"] == f"[redacted: {len(NOTE)} chars]"
    assert out["approval"] == {"approval_id": approval.approval_id}
    assert (out["policy_number"], out["ticket_id"], out["status"], out["customer_id"]) == (
        "HM-20418", "T-1001", "reply_approved", "priya")


def test_a_line_with_a_token_is_refused_not_written(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl", secrets=lambda: ["secret-token-123"])
    with pytest.raises(TokenInAuditLine):
        log.write(run_id="r", tool="get_ticket", args={"ticket_id": "secret-token-123"}, latency_ms=1, outcome="ok")
    assert not (tmp_path / "a.jsonl").exists() and log.lines == []


# ------------------------------------------------------------ one line per call

def test_every_tool_call_writes_one_line(sandbox, audit_log):
    box = Toolbox(make_config(sandbox.url), retrieve_fn=fake_retrieve, retrieval_config=CUT)
    box.start_task("T-1001")
    box.lookup_customer("HM-20418", task_policy_number="HM-20418", task_customer_id="priya")
    box.search_policy(QUERY, customer_id="priya")
    box.update_ticket("T-1001", "reply_approved", NOTE, approval=None)
    box.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    box.get_ticket("T-1001")
    lines = _lines(audit_log)
    assert [(l["tool"], l["outcome"]) for l in lines] == [
        ("start_task", "ok"), ("lookup_customer", "ok"), ("search_policy", "ok"),
        ("update_ticket", "approval_required"), ("update_ticket", "ok"), ("get_ticket", "ok")]
    assert all(l["run_id"] == box.run_id and isinstance(l["latency_ms"], int) for l in lines)
    assert lines[2]["detail"]["passages"] == ["4.2a", "5.1"]
    assert lines[4]["detail"]["attempts"][0]["result"] == "HTTP 200"
    assert box.audit.lines == lines
    box.close()


def test_the_audit_file_holds_no_free_text_and_no_token(sandbox, tmp_path, audit_log):
    claude = FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH))
    graph, cfg = _run(sandbox, tmp_path, claude)
    _approve(graph, cfg)
    text = audit_log.read_text()
    state = graph.get_state(cfg).values
    assert "dermatologist" not in text and "Hi again" not in text            # the email and search question
    assert state["draft"]["customer_message"][:40] not in text                # the draft, inside the note
    assert TEST_TOKEN not in text
    assert {l["run_id"] for l in _lines(audit_log)} == {state["run_id"]}      # trace and audit share the id


def test_retry_attempts_are_in_the_line(sandbox, audit_log):
    sandbox.faults.status = 503
    box = Toolbox(make_config(sandbox.url))
    box.start_task("T-1001")
    box.update_ticket("T-1001", "reply_approved", NOTE, approval=Approval.new("T-1001", "tester"))
    line = _lines(audit_log)[-1]
    assert line["outcome"] == "sandbox_unavailable"
    assert [a["result"] for a in line["detail"]["attempts"]] == ["HTTP 503", "HTTP 503"]
    assert line["detail"]["attempts"][0]["then"] == "retry once"
    box.close()


def test_an_invalid_input_message_is_not_logged(audit_log):
    box = Toolbox(make_config("http://unused"), retrieve_fn=fake_retrieve, retrieval_config=CUT)
    box.search_policy("x" * 5000, customer_id="priya")
    line = _lines(audit_log)[-1]
    assert line["outcome"] == "invalid_input" and "xxxx" not in json.dumps(line)


# --------------------------------------------------------------- search timeout

def _slow_unless_keyword(calls):
    def retrieve(query, customer_id, k=5, mode="hybrid_rerank"):
        calls.append(mode)
        if mode != "keyword":
            time.sleep(1.0)
        return fake_retrieve(query, customer_id, k=k, mode=mode)
    return retrieve


BOTH_CUTOFFS = RetrievalConfig(_env_file=None, min_score_rerank=0.0002, min_score_keyword=0.5)


def test_a_slow_search_falls_back_to_keyword_and_is_recorded(audit_log):
    calls = []
    config = make_config("http://unused").model_copy(update={"search_timeout_seconds": 0.1})
    box = Toolbox(config, retrieve_fn=_slow_unless_keyword(calls), retrieval_config=BOTH_CUTOFFS)
    result = box.search_policy(QUERY, customer_id="priya")
    assert isinstance(result, SearchOk) and result.mode == "keyword"
    assert result.fallback == {"reason": "timeout", "from_mode": "hybrid_rerank", "to_mode": "keyword",
                               "after_seconds": 0.1}
    assert calls == ["hybrid_rerank", "keyword"]
    line = _lines(audit_log)[-1]
    assert line["outcome"] == "ok" and line["detail"]["fallback"]["reason"] == "timeout"
    assert line["detail"]["mode"] == "keyword"


def test_no_keyword_cutoff_means_a_named_error_not_a_guess(audit_log):
    config = make_config("http://unused").model_copy(update={"search_timeout_seconds": 0.1})
    # A rerank cut-off and explicitly no keyword cut-off, whatever .env or the environment say.
    rerank_only = RetrievalConfig(_env_file=None, min_score_rerank=0.0002, min_score_keyword=None)
    box = Toolbox(config, retrieve_fn=_slow_unless_keyword([]), retrieval_config=rerank_only)
    result = box.search_policy(QUERY, customer_id="priya")
    assert isinstance(result, ToolError) and result.error == "search_failed" and "timed out" in result.message


def test_a_fast_search_does_not_fall_back(audit_log):
    calls = []
    box = Toolbox(make_config("http://unused"), retrieve_fn=lambda *a, **k: (calls.append(k["mode"]),
                  fake_retrieve(*a, **k))[1], retrieval_config=CUT)
    result = box.search_policy(QUERY, customer_id="priya")
    assert result.fallback is None and calls == ["hybrid_rerank"]


def test_the_graph_records_the_fallback_in_the_trace(sandbox, tmp_path):
    config = make_config(sandbox.url).model_copy(update={"search_timeout_seconds": 0.1})
    from graph import build_graph, new_task, thread
    tools = Toolbox(config, retrieve_fn=_slow_unless_keyword([]), retrieval_config=BOTH_CUTOFFS)
    scope = tools.start_task("T-1001")
    graph = build_graph(tools, model_config=model_config(),
                        client=FakeClaude(("validate_intake", COVERAGE), ("submit_answer", ENOUGH)),
                        raw_dir=tmp_path)
    state = new_task(FOLLOWUP, scope)
    graph.invoke(state, thread(state["run_id"]))
    final = graph.get_state(thread(state["run_id"])).values
    search = next(e for e in final["trace"] if e["node"] == "search")
    assert search["mode"] == "keyword" and search["fallback"]["reason"] == "timeout"
    assert "keyword fallback" in search["outcome"] and final["search"]["fallback"]["to_mode"] == "keyword"


def test_timeouts_and_budget_are_in_config():
    from tools import AgentConfig
    settings = AgentConfig(_env_file=None)
    assert (settings.sandbox_timeout_seconds, settings.search_timeout_seconds, settings.step_budget) == (5.0, 30.0, 8)
