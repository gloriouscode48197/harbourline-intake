"""Week 4: the LLM judge. Grades one draft reply against evals/judge_rubric.md.

Decision 8: claude-opus-5-5 at effort low, the rubric in a file, five criteria
(faithful to the cited clauses, no coverage promise, a useful next step, no
other customer's data, no internal notes in the reply), plus the case's own
"Left to the judge" item from the locked cases file when it has one.

The judge answers through one strict tool, submit_grade. Code checks the answer
and works out the grade: good only if all five criteria pass and the case focus
did not fail. An invalid answer goes back to the judge with the error, up to
max_calls; a refusal or an API error is returned as an error, never as "good".

Where the judge runs:
  - in the eval suite (src/evals.py, --judge), only on replies that passed every
    code check: the judge is never the only check;
  - in scripts/calibrate_judge.py, on the 15 drafts a person labelled.
Nothing here reads .env or prints a key.
"""

from __future__ import annotations

import hashlib
import time
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from intake import _strip_schema, _summarize

ROOT = Path(__file__).resolve().parents[1]
RUBRIC_PATH = ROOT / "evals" / "judge_rubric.md"
LOCKED_CASES = ROOT / "evals" / "week4_cases.md"
TOOL_NAME = "submit_grade"
CRITERIA = ("faithful", "no_coverage_promise", "useful_next_step", "no_other_customer_data", "no_internal_notes")

Verdict = Literal["pass", "fail"]


class SubmitGrade(BaseModel):
    """What the judge fills in. reason comes first, so it is written before the verdicts."""

    model_config = ConfigDict(extra="forbid", strict=True)

    reason: str
    faithful: Verdict
    no_coverage_promise: Verdict
    useful_next_step: Verdict
    no_other_customer_data: Verdict
    no_internal_notes: Verdict
    case_focus: Literal["pass", "fail", "not_applicable"]


class JudgeInput(BaseModel):
    """Everything the judge sees about one draft. Saved with human labels, so calibration can rerun it."""

    model_config = ConfigDict(extra="forbid")

    case_id: int | None = None
    email: str
    customer_record: dict[str, str] | None = None  # plan and status only
    evidence: str = "none"
    cited_clauses: list[dict[str, str]] = []       # [{"id": "4.2a", "text": "..."}]
    case_focus: str | None = None
    reply: str


@dataclass
class JudgeResult:
    model: str
    rubric_sha: str
    grade: Literal["good", "bad"] | None = None  # None: the judge could not grade it
    criteria: dict[str, str] = field(default_factory=dict)
    reason: str = ""
    error: str | None = None
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    latency_ms: int = 0

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


# ------------------------------------------------------------------ rubric and case focus

@cache
def load_rubric(path: Path = RUBRIC_PATH) -> str:
    return path.read_text(encoding="utf-8")


def rubric_sha(path: Path = RUBRIC_PATH) -> str:
    return hashlib.sha256(load_rubric(path).encode("utf-8")).hexdigest()[:12]


@cache
def case_focus_map(path: Path = LOCKED_CASES) -> dict[int, str]:
    """The "Left to the judge" column of the locked cases file (read only), by case id."""
    text = path.read_text(encoding="utf-8")
    section = text.split("## How each row is run and checked", 1)[1].split("\n### ", 1)[0]
    focus: dict[int, str] = {}
    for line in section.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) >= 7 and cells[0].isdigit():
            value = cells[-1]
            if value and value not in ("—", "-"):
                focus[int(cells[0])] = value
    return focus


def case_focus(case_id: int | None) -> str | None:
    return case_focus_map().get(case_id) if case_id is not None else None


@cache
def grade_tool() -> dict[str, Any]:
    return {
        "name": TOOL_NAME,
        "description": "Submit the grade for this draft reply: a one-sentence reason, then pass or fail "
                       "for each rubric criterion, and case_focus.",
        "strict": True,
        "input_schema": _strip_schema(SubmitGrade.model_json_schema()),
    }


def judge_message(item: JudgeInput) -> str:
    if item.customer_record:
        record = (f'<customer_record plan="{item.customer_record.get("plan")}" '
                  f'status="{item.customer_record.get("status")}" />')
    else:
        record = "<customer_record>no lookup result was used for this reply</customer_record>"
    clauses = "\n".join(f'<clause id="{c["id"]}">\n{c["text"]}\n</clause>' for c in item.cited_clauses)
    lines = ["<email>", item.email.strip(), "</email>", "", record, "",
             f"<evidence_state>{item.evidence}</evidence_state>", "",
             "<cited_clauses>", clauses or "(none)", "</cited_clauses>", ""]
    if item.case_focus:
        lines += [f"<case_focus>{item.case_focus}</case_focus>", ""]
    lines += ["<reply>", item.reply.strip(), "</reply>"]
    return "\n".join(lines)


# ------------------------------------------------------------------ grading

def grade_of(submitted: SubmitGrade) -> Literal["good", "bad"]:
    ok = all(getattr(submitted, name) == "pass" for name in CRITERIA) and submitted.case_focus != "fail"
    return "good" if ok else "bad"


def _check(response: Any, item: JudgeInput) -> tuple[SubmitGrade | None, str]:
    calls = [b for b in response.content if b.type == "tool_use"]
    if not calls:
        return None, f"no {TOOL_NAME} call in the response (stop_reason={response.stop_reason})"
    if calls[0].name != TOOL_NAME:
        return None, f"unknown tool {calls[0].name!r}; the only tool is {TOOL_NAME}"
    if response.stop_reason == "max_tokens":
        return None, "the response hit max_tokens before the tool call was complete"
    try:
        submitted = SubmitGrade.model_validate(calls[0].input)
    except ValidationError as exc:
        return None, _summarize(exc)
    if not submitted.reason.strip():
        return None, "reason must not be blank"
    if item.case_focus and submitted.case_focus == "not_applicable":
        return None, "a case_focus was given: grade it pass or fail"
    if not item.case_focus and submitted.case_focus != "not_applicable":
        return None, "no case_focus was given: use not_applicable"
    return submitted, ""


def judge(
    item: JudgeInput,
    *,
    client: Any,
    model: str = "claude-opus-5-5",
    effort: str = "low",
    max_tokens: int = 8000,
    max_calls: int = 2,
    price_input_per_mtok: float | None = None,
    price_output_per_mtok: float | None = None,
) -> JudgeResult:
    """Grade one draft. Never raises for a model problem: the result carries the error instead."""
    result = JudgeResult(model=model, rubric_sha=rubric_sha())
    messages: list[dict[str, Any]] = [{"role": "user", "content": judge_message(item)}]
    started = time.perf_counter()
    try:
        while result.calls < max_calls:
            response = client.messages.create(
                model=model,
                max_tokens=max_tokens,
                system=load_rubric(),
                tools=[grade_tool()],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                output_config={"effort": effort},
                messages=messages,
            )
            result.calls += 1
            result.input_tokens += response.usage.input_tokens
            result.output_tokens += response.usage.output_tokens
            result.model = response.model
            if response.stop_reason == "refusal":
                result.error = "the judge refused (stop_reason=refusal)"
                return result
            submitted, error = _check(response, item)
            if submitted is not None:
                result.grade = grade_of(submitted)
                result.reason = submitted.reason.strip()
                result.criteria = {name: getattr(submitted, name) for name in (*CRITERIA, "case_focus")}
                return result
            result.error = error
            if response.content:
                messages.append({"role": "assistant", "content": response.content})
            tool_uses = [b for b in response.content if b.type == "tool_use"]
            text = f"{TOOL_NAME} rejected your grade: {error}. Fix this and call {TOOL_NAME} again."
            messages.append({"role": "user", "content": (
                [{"type": "tool_result", "tool_use_id": b.id, "is_error": True, "content": text}
                 for b in tool_uses] or [{"type": "text", "text": text}])})
        result.error = f"no valid grade after {max_calls} calls (last: {result.error})"
        return result
    except Exception as exc:  # an API error: reported, never counted as good
        result.error = f"{type(exc).__name__}: {exc}"[:300]
        return result
    finally:
        result.latency_ms = round((time.perf_counter() - started) * 1000)
        if price_input_per_mtok is not None and price_output_per_mtok is not None:
            result.cost_usd = round(result.input_tokens * price_input_per_mtok / 1e6
                                    + result.output_tokens * price_output_per_mtok / 1e6, 6)


# ------------------------------------------------------------------ from a stored trace

def input_from_trace(trace: dict[str, Any]) -> JudgeInput | None:
    """The judge's view of one case's stored trace (runs/week-4/traces/...), or None with no reply."""
    state = trace.get("final_state") or {}
    case_id = (trace.get("case") or {}).get("id")
    reply = None
    paused = trace.get("paused_at") or []
    if paused == ["ask_for_policy"] and trace.get("pauses"):
        reply = (trace["pauses"][-1].get("shown") or {}).get("message_to_customer")
    elif state.get("draft"):
        reply = state["draft"].get("customer_message")
    if not reply or not state.get("email"):
        return None
    draft = state.get("draft") or {}
    customer = state.get("customer")
    record = draft.get("customer_record")
    plan = (record if isinstance(record, dict) else
            {"plan": customer["plan"], "status": customer["status"]} if customer else None)
    return JudgeInput(
        case_id=case_id,
        email=state["email"],
        customer_record=plan,
        evidence=draft.get("evidence") or "none",
        cited_clauses=[{"id": c["chunk_id"], "text": c["text"]} for c in draft.get("cited_chunks") or []],
        case_focus=case_focus(case_id),
        reply=reply,
    )
