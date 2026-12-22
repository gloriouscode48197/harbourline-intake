"""Week 2 answers: an evidence state, citations, and a draft for the customer.

answer(question, customer_id) searches (src/retrieval.py), then returns an
Answer with:
  evidence             enough | missing | conflicting | stale
  citations            handbook clause ids the answer relies on
  customer_message     the draft reply (a person reviews it; nothing is sent)
  retrieved_chunk_ids  every chunk search returned, in rank order
  cited_chunks         each citation's text and score, stored beside it
  customer_record      "not wired": the record lookup is a stub

Who decides what:
  missing  code: no handbook clause reaches the "missing" cut-off. No Claude call.
  stale    code: no current clause reaches it, but a superseded one did and its
           replacement was not retrieved. No Claude call; the old rule is not quoted.
  else     Claude reads the clauses that reached the cut-off and chooses enough,
           conflicting or missing, through one tool, submit_answer. Its result
           is validated here; on an error the error text goes back to Claude,
           up to MAX_CALLS calls, as in week 1.

Member notes are background, never policy: they can be shown to Claude as
context, but a citation must be a handbook clause id, and a note on its own is
not evidence.

The rules on citations are checked in code by the Answer model, so an answer
that breaks them cannot be built.

Week 4 (optional, off by default so week 2 is unchanged): reply_guard is a
function that reads a valid answer's customer_message and returns an error text
if the reply must not be shown, e.g. it names another customer (src/privacy.py).
The error goes back to Claude like any other validation error.

Week 4 prompt v2 (prompt_version="v2"; the default "v1" keeps week 2 unchanged):
  - Claude also sees this customer's plan and status from lookup_customer
    (customer=...), stored as customer_record. It still never confirms coverage.
  - Notes for the support agent go in their own field, agent_note, never in the
    reply. Code rejects "[Agent:" in a v2 customer_message, and the guard above
    also reads agent_note (it is written to the ticket).

Prompt v3 (prompt_version="v3") is v2 with one more rule: the reply mentions no plan
but the customer's own, and never says a rule applies to all or other plans. The
code treats v3 exactly as v2 (STRUCTURED_VERSIONS); only the prompt text differs.
v2 stays as it was, so PROMPT_VERSION=v2 is the rollback.
"""

from __future__ import annotations

import hashlib
import logging
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import cache
from pathlib import Path
from typing import Any, Callable, Literal

from pydantic import BaseModel, ConfigDict, ValidationError, field_validator, model_validator

from intake import Config, _strip_schema, _summarize, make_client
from retrieval import (
    Hit,
    Mode,
    RetrievalConfig,
    RetrievalResult,
    clears_cutoff,
    cutoff_is_set,
    cutoffs,
    retrieve,
)

ROOT = Path(__file__).resolve().parents[1]
PROMPTS_DIR = ROOT / "prompts"
PROMPT_VERSIONS = ("v1", "v2", "v3")
# Versions with the plan record, the agent_note field and the "[Agent:" check (v2 onward).
STRUCTURED_VERSIONS = ("v2", "v3")
PROMPT_PATH = PROMPTS_DIR / "answer_v1.md"  # week 2's prompt, the default
PROMPT_VERSION = PROMPT_PATH.stem
DEFAULT_RAW_DIR = ROOT / "runs" / "week-2" / "raw"
TOOL_NAME = "submit_answer"
NOT_WIRED = "not wired"

# An agent note written into the reply ("[Agent: ...]"), which v2 forbids.
AGENT_NOTE_IN_REPLY = re.compile(r"\[\s*agent\s*:", re.IGNORECASE)

# A whole note: "[Agent: ...]" up to its closing bracket, or to the end of the line if it has none.
_AGENT_NOTE = re.compile(r"\[\s*agent\s*:\s*(?P<body>[^\]\n]*)(?:\]|$)", re.IGNORECASE | re.MULTILINE)


def split_agent_notes(text: str) -> tuple[str, str | None]:
    """Move "[Agent: ...]" notes out of a reply: (the reply without them, the notes joined, or None).

    For replies Claude was not asked to keep clean, e.g. the week 1 intake draft
    used on the "other" path. Spacing left by a removed note is tidied.
    """
    notes = [m.group("body").strip() for m in _AGENT_NOTE.finditer(text)]
    if not notes:
        return text, None
    reply = _AGENT_NOTE.sub("", text)
    reply = re.sub(r"[ \t]+\n", "\n", re.sub(r"[ \t]{2,}", " ", reply))
    reply = re.sub(r"\n{3,}", "\n\n", reply).strip()
    return reply, "; ".join(n for n in notes if n) or None


# A handbook clause id: "6.3", "4.2a". Member note ids ("priya/note-1") never match.
CLAUSE_ID = re.compile(r"^\d+\.\d+[a-z]?$")

log = logging.getLogger("harbourline.answer")

MISSING_MESSAGE = (
    "Thank you for your question. We could not find a rule in the member handbook that "
    "answers it, so a member of our team will look into it and reply to you.\n\n"
    "Harbourline Mutual Support"
)
STALE_MESSAGE = (
    "Thank you for your question. The rule we found on this has been replaced, and we "
    "cannot confirm the current rule yet, so a member of our team will check and reply to you.\n\n"
    "Harbourline Mutual Support"
)

Evidence = Literal["enough", "missing", "conflicting", "stale"]


def get_customer_record(customer_id: str) -> str:
    """Stub: the customer-record lookup is not built. Never returns plan, eligibility or history."""
    return NOT_WIRED


class CitedChunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    title: str | None
    score: float
    superseded_by: str | None
    text: str


class PlanRecord(BaseModel):
    """What prompt v2 is told about this customer: plan and status from lookup_customer only."""

    model_config = ConfigDict(extra="forbid")

    plan: str
    status: Literal["active", "inactive"]


class Answer(BaseModel):
    """The week 2 answer. The validators below are the citation rules."""

    model_config = ConfigDict(extra="forbid")

    evidence: Evidence
    citations: list[str]
    customer_message: str
    retrieved_chunk_ids: list[str]
    cited_chunks: list[CitedChunk]
    customer_record: Literal["not wired"] | PlanRecord = NOT_WIRED
    agent_note: str | None = None  # v2: for the support agent, never shown to the customer

    @field_validator("customer_message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _citation_rules(self) -> Answer:
        cites = self.citations
        if len(set(cites)) != len(cites):
            raise ValueError(f"citations must not repeat, got {cites}")
        outside = [c for c in cites if c not in self.retrieved_chunk_ids]
        if outside:
            raise ValueError(
                f"citations {outside} were not retrieved; cite only from {self.retrieved_chunk_ids}"
            )
        notes = [c for c in cites if not CLAUSE_ID.match(c)]
        if notes:
            raise ValueError(f"citations must be handbook clause ids, not member notes: {notes}")
        if [c.chunk_id for c in self.cited_chunks] != cites:
            raise ValueError("cited_chunks must hold exactly the cited chunks, in citation order")
        if self.evidence in ("missing", "stale") and cites:
            raise ValueError(f'evidence "{self.evidence}" must have no citations, got {cites}')
        if self.evidence == "enough" and not cites:
            raise ValueError('evidence "enough" needs at least one citation')
        if self.evidence == "conflicting":
            if len(cites) < 2:
                raise ValueError('evidence "conflicting" needs the ids of both clauses that disagree')
            old = [c.chunk_id for c in self.cited_chunks if c.superseded_by]
            if old:
                raise ValueError(f'"conflicting" is for current clauses only; {old} are superseded')
        return self


class SubmitAnswer(BaseModel):
    """What Claude fills in. Code adds retrieved_chunk_ids and cited_chunks."""

    model_config = ConfigDict(extra="forbid", strict=True)

    evidence: Literal["enough", "conflicting", "missing"]
    citations: list[str]
    customer_message: str


class SubmitAnswerV2(SubmitAnswer):
    """Prompt v2's tool input: the v1 fields plus a note for the agent ("" for none)."""

    agent_note: str


@dataclass
class AnswerTrace:
    """What happened during one answer(); filled in by answer()."""

    # valid_object | max_calls | refusal | no_call_missing | no_call_stale
    stop_reason: str | None = None
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    model: str | None = None
    prompt_version: str = PROMPT_VERSION
    errors: list[dict[str, Any]] = field(default_factory=list)


class AnswerFailed(Exception):
    """answer() stopped without a valid Answer. The trace says why."""

    def __init__(self, message: str, trace: AnswerTrace):
        super().__init__(message)
        self.trace = trace


def _check_version(version: str) -> str:
    if version not in PROMPT_VERSIONS:
        raise ValueError(f"prompt version must be one of {PROMPT_VERSIONS}, got {version!r}")
    return version


def prompt_path(version: str = "v1") -> Path:
    return PROMPTS_DIR / f"answer_{_check_version(version)}.md"


@cache
def load_prompt(version: str = "v1") -> str:
    return prompt_path(version).read_text(encoding="utf-8")


@cache
def answer_tool(version: str = "v1") -> dict[str, Any]:
    model = SubmitAnswerV2 if _check_version(version) in STRUCTURED_VERSIONS else SubmitAnswer
    fields = "citations, draft customer message and agent note" if version in STRUCTURED_VERSIONS \
        else "citations and draft customer message"
    return {
        "name": TOOL_NAME,
        "description": f"Submit the evidence state, {fields}, following the rules in the system prompt.",
        "strict": True,
        "input_schema": _strip_schema(model.model_json_schema()),
    }


def plan_record(customer: dict[str, Any] | None) -> PlanRecord | None:
    """The plan and status from a lookup_customer result; nothing else is passed on."""
    if not customer:
        return None
    return PlanRecord(plan=customer["plan"], status=customer["status"])


def answer(
    question: str,
    customer_id: str,
    *,
    result: RetrievalResult | None = None,
    mode: Mode = "hybrid_rerank",
    config: Config | None = None,
    retrieval_config: RetrievalConfig | None = None,
    client: Any = None,
    raw_dir: Path | str | None = None,
    trace: AnswerTrace | None = None,
    reply_guard: Callable[..., str | None] | None = None,
    prompt_version: str = "v1",
    customer: dict[str, Any] | None = None,
) -> Answer:
    """Search (unless a result is given), decide the evidence state, and draft the reply.

    prompt_version "v2" or "v3" uses customer (a lookup_customer result) for the plan and status.
    """
    _check_version(prompt_version)
    record = plan_record(customer) if prompt_version in STRUCTURED_VERSIONS else None
    retrieval_config = retrieval_config or RetrievalConfig()
    trace = trace if trace is not None else AnswerTrace()
    trace.prompt_version = f"answer_{prompt_version}"
    result = result or retrieve(question, customer_id, k=5, mode=mode)
    if result.customer_id != customer_id:
        raise ValueError("the search result belongs to a different customer")
    cut = cutoffs(retrieval_config)
    if not cutoff_is_set(result.mode, cut):
        raise ValueError(f"no 'missing' cut-off set for mode {result.mode}: set MIN_SCORE_* in .env")

    retrieved = result.chunk_ids
    strong = [hit for hit in result.hits if clears_cutoff(hit.scores, result.mode, cut)]
    strong_clauses = [hit for hit in strong if hit.clause_id is not None and not hit.superseded_by]

    if not strong_clauses:
        stale = [d for d in result.dropped_superseded
                 if clears_cutoff(d.scores, result.mode, cut) and d.superseded_by not in retrieved]
        trace.stop_reason = "no_call_stale" if stale else "no_call_missing"
        log.info("evidence=%s without a model call (strong matches: %s; stale: %s)",
                 "stale" if stale else "missing", [h.chunk_id for h in strong],
                 [d.chunk_id for d in stale])
        return Answer(
            evidence="stale" if stale else "missing",
            citations=[],
            customer_message=STALE_MESSAGE if stale else MISSING_MESSAGE,
            retrieved_chunk_ids=retrieved,
            cited_chunks=[],
            customer_record=record or NOT_WIRED,
        )

    shown = strong_clauses
    notes = [hit for hit in strong if hit.clause_id is None]
    return _ask_claude(question, customer_id, result, shown, notes,
                       config or Config(), client, raw_dir, trace, reply_guard,
                       prompt_version, record)


def _ask_claude(
    question: str,
    customer_id: str,
    result: RetrievalResult,
    shown: list[Hit],
    notes: list[Hit],
    config: Config,
    client: Any,
    raw_dir: Path | str | None,
    trace: AnswerTrace,
    reply_guard: Callable[..., str | None] | None = None,
    prompt_version: str = "v1",
    record: PlanRecord | None = None,
) -> Answer:
    client = client or make_client(config)
    raw_dir = Path(raw_dir) if raw_dir is not None else DEFAULT_RAW_DIR
    trace.model = config.model
    shown_ids = [hit.chunk_id for hit in shown]
    by_id = {hit.chunk_id: hit for hit in result.hits}
    question_id = hashlib.sha256(question.encode("utf-8")).hexdigest()[:8]
    messages: list[dict[str, Any]] = [
        {"role": "user", "content": _evidence_message(question, customer_id, shown, notes, record)}
    ]
    started = time.perf_counter()
    try:
        while trace.model_calls < config.max_calls:
            call = trace.model_calls + 1
            response = client.messages.create(
                model=config.model,
                max_tokens=config.max_tokens,
                system=load_prompt(prompt_version),
                tools=[answer_tool(prompt_version)],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                output_config={"effort": config.effort},
                messages=messages,
            )
            trace.model_calls = call
            trace.input_tokens += response.usage.input_tokens
            trace.output_tokens += response.usage.output_tokens
            trace.model = response.model

            if response.stop_reason == "refusal":
                _record_failure(trace, call, config, question_id, raw_dir, response,
                                "model refused (stop_reason=refusal)")
                _stop(trace, "refusal", config)
                raise AnswerFailed("model refused the request", trace)

            built, error = _validate(response, result.chunk_ids, shown_ids, by_id, prompt_version, record)
            if built is not None and reply_guard is not None:
                guard_error = reply_guard(built.customer_message)
                if not guard_error and built.agent_note:
                    guard_error = reply_guard(built.agent_note, field="agent_note")
                if guard_error:
                    built, error = None, guard_error
            if built is not None:
                _stop(trace, "valid_object", config)
                return built

            _record_failure(trace, call, config, question_id, raw_dir, response, error)
            messages.extend(_feedback(response, error))

        _stop(trace, "max_calls", config)
        raise AnswerFailed(f"no valid answer after {config.max_calls} model calls", trace)
    finally:
        trace.latency_ms = round((time.perf_counter() - started) * 1000)


def _evidence_message(question: str, customer_id: str, shown: list[Hit], notes: list[Hit],
                      record: PlanRecord | None = None) -> str:
    """The user turn: the question, the record (stub, or v2's plan), the clauses, and any background notes."""
    if record is None:
        found = (f"Customer record lookup: {get_customer_record(customer_id)} "
                 "(no plan, eligibility or history is available).")
    else:
        found = (f'<customer_record plan="{record.plan}" status="{record.status}" /> '
                 "(from the customer lookup; no eligibility, referral or claim history is available)")
    lines = [
        "<question>",
        question.strip(),
        "</question>",
        "",
        found,
        "",
        "<handbook_clauses>",
    ]
    for hit in shown:
        lines += [f'<clause id="{hit.chunk_id}" title="{hit.title}">', hit.text, "</clause>"]
    lines.append("</handbook_clauses>")
    if notes:
        lines += ["", "<member_notes background_only=\"true\">"]
        lines += [f'<note id="{hit.chunk_id}">{hit.text}</note>' for hit in notes]
        lines.append("</member_notes>")
    return "\n".join(lines)


def _tool_uses(response: Any) -> list[Any]:
    return [block for block in response.content if block.type == "tool_use"]


def _validate(
    response: Any, retrieved: list[str], shown_ids: list[str], by_id: dict[str, Hit],
    prompt_version: str = "v1", record: PlanRecord | None = None,
) -> tuple[Answer | None, str]:
    calls = _tool_uses(response)
    if not calls:
        return None, f"no {TOOL_NAME} call in the response (stop_reason={response.stop_reason})"
    block = calls[0]
    if block.name != TOOL_NAME:
        return None, f"unknown tool {block.name!r}; the only tool is {TOOL_NAME}"
    if response.stop_reason == "max_tokens":
        return None, "the response hit max_tokens before the tool call was complete"
    try:
        model = SubmitAnswerV2 if prompt_version in STRUCTURED_VERSIONS else SubmitAnswer
        submitted = model.model_validate(block.input)
    except ValidationError as exc:
        return None, _summarize(exc)
    agent_note = None
    if prompt_version in STRUCTURED_VERSIONS:
        if AGENT_NOTE_IN_REPLY.search(submitted.customer_message):
            return None, ("customer_message contains a note for the agent ([Agent: ...]); the customer "
                          "would see it. Move it to agent_note and keep customer_message for the customer")
        agent_note = submitted.agent_note.strip() or None
    # A retrieved clause too weak to be shown. (Notes and unknown ids get the Answer's own errors.)
    not_shown = [c for c in submitted.citations
                 if c in retrieved and CLAUSE_ID.match(c) and c not in shown_ids]
    if not_shown:
        return None, f"citations {not_shown} were not among the clauses given; cite only {shown_ids}"
    try:
        return Answer(
            evidence=submitted.evidence,
            citations=submitted.citations,
            customer_message=submitted.customer_message,
            retrieved_chunk_ids=retrieved,
            cited_chunks=[_cited(by_id[c]) for c in submitted.citations if c in by_id],
            customer_record=record or NOT_WIRED,
            agent_note=agent_note,
        ), ""
    except ValidationError as exc:
        return None, _summarize(exc)


def _cited(hit: Hit) -> CitedChunk:
    return CitedChunk(chunk_id=hit.chunk_id, title=hit.title, score=hit.score,
                      superseded_by=hit.superseded_by, text=hit.text)


def _feedback(response: Any, error: str) -> list[dict[str, Any]]:
    """The assistant turn, unchanged, then the error text for the model."""
    text = f"{TOOL_NAME} rejected your result: {error}. Fix this and call {TOOL_NAME} again."
    turns: list[dict[str, Any]] = []
    if response.content:
        turns.append({"role": "assistant", "content": response.content})
    calls = _tool_uses(response)
    if calls:
        content = [{"type": "tool_result", "tool_use_id": block.id, "is_error": True, "content": text}
                   for block in calls]
    else:
        content = [{"type": "text", "text": text}]
    turns.append({"role": "user", "content": content})
    return turns


def _record_failure(trace: AnswerTrace, call: int, config: Config, question_id: str,
                    raw_dir: Path, response: Any, error: str) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = raw_dir / f"{stamp}-{question_id}-call{call}.json"
    path.write_text(response.to_json(), encoding="utf-8")
    try:
        shown = str(path.resolve().relative_to(ROOT))
    except ValueError:
        shown = str(path)
    trace.errors.append({"call": call, "error": error, "raw": shown})
    log.warning("call %d/%d failed validation: %s (raw response saved to %s)",
                call, config.max_calls, error, shown)


def _stop(trace: AnswerTrace, reason: str, config: Config) -> None:
    trace.stop_reason = reason
    log.info("stop=%s after %d/%d model calls (model=%s, prompt=%s)",
             reason, trace.model_calls, config.max_calls, trace.model, trace.prompt_version)
