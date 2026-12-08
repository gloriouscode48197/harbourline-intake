"""Week 3 stand-in ticket service: a small local HTTP API (FastAPI).

No ticket system came with the assignment (docs/week-3-spec.md, decision 1),
so this is the sandbox the tools talk to. Swap in the real one if the course
adds it.

Access is limited to one customer, by two kinds of token:

  TICKET_TOKEN (in .env) is the only credential in the repo. On its own it
  reads nothing: its one scope is to ask for a task token for one ticket in
  the "training" project (POST /task-tokens).
  A task token is made for that ticket's customer. It can read and update
  that customer's tickets in "training", and nothing else: another customer's
  ticket is refused with 403 ticket_not_on_task, another project with 403
  forbidden, and billing with 403 for every token. It lasts one hour, lives
  only in memory, and is never written to disk.

Writes need an approval id. An update without one is refused with 428
approval_required: a second lock behind the tool's own check. The approval id
is stored on the ticket, and an update with an approval id that was already
applied does not write twice, so retrying a failed request is safe.

Tickets live in memory and are reset from data/sandbox/tickets.json each time
the app is created. A test switch (Faults) makes ticket updates fail with a
chosen status (such as 503 or 400) or answer slowly. It is set in code or on
the command line (scripts/ticket_sandbox.py), never over HTTP.

The token is never logged or returned. Uvicorn's access log is off.
"""

from __future__ import annotations

import json
import secrets
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

import uvicorn
from fastapi import Body, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError

ROOT = Path(__file__).resolve().parents[1]
TICKETS_PATH = ROOT / "data" / "sandbox" / "tickets.json"
BILLING_PATH = ROOT / "data" / "sandbox" / "billing.json"

# What each kind of token may do. No token in this repo has billing:read.
TOKEN_PROJECTS = frozenset({"training"})
BASE_SCOPES = frozenset({"task_tokens:issue"})
TASK_SCOPES = frozenset({"tickets:read", "tickets:update"})
TASK_TOKEN_SECONDS = 3600


@dataclass
class Faults:
    """The test switch. It applies to ticket updates (PATCH) only."""

    status: int | None = None     # e.g. 503 or 400; None means no forced failure
    remaining: int | None = None  # how many updates fail; None means every one
    delay_seconds: float = 0.0    # wait this long before handling each update

    def take(self) -> int | None:
        """The status to fail this update with, or None to handle it normally."""
        if self.status is None:
            return None
        if self.remaining is None:
            return self.status
        if self.remaining <= 0:
            return None
        self.remaining -= 1
        return self.status


@dataclass(frozen=True)
class Grant:
    """What one token may do: its scopes and, for a task token, its one customer."""

    scopes: frozenset[str]
    customer_id: str | None = None  # None for TICKET_TOKEN, which reaches no customer
    ticket_id: str | None = None
    expires_at: float | None = None


@dataclass
class SandboxState:
    """Everything the service holds. Tests read it directly to count attempts and writes."""

    tickets: dict[str, dict[str, Any]]
    billing: dict[str, dict[str, Any]]
    faults: Faults
    task_tokens: dict[str, Grant] = field(default_factory=dict)  # token -> what it may reach
    update_attempts: int = 0  # every update request received, failed or not
    writes: list[dict[str, Any]] = field(default_factory=list)  # every update that changed a ticket
    lock: threading.Lock = field(default_factory=threading.Lock)


class TaskTokenBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ticket_id: str = Field(min_length=1, max_length=20)


class UpdateBody(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    status: Literal["reply_approved", "closed"]
    note: str = Field(min_length=1, max_length=4000)
    approval_id: str | None = None


def _error(status_code: int, name: str, message: str) -> JSONResponse:
    return JSONResponse({"error": name, "message": message}, status_code=status_code)


def _describe(errors: list[Any]) -> str:
    """Field and problem only, never the value sent (it may hold customer text)."""
    return "; ".join(
        f"{'.'.join(str(p) for p in err.get('loc', ()) if p != 'body') or 'body'}: {err.get('msg')}"
        for err in errors
    )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def create_app(
    token: str,
    *,
    faults: Faults | None = None,
    tickets_path: Path = TICKETS_PATH,
    billing_path: Path = BILLING_PATH,
) -> FastAPI:
    """A fresh service with the seed tickets, accepting exactly this token."""
    if not token:
        raise ValueError("the sandbox needs a token: run python scripts/make_token.py")
    tickets = {t["ticket_id"]: t for t in json.loads(tickets_path.read_text(encoding="utf-8"))}
    for ticket in tickets.values():
        ticket.setdefault("notes", [])
        ticket.setdefault("approval_ids", [])
        ticket.setdefault("updated_at", None)
    state = SandboxState(
        tickets=tickets,
        billing=json.loads(billing_path.read_text(encoding="utf-8")),
        faults=faults or Faults(),
    )
    expected = token.encode("utf-8")

    app = FastAPI(title="Harbourline ticket sandbox", version="week-3",
                  description="Local stand-in ticket service. TICKET_TOKEN only issues task tokens; "
                              "a task token reaches one customer's tickets in 'training'.")
    app.state.sandbox = state

    @app.exception_handler(RequestValidationError)
    async def _bad_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return _error(400, "bad_request", _describe(exc.errors()))

    def grant(request: Request) -> Grant | None:
        scheme, _, given = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not given:
            return None
        if secrets.compare_digest(given.encode("utf-8"), expected):
            return Grant(scopes=BASE_SCOPES)
        with state.lock:
            task = state.task_tokens.get(given)
        if task is None or (task.expires_at is not None and time.time() >= task.expires_at):
            return None
        return task

    def ticket_or_error(ticket_id: str, caller: Grant) -> dict[str, Any] | JSONResponse:
        ticket = state.tickets.get(ticket_id)
        if ticket is None:
            return _error(404, "not_found", f"no ticket {ticket_id}")
        if ticket["project"] not in TOKEN_PROJECTS:
            return _error(403, "forbidden", "this token can only reach tickets in the training project")
        if ticket["customer_id"] != caller.customer_id:
            return _error(403, "ticket_not_on_task", "this ticket belongs to a customer outside this task")
        return ticket

    @app.post("/task-tokens")
    def issue_task_token(request: Request, payload: Any = Body(None)) -> Any:
        caller = grant(request)
        if caller is None:
            return _error(401, "unauthorized", "missing or unknown token")
        if "task_tokens:issue" not in caller.scopes:
            return _error(403, "forbidden", "this token cannot issue task tokens")
        try:
            body = TaskTokenBody.model_validate(payload)
        except ValidationError as exc:
            return _error(400, "bad_request", _describe(exc.errors()))
        with state.lock:
            ticket = state.tickets.get(body.ticket_id)
            if ticket is None:
                return _error(404, "not_found", f"no ticket {body.ticket_id}")
            if ticket["project"] not in TOKEN_PROJECTS:
                return _error(403, "forbidden", "task tokens are only issued for the training project")
            issued = secrets.token_urlsafe(32)
            expires = time.time() + TASK_TOKEN_SECONDS
            state.task_tokens[issued] = Grant(scopes=TASK_SCOPES, customer_id=ticket["customer_id"],
                                              ticket_id=body.ticket_id, expires_at=expires)
        return {"token": issued, "ticket_id": body.ticket_id, "customer_id": ticket["customer_id"],
                "expires_at": datetime.fromtimestamp(expires, timezone.utc).isoformat(timespec="seconds")}

    @app.get("/health")
    def health() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/tickets/{ticket_id}")
    def get_ticket(ticket_id: str, request: Request) -> Any:
        caller = grant(request)
        if caller is None:
            return _error(401, "unauthorized", "missing or unknown token")
        if "tickets:read" not in caller.scopes:
            return _error(403, "forbidden", "this token cannot read tickets")
        with state.lock:
            found = ticket_or_error(ticket_id, caller)
            return found if isinstance(found, JSONResponse) else {"ticket": json.loads(json.dumps(found))}

    @app.patch("/tickets/{ticket_id}")
    def update_ticket(ticket_id: str, request: Request, payload: Any = Body(None)) -> Any:
        with state.lock:
            state.update_attempts += 1
            forced = state.faults.take()
            delay = state.faults.delay_seconds
        if delay:
            time.sleep(delay)
        if forced is not None:
            return _error(forced, "sandbox_unavailable" if forced == 503 else "forced_failure",
                          f"test switch: this update fails with {forced}")
        caller = grant(request)
        if caller is None:
            return _error(401, "unauthorized", "missing or unknown token")
        if "tickets:update" not in caller.scopes:
            return _error(403, "forbidden", "this token cannot update tickets")
        with state.lock:  # whose ticket it is comes before anything about the request body
            scoped = ticket_or_error(ticket_id, caller)
        if isinstance(scoped, JSONResponse):
            return scoped
        try:
            body = UpdateBody.model_validate(payload)
        except ValidationError as exc:
            return _error(400, "bad_request", _describe(exc.errors()))
        if not body.approval_id:
            return _error(428, "approval_required", "a ticket update needs an approval id")
        with state.lock:
            found = ticket_or_error(ticket_id, caller)
            if isinstance(found, JSONResponse):
                return found
            if body.approval_id in found["approval_ids"]:
                return {"ticket": json.loads(json.dumps(found)), "duplicate": True}
            at = _now()
            found["status"] = body.status
            found["notes"].append({"at": at, "approval_id": body.approval_id, "note": body.note})
            found["approval_ids"].append(body.approval_id)
            found["updated_at"] = at
            state.writes.append({"at": at, "ticket_id": ticket_id, "status": body.status,
                                 "approval_id": body.approval_id})
            return {"ticket": json.loads(json.dumps(found)), "duplicate": False}

    @app.get("/billing/{customer_id}")
    def billing(customer_id: str, request: Request) -> Any:
        caller = grant(request)
        if caller is None:
            return _error(401, "unauthorized", "missing or unknown token")
        if "billing:read" not in caller.scopes:
            return _error(403, "forbidden", "this token has no billing scope")
        record = state.billing.get(customer_id)  # reachable only by a token with billing:read
        return record if record is not None else _error(404, "not_found", "no billing record")

    return app


@contextmanager
def running(app: FastAPI, host: str = "127.0.0.1", port: int = 0) -> Iterator[str]:
    """Serve the app over real HTTP in a background thread; yields its base URL.

    Port 0 picks a free port. The server stops when the block ends.
    """
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning",
                                           access_log=False, lifespan="off"))
    thread = threading.Thread(target=server.run, name="ticket-sandbox", daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if not thread.is_alive() or time.monotonic() > deadline:
            raise RuntimeError("the ticket sandbox did not start")
        time.sleep(0.01)
    bound = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield f"http://{host}:{bound}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)
