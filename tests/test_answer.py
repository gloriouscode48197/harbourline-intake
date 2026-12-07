"""Stage D: evidence states and citation rules. Offline: a fake Claude, hand-built search results."""

from __future__ import annotations

import pytest
from anthropic.types import Message
from pydantic import ValidationError

from answer import MISSING_MESSAGE, STALE_MESSAGE, Answer, AnswerTrace, CitedChunk, answer, get_customer_record
from intake import Config
from retrieval import DroppedChunk, Hit, RetrievalConfig, RetrievalResult

CUT = 0.0002
CLAUSES = {
    "4.2a": ("Specialist visits", "Visits to in-network specialists are covered with a referral."),
    "5.1": ("Getting a referral", "A member gets a referral by asking their primary care doctor."),
    "5.2": ("How long a referral lasts", "A referral is valid for 6 months."),
    "5.3": ("Referral expiry", "A referral expires 90 days after it is issued."),
    "6.2": ("Claim processing time", "Harbourline decides most claims within 30 days."),
    "1.1": ("Plans we offer", "Harbourline offers Essential and Plus plans."),
}


def _hit(rank, chunk_id, score):
    if "/" in chunk_id:
        return Hit(rank=rank, chunk_id=chunk_id, clause_id=None, customer_id=chunk_id.split("/")[0],
                   title=None, superseded_by=None, score=score, scores={"rerank": score},
                   text="2026-11-20: Referral received from her primary care doctor.")
    title, text = CLAUSES[chunk_id]
    return Hit(rank=rank, chunk_id=chunk_id, clause_id=chunk_id, customer_id="shared", title=title,
               superseded_by=None, score=score, scores={"rerank": score}, text=text)


def _result(hits, dropped=()):
    return RetrievalResult(
        query="q", customer_id="priya", mode="hybrid_rerank", k=5,
        hits=[_hit(i, cid, s) for i, (cid, s) in enumerate(hits, start=1)],
        dropped_superseded=[DroppedChunk(chunk_id=cid, superseded_by=new, rank=r, score=s, scores={"rerank": s})
                            for cid, new, r, s in dropped],
        old_rule_requested=False, chunks_searched=20, chunks_excluded=2,
    )


def _message(n, tool_input):
    return Message.model_validate({
        "id": f"msg_{n:02d}", "type": "message", "role": "assistant", "model": "claude-sonnet-5-5",
        "content": [{"type": "tool_use", "id": f"toolu_{n:02d}", "name": "submit_answer", "input": tool_input}],
        "stop_reason": "tool_use", "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    })


class FakeClient:
    def __init__(self, responses=()):
        self.messages = self
        self._responses = list(responses)
        self.requests = []

    def create(self, **kwargs):
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self._responses.pop(0)


def _run(result, client, tmp_path, trace=None):
    return answer("Is a dermatologist covered?", "priya", result=result,
                  config=Config(_env_file=None, anthropic_api_key=None, max_calls=3),
                  retrieval_config=RetrievalConfig(_env_file=None, min_score_rerank=CUT),
                  client=client, raw_dir=tmp_path, trace=trace)


ENOUGH = {"evidence": "enough", "citations": ["4.2a"],
          "customer_message": "Hi Priya, under our policy specialist visits are covered with a referral. "
                              "[Agent: confirm the member's plan]\n\nHarbourline Mutual Support"}


# ---------------------------------------------------------------- no Claude call


def test_missing_when_no_clause_clears_the_cutoff(tmp_path):
    client, trace = FakeClient(), AnswerTrace()
    result = _result([("1.1", 0.00002), ("6.2", 0.00001)])
    out = _run(result, client, tmp_path, trace)
    assert out.evidence == "missing" and out.citations == [] and out.cited_chunks == []
    assert out.customer_message == MISSING_MESSAGE
    assert out.retrieved_chunk_ids == ["1.1", "6.2"]
    assert client.requests == [] and trace.stop_reason == "no_call_missing"


def test_a_member_note_alone_is_not_evidence(tmp_path):
    client = FakeClient()
    out = _run(_result([("priya/note-2", 0.9), ("1.1", 0.00001)]), client, tmp_path)
    assert out.evidence == "missing" and out.citations == []
    assert client.requests == []


def test_stale_when_only_the_old_clause_matched_and_its_replacement_was_not_retrieved(tmp_path):
    client, trace = FakeClient(), AnswerTrace()
    result = _result([("1.1", 0.00002)], dropped=[("4.2", "4.2a", 1, 0.9)])
    out = _run(result, client, tmp_path, trace)
    assert out.evidence == "stale" and out.citations == []
    assert out.customer_message == STALE_MESSAGE
    assert "not covered" not in out.customer_message      # the old rule is not quoted
    assert client.requests == [] and trace.stop_reason == "no_call_stale"


def test_not_stale_when_the_replacement_is_retrieved(tmp_path):
    client = FakeClient([_message(1, ENOUGH)])
    result = _result([("4.2a", 0.99), ("1.1", 0.00002)], dropped=[("4.2", "4.2a", 2, 0.99)])
    out = _run(result, client, tmp_path)
    assert out.evidence == "enough" and out.citations == ["4.2a"]
    assert len(client.requests) == 1


# ---------------------------------------------------------------- with fake Claude


def test_enough_cites_the_clause_with_its_text_and_score(tmp_path):
    client = FakeClient([_message(1, ENOUGH)])
    out = _run(_result([("priya/note-1", 0.999), ("4.2a", 0.99), ("1.1", 0.00001)]), client, tmp_path)
    assert out.evidence == "enough"
    assert out.retrieved_chunk_ids == ["priya/note-1", "4.2a", "1.1"]
    assert out.cited_chunks == [CitedChunk(chunk_id="4.2a", title="Specialist visits", score=0.99,
                                           superseded_by=None, text=CLAUSES["4.2a"][1])]
    assert out.customer_record == "not wired"
    sent = client.requests[0]["messages"][0]["content"]
    assert '<clause id="4.2a"' in sent and "1.1" not in sent      # weak matches are not shown
    assert 'background_only="true"' in sent and "priya/note-1" in sent
    assert "Customer record lookup: not wired" in sent


def test_citation_outside_retrieved_ids_is_rejected_and_sent_back(tmp_path):
    bad = ENOUGH | {"citations": ["4.3"]}
    client, trace = FakeClient([_message(1, bad), _message(2, ENOUGH)]), AnswerTrace()
    out = _run(_result([("4.2a", 0.99)]), client, tmp_path, trace)
    assert out.citations == ["4.2a"] and trace.model_calls == 2
    assert "were not retrieved" in trace.errors[0]["error"]
    feedback = client.requests[1]["messages"][-1]["content"][0]
    assert feedback["type"] == "tool_result" and feedback["is_error"] is True
    assert len(list(tmp_path.glob("*.json"))) == 1          # the bad response was saved


def test_citing_a_member_note_is_rejected(tmp_path):
    bad = ENOUGH | {"citations": ["priya/note-1"]}
    client, trace = FakeClient([_message(1, bad), _message(2, ENOUGH)]), AnswerTrace()
    out = _run(_result([("priya/note-1", 0.999), ("4.2a", 0.99)]), client, tmp_path, trace)
    assert out.citations == ["4.2a"]
    assert "not member notes" in trace.errors[0]["error"]


def test_citing_a_retrieved_but_weak_clause_is_rejected(tmp_path):
    bad = ENOUGH | {"citations": ["4.2a", "1.1"]}
    client, trace = FakeClient([_message(1, bad), _message(2, ENOUGH)]), AnswerTrace()
    _run(_result([("4.2a", 0.99), ("1.1", 0.00001)]), client, tmp_path, trace)
    assert "were not among the clauses given" in trace.errors[0]["error"]


def test_conflicting_needs_both_ids(tmp_path):
    one = {"evidence": "conflicting", "citations": ["5.2"], "customer_message": "We are checking.\n\nHarbourline Mutual Support"}
    both = one | {"citations": ["5.2", "5.3"]}
    client, trace = FakeClient([_message(1, one), _message(2, both)]), AnswerTrace()
    out = _run(_result([("5.2", 0.9997), ("5.3", 0.9988)]), client, tmp_path, trace)
    assert out.evidence == "conflicting" and out.citations == ["5.2", "5.3"]
    assert "both clauses" in trace.errors[0]["error"]


def test_claude_may_still_say_missing_with_no_citations(tmp_path):
    missing = {"evidence": "missing", "citations": [], "customer_message": "We will look into it.\n\nHarbourline Mutual Support"}
    out = _run(_result([("6.2", 0.5)]), FakeClient([_message(1, missing)]), tmp_path)
    assert out.evidence == "missing" and out.citations == []


def test_gives_up_after_max_calls(tmp_path):
    from answer import AnswerFailed
    bad = ENOUGH | {"citations": []}
    client, trace = FakeClient([_message(i, bad) for i in range(1, 5)]), AnswerTrace()
    with pytest.raises(AnswerFailed):
        _run(_result([("4.2a", 0.99)]), client, tmp_path, trace)
    assert trace.stop_reason == "max_calls" and len(client.requests) == 3


# ---------------------------------------------------------------- the model itself


def _answer(**kw):
    base = dict(evidence="enough", citations=["4.2a"], customer_message="Hi",
                retrieved_chunk_ids=["4.2a", "5.1"],
                cited_chunks=[CitedChunk(chunk_id="4.2a", title="t", score=0.9, superseded_by=None, text="x")])
    return Answer(**(base | kw))


@pytest.mark.parametrize("change, message", [
    (dict(citations=["4.3"], cited_chunks=[]), "were not retrieved"),
    (dict(evidence="missing"), "must have no citations"),
    (dict(evidence="stale"), "must have no citations"),
    (dict(citations=[], cited_chunks=[]), "needs at least one citation"),
    (dict(citations=["4.2a", "4.2a"]), "must not repeat"),
    (dict(cited_chunks=[]), "cited_chunks must hold exactly"),
    (dict(customer_message="  "), "must not be blank"),
])
def test_answer_rules_are_enforced_in_code(change, message):
    with pytest.raises(ValidationError, match=message):
        _answer(**change)


def test_customer_record_is_a_stub():
    assert get_customer_record("priya") == "not wired"
    with pytest.raises(ValidationError):
        _answer(customer_record="plan: Essential")
