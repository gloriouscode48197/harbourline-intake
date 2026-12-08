"""Week 3 audit log: one JSON line per tool call.

Each line holds:
  ts, run_id, tool      when, which run, which tool
  args                  the arguments, with customer free text redacted
  latency_ms            how long the call took, retries included
  outcome               "ok", or the named error the tool returned
  detail                optional: the HTTP attempts of a ticket call, the
                        search mode and evidence, a search timeout and its
                        keyword fallback

Redaction:
  free text           query, note, email, reason, message become
                      "[redacted: N chars]" (they hold customer text)
  approval record     only its approval_id is kept
  everything else     kept as given: policy numbers, ticket ids, statuses,
                      customer ids, the approval id
  tokens              never passed in. As a last check, a line containing a
                      known token is refused with an error, never written.

The file is runs/week-3/audit.jsonl by default (AUDIT_LOG_PATH). Lines are
appended. Tests point AUDIT_LOG_PATH at a temporary file.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

FREE_TEXT_ARGS = frozenset({"query", "note", "email", "reason", "message"})


def redact(args: dict[str, Any]) -> dict[str, Any]:
    """The arguments as they may be logged."""
    out: dict[str, Any] = {}
    for key, value in args.items():
        if key in FREE_TEXT_ARGS and isinstance(value, str):
            out[key] = f"[redacted: {len(value)} chars]"
        elif key == "approval":
            approval_id = value.get("approval_id") if isinstance(value, dict) else getattr(
                value, "approval_id", None)
            out[key] = None if value is None else {"approval_id": approval_id}
        else:
            out[key] = value
    return out


class TokenInAuditLine(RuntimeError):
    """A line about to be written contains a token. Nothing was written."""


class AuditLog:
    """Appends audit lines to a file and keeps this run's lines in memory."""

    def __init__(self, path: Path | str | None, secrets: Callable[[], Iterable[str]] = lambda: ()):
        self.path = Path(path) if path is not None else None
        self._secrets = secrets
        self.lines: list[dict[str, Any]] = []

    def write(self, *, run_id: str, tool: str, args: dict[str, Any], latency_ms: int, outcome: str,
              detail: dict[str, Any] | None = None) -> dict[str, Any]:
        line: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "run_id": run_id,
            "tool": tool,
            "args": redact(args),
            "latency_ms": latency_ms,
            "outcome": outcome,
        }
        if detail:
            line["detail"] = detail
        text = json.dumps(line, ensure_ascii=False, default=str)
        if any(secret and secret in text for secret in self._secrets()):
            raise TokenInAuditLine(f"refused to write an audit line for {tool}: it contains a token")
        self.lines.append(json.loads(text))
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as out:
                out.write(text + "\n")
        return line
