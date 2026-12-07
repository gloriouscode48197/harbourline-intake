"""A deliberately invalid model response must be logged and saved, not dropped.

No network and no API key: a fake client returns real SDK Message objects.
"""

from __future__ import annotations

import json
import logging

import pytest
from anthropic.types import Message

from intake import Config, Intake, IntakeFailed, RunTrace, run

EMAIL = "From: priya.n@example.com\nSubject: Specialist\n\nWill a dermatologist be covered?\n"

INVALID_INPUT = {
    "category": "refund",          # not an allowed category
    "missing_fields": ["policy_number"],
    "next_action": "ask",
    "customer_message": "",        # blank
    "confidence": 1.4,             # above 1
}
VALID_INPUT = {
    "category": "coverage",
    "missing_fields": ["policy_number"],
    "next_action": "ask",
    "customer_message": "Could you send your policy number so we can check your plan?",
    "confidence": 0.93,
}


def _message(n: int, *, tool_input: dict | None = None, text: str | None = None) -> Message:
    if tool_input is not None:
        content = [{"type": "tool_use", "id": f"toolu_{n:02d}",
                    "name": "validate_intake", "input": tool_input}]
        stop_reason = "tool_use"
    else:
        content = [{"type": "text", "text": text or ""}]
        stop_reason = "end_turn"
    return Message.model_validate({
        "id": f"msg_{n:02d}",
        "type": "message",
        "role": "assistant",
        "model": "claude-sonnet-5-5",
        "content": content,
        "stop_reason": stop_reason,
        "stop_sequence": None,
        "usage": {"input_tokens": 100, "output_tokens": 20},
    })


class FakeClient:
    """Stands in for anthropic.Anthropic: returns canned responses in order."""

    def __init__(self, responses: list[Message]):
        self.messages = self
        self._responses = list(responses)
        self.requests: list[dict] = []

    def create(self, **kwargs):
        # Copy the message list: run() keeps appending to it after the call.
        self.requests.append({**kwargs, "messages": list(kwargs["messages"])})
        return self._responses.pop(0)


def _config() -> Config:
    return Config(_env_file=None, anthropic_api_key=None, max_calls=3)


def test_invalid_response_is_logged_saved_and_sent_back(tmp_path, caplog):
    client = FakeClient([_message(1, tool_input=INVALID_INPUT),
                         _message(2, tool_input=VALID_INPUT)])
    trace = RunTrace()

    with caplog.at_level(logging.INFO, logger="harbourline.intake"):
        result = run(EMAIL, config=_config(), client=client, raw_dir=tmp_path, trace=trace)

    assert result == Intake(**VALID_INPUT)
    assert trace.stop_reason == "valid_object"
    assert trace.model_calls == 2
    assert trace.input_tokens == 200 and trace.output_tokens == 40

    # Logged: a warning naming the bad fields, and the stop that fired.
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1
    assert "category" in warnings[0] and "confidence" in warnings[0]
    assert any("stop=valid_object" in r.getMessage() for r in caplog.records)

    # Saved: the raw response of the failed call, unchanged.
    saved = list(tmp_path.glob("*.json"))
    assert len(saved) == 1
    raw = json.loads(saved[0].read_text(encoding="utf-8"))
    assert raw["id"] == "msg_01"
    assert raw["content"][0]["input"]["category"] == "refund"

    # Recorded in the trace, which becomes the "errors" field of log.jsonl.
    assert len(trace.errors) == 1
    assert trace.errors[0]["call"] == 1
    assert "category" in trace.errors[0]["error"]
    assert saved[0].name in trace.errors[0]["raw"]

    # Sent back: the second request carries the error as an is_error tool_result.
    second = client.requests[1]["messages"]
    assert second[-2]["role"] == "assistant"
    tool_result = second[-1]["content"][0]
    assert tool_result["type"] == "tool_result"
    assert tool_result["tool_use_id"] == "toolu_01"
    assert tool_result["is_error"] is True
    for name in ("category", "customer_message", "confidence"):
        assert name in tool_result["content"]


def test_loop_stops_after_three_calls(tmp_path, caplog):
    client = FakeClient([
        _message(1, tool_input=INVALID_INPUT),
        _message(2, text="This sounds like a coverage question."),  # no tool call
        _message(3, tool_input={**VALID_INPUT, "next_action": "draft"}),  # ask/draft mismatch
        _message(4, tool_input=VALID_INPUT),  # must never be requested
    ])
    trace = RunTrace()

    with caplog.at_level(logging.INFO, logger="harbourline.intake"):
        with pytest.raises(IntakeFailed) as failed:
            run(EMAIL, config=_config(), client=client, raw_dir=tmp_path, trace=trace)

    assert failed.value.trace is trace
    assert trace.stop_reason == "max_calls"
    assert trace.model_calls == 3
    assert len(client.requests) == 3
    assert len(list(tmp_path.glob("*.json"))) == 3
    assert [e["call"] for e in trace.errors] == [1, 2, 3]
    assert "no validate_intake call" in trace.errors[1]["error"]
    assert "missing_fields is not empty" in trace.errors[2]["error"]
    assert any("stop=max_calls" in r.getMessage() for r in caplog.records)
    # The text-only reply is answered with a plain text turn, not a tool_result.
    third = client.requests[2]["messages"]
    assert third[-1]["content"][0]["type"] == "text"
