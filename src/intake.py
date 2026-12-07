"""Harbourline Mutual week 1 support-email intake.

run(email) classifies one customer email and drafts what the agent should say
next. It only drafts: it never sends email, updates tickets, or pays claims.

The model answers through one tool, validate_intake. Its input is validated
here with Pydantic. On a validation error the error is logged, the raw model
response is saved, and the error text goes back to the model. The loop stops
at a valid object or after MAX_CALLS model calls, whichever comes first, and
logs which stop fired.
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
from typing import Any, Literal

import anthropic
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    SecretStr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[1]
PROMPT_PATH = ROOT / "prompts" / "intake_v1.md"
PROMPT_VERSION = PROMPT_PATH.stem
DEFAULT_RAW_DIR = ROOT / "runs" / "raw"
TOOL_NAME = "validate_intake"

log = logging.getLogger("harbourline.intake")


class Config(BaseSettings):
    """Settings read from environment variables, or from .env at the repo root."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # Optional: when unset, the SDK falls back to its other credential sources.
    anthropic_api_key: SecretStr | None = None
    model: str = "claude-sonnet-5-5"
    max_tokens: int = Field(default=16000, ge=1)
    # Replaces TEMPERATURE, which claude-sonnet-5-5 rejects (README, "Design notes").
    effort: Literal["low", "medium", "high", "xhigh", "max"] = "low"
    max_calls: int = Field(default=3, ge=1)


_SNAKE_CASE = re.compile(r"^[a-z][a-z0-9_]*$")


class Intake(BaseModel):
    """What the agent needs to know about one email."""

    model_config = ConfigDict(extra="forbid", strict=True)

    category: Literal["coverage", "billing", "claim", "other"]
    missing_fields: list[str]
    next_action: Literal["ask", "draft"]
    customer_message: str
    confidence: float = Field(ge=0, le=1)

    @field_validator("missing_fields")
    @classmethod
    def _snake_case_and_unique(cls, value: list[str]) -> list[str]:
        bad = [name for name in value if not _SNAKE_CASE.match(name)]
        if bad:
            raise ValueError(f"names must be snake_case, got {bad}")
        if len(set(value)) != len(value):
            raise ValueError("names must not repeat")
        return value

    @field_validator("customer_message")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value

    @model_validator(mode="after")
    def _ask_when_something_is_missing(self) -> Intake:
        if self.next_action == "ask" and not self.missing_fields:
            raise ValueError('next_action is "ask" but missing_fields is empty')
        if self.next_action == "draft" and self.missing_fields:
            raise ValueError('next_action is "draft" but missing_fields is not empty')
        return self


@dataclass
class RunTrace:
    """What happened during one run(); filled in by run()."""

    stop_reason: str | None = None  # valid_object | max_calls | refusal
    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    latency_ms: int = 0
    model: str | None = None
    prompt_version: str = PROMPT_VERSION
    # One entry per failed attempt: {"call": n, "error": summary, "raw": path}.
    errors: list[dict[str, Any]] = field(default_factory=list)


class IntakeFailed(Exception):
    """run() stopped without a valid Intake. The trace says why."""

    def __init__(self, message: str, trace: RunTrace):
        super().__init__(message)
        self.trace = trace


@cache
def load_prompt() -> str:
    return PROMPT_PATH.read_text(encoding="utf-8")


# Strict tool schemas reject these keywords; Pydantic still enforces them in code.
# Titles and descriptions are dropped so the prompt file stays the only prompt.
_DROP_FROM_TOOL_SCHEMA = {
    "title", "description", "default",
    "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf",
    "minLength", "maxLength", "pattern",
    "minItems", "maxItems", "uniqueItems",
}


def _strip_schema(node: Any) -> Any:
    if isinstance(node, list):
        return [_strip_schema(item) for item in node]
    if not isinstance(node, dict):
        return node
    out = {}
    for key, value in node.items():
        if key == "properties":  # keys here are field names, not keywords
            out[key] = {name: _strip_schema(sub) for name, sub in value.items()}
        elif key not in _DROP_FROM_TOOL_SCHEMA:
            out[key] = _strip_schema(value)
    return out


@cache
def intake_tool() -> dict[str, Any]:
    return {
        "name": TOOL_NAME,
        "description": "Submit the intake result for one customer email, "
        "following the schema and rules in the system prompt.",
        "strict": True,
        "input_schema": _strip_schema(Intake.model_json_schema()),
    }


def make_client(config: Config) -> anthropic.Anthropic:
    if config.anthropic_api_key is not None:
        return anthropic.Anthropic(api_key=config.anthropic_api_key.get_secret_value())
    return anthropic.Anthropic()


def run(
    email: str,
    *,
    config: Config | None = None,
    client: Any = None,
    raw_dir: Path | str | None = None,
    trace: RunTrace | None = None,
) -> Intake:
    """Classify one email. Returns a valid Intake or raises IntakeFailed."""
    config = config or Config()
    client = client or make_client(config)
    raw_dir = Path(raw_dir) if raw_dir is not None else DEFAULT_RAW_DIR
    trace = trace if trace is not None else RunTrace()
    trace.model = config.model
    trace.prompt_version = PROMPT_VERSION

    email_id = hashlib.sha256(email.encode("utf-8")).hexdigest()[:8]
    messages: list[dict[str, Any]] = [{"role": "user", "content": email}]
    started = time.perf_counter()
    try:
        while trace.model_calls < config.max_calls:
            call = trace.model_calls + 1
            response = client.messages.create(
                model=config.model,
                max_tokens=config.max_tokens,
                system=load_prompt(),
                tools=[intake_tool()],
                tool_choice={"type": "auto", "disable_parallel_tool_use": True},
                output_config={"effort": config.effort},
                messages=messages,
            )
            trace.model_calls = call
            trace.input_tokens += response.usage.input_tokens
            trace.output_tokens += response.usage.output_tokens
            trace.model = response.model

            if response.stop_reason == "refusal":
                # Never read a refused turn's tool input; retrying won't help.
                _record_failure(trace, call, config, email_id, raw_dir, response,
                                "model refused (stop_reason=refusal)")
                _stop(trace, "refusal", config)
                raise IntakeFailed("model refused the request", trace)

            intake, error = _validate(response)
            if intake is not None:
                _stop(trace, "valid_object", config)
                return intake

            _record_failure(trace, call, config, email_id, raw_dir, response, error)
            messages.extend(_feedback(response, error))

        _stop(trace, "max_calls", config)
        raise IntakeFailed(
            f"no valid intake after {config.max_calls} model calls", trace
        )
    finally:
        trace.latency_ms = round((time.perf_counter() - started) * 1000)


def _tool_uses(response: Any) -> list[Any]:
    return [block for block in response.content if block.type == "tool_use"]


def _validate(response: Any) -> tuple[Intake | None, str]:
    """Return (intake, "") when the response is valid, else (None, error text)."""
    calls = _tool_uses(response)
    if not calls:
        return None, (
            f"no {TOOL_NAME} call in the response (stop_reason={response.stop_reason})"
        )
    block = calls[0]
    if block.name != TOOL_NAME:
        return None, f"unknown tool {block.name!r}; the only tool is {TOOL_NAME}"
    if response.stop_reason == "max_tokens":
        return None, "the response hit max_tokens before the tool call was complete"
    try:
        return Intake.model_validate(block.input), ""
    except ValidationError as exc:
        return None, _summarize(exc)


def _summarize(exc: ValidationError) -> str:
    lines = []
    for err in exc.errors(include_url=False):
        where = ".".join(str(part) for part in err["loc"])
        if where:
            got = repr(err["input"])
            got = got if len(got) <= 80 else got[:77] + "..."
            lines.append(f"{where}: {err['msg']} (got {got})")
        else:
            lines.append(err["msg"])
    return "; ".join(lines)


def _feedback(response: Any, error: str) -> list[dict[str, Any]]:
    """The assistant turn, unchanged, then the error text for the model."""
    text = f"{TOOL_NAME} rejected your result: {error}. Fix this and call {TOOL_NAME} again."
    turns: list[dict[str, Any]] = []
    if response.content:
        turns.append({"role": "assistant", "content": response.content})
    calls = _tool_uses(response)
    if calls:
        # Every tool_use needs a tool_result in the next user turn.
        content = [
            {"type": "tool_result", "tool_use_id": block.id, "is_error": True, "content": text}
            for block in calls
        ]
    else:
        content = [{"type": "text", "text": text}]
    turns.append({"role": "user", "content": content})
    return turns


def _record_failure(
    trace: RunTrace,
    call: int,
    config: Config,
    email_id: str,
    raw_dir: Path,
    response: Any,
    error: str,
) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = raw_dir / f"{stamp}-{email_id}-call{call}.json"
    path.write_text(response.to_json(), encoding="utf-8")
    shown = _display_path(path)
    trace.errors.append({"call": call, "error": error, "raw": shown})
    log.warning(
        "call %d/%d failed validation: %s (raw response saved to %s)",
        call, config.max_calls, error, shown,
    )


def _stop(trace: RunTrace, reason: str, config: Config) -> None:
    trace.stop_reason = reason
    log.info(
        "stop=%s after %d/%d model calls (model=%s, prompt=%s)",
        reason, trace.model_calls, config.max_calls, trace.model, trace.prompt_version,
    )


def _display_path(path: Path) -> str:
    try:
        return str(path.resolve().relative_to(ROOT))
    except ValueError:
        return str(path)
