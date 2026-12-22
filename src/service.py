"""Week 4: the intake pilot as a small web service (FastAPI).

  GET  /health                 {status, version, prompt_version}. No token, no model call, no index.
  POST /tasks                  {ticket_id, email}: runs the graph to its first pause and
                               returns the draft for a person to review
  GET  /tasks/{task_id}        where the task is now
  POST /tasks/{task_id}/approve  {reviewer, reason?}: a person approves; the ticket is updated
  POST /tasks/{task_id}/reject   {reviewer, reason?}: a person rejects; nothing is written

Every endpoint except /health needs the header X-Service-Token, compared in
constant time with SERVICE_TOKEN. With SERVICE_TOKEN unset, they all answer 503.

Each task gets its own Toolbox (its own task token, reaching one customer) and
the week 3 graph with all four email categories. Paused tasks live in memory
only: a restart or a redeploy loses them (the docs say so). The email text is
never logged or returned; responses carry the draft, evidence, citations and
the proposed ticket note. update_ticket still needs a person's approval id.
"""

from __future__ import annotations

import logging
import secrets
import tempfile
import threading
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from fastapi import Depends, FastAPI, Header, HTTPException
from langgraph.types import Command
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from graph import ALL_CATEGORIES, build_graph, new_task, thread
from intake import Config
from retrieval import RetrievalConfig, RetrievalResult, retrieve
from tools import AgentConfig, Approval, Toolbox, ToolError

ROOT = Path(__file__).resolve().parents[1]
log = logging.getLogger("harbourline.service")

MAX_TASKS = 200          # paused and finished tasks kept in memory; the oldest go first
MAX_EMAIL_CHARS = 20_000


class ServiceSettings(BaseSettings):
    """The service's own secret, from the environment or .env."""

    model_config = SettingsConfigDict(env_file=ROOT / ".env", env_file_encoding="utf-8",
                                      env_ignore_empty=True, extra="ignore")

    service_token: SecretStr | None = None


class NewTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ticket_id: str = Field(pattern=r"^T-\d{4}$")
    email: str = Field(min_length=1, max_length=MAX_EMAIL_CHARS)


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reviewer: str = Field(min_length=1, max_length=100)
    reason: str | None = Field(default=None, max_length=500)


@dataclass
class Task:
    task_id: str
    ticket_id: str
    tools: Toolbox
    graph: Any
    cfg: dict[str, Any]
    lock: threading.Lock


def status_of(snapshot: Any) -> str:
    """awaiting_approval | needs_policy_number | updated | rejected | escalated | needs_policy | running."""
    if tuple(snapshot.next) == ("approval",):
        return "awaiting_approval"
    if tuple(snapshot.next) == ("ask_for_policy",):
        return "needs_policy_number"
    status = snapshot.values.get("status") or "running"
    return {"ticket_updated": "updated"}.get(status, status)


def view(task: Task) -> dict[str, Any]:
    """What a caller sees: never the email text, never a token."""
    snapshot = task.graph.get_state(task.cfg)
    v = snapshot.values
    draft = v.get("draft") or {}
    intake = v.get("intake") or {}
    escalation = v.get("escalation") or None
    message_to_customer = None
    if tuple(snapshot.next) == ("ask_for_policy",):
        for payload in [i.value for t in snapshot.tasks for i in t.interrupts]:
            message_to_customer = (payload or {}).get("message_to_customer")
    elif draft:
        message_to_customer = draft.get("customer_message")
    ticket = v.get("ticket") or None
    return {
        "task_id": task.task_id,
        "ticket_id": task.ticket_id,
        "status": status_of(snapshot),
        "category": intake.get("category"),
        "evidence": draft.get("evidence"),
        "citations": draft.get("citations") or [],
        "message_to_customer": message_to_customer,
        "agent_note": draft.get("agent_note"),
        "proposed_ticket_note": (v.get("proposed_ticket") or {}).get("note"),
        "decision": v.get("decision"),
        "approval_id": v.get("approval_id"),
        "ticket_status": ticket.get("status") if isinstance(ticket, dict) else None,
        "escalation": ({"reason": escalation.get("reason"), "message": escalation.get("message")}
                       if isinstance(escalation, dict) else None),
    }


def create_service(
    *,
    agent_config: AgentConfig,
    model_config: Config | None = None,
    retrieval_config: RetrievalConfig | None = None,
    service_token: str | None = None,
    version: str = "local",
    retrieve_fn: Callable[..., RetrievalResult] = retrieve,
    client_for: Callable[[], Any] | None = None,
    raw_dir: Path | None = None,
) -> FastAPI:
    """The app. scripts/serve.py passes the real settings; tests pass fakes and a local sandbox."""
    model_config = model_config or Config()
    raw_dir = raw_dir or Path(tempfile.mkdtemp(prefix="harbourline-raw-"))
    tasks: OrderedDict[str, Task] = OrderedDict()
    tasks_lock = threading.Lock()
    app = FastAPI(title="Harbourline intake pilot", version=version,
                  description="Drafts replies to support emails for a person to approve. Sends nothing.")

    def require_token(x_service_token: str | None = Header(default=None)) -> None:
        if not service_token:
            raise HTTPException(503, "SERVICE_TOKEN is not set on the server")
        if not x_service_token or not secrets.compare_digest(x_service_token.encode(), service_token.encode()):
            raise HTTPException(401, "missing or wrong X-Service-Token")

    def get_task(task_id: str) -> Task:
        with tasks_lock:
            task = tasks.get(task_id)
        if task is None:
            raise HTTPException(404, "no such task (tasks live in memory and are lost on restart)")
        return task

    def run(task: Task, payload: Any) -> None:
        try:
            task.graph.invoke(payload, task.cfg)
        except Exception as exc:  # never echo the email; the type is enough to find it in the trace
            log.error("task %s failed: %s", task.task_id, type(exc).__name__)
            raise HTTPException(500, f"the task failed ({type(exc).__name__})") from None

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "version": version, "prompt_version": agent_config.prompt_version}

    @app.post("/tasks", status_code=201, dependencies=[Depends(require_token)])
    def start(body: NewTask) -> dict[str, Any]:
        tools = Toolbox(agent_config, retrieve_fn=retrieve_fn, retrieval_config=retrieval_config)
        scope = tools.start_task(body.ticket_id)
        if isinstance(scope, ToolError):
            tools.close()
            code = (404 if scope.error == "not_found" else
                    502 if scope.error in ("unauthorized", "timeout", "sandbox_unavailable", "sandbox_unreachable",
                                           "sandbox_error") else 400)
            raise HTTPException(code, {"error": scope.error, "message": scope.message})
        graph = build_graph(tools, model_config=model_config,
                            client=client_for() if client_for else None,
                            raw_dir=raw_dir, categories=ALL_CATEGORIES)
        state = new_task("(service request)", scope, email_text=body.email)
        task = Task(task_id=state["run_id"] or f"run-{uuid.uuid4().hex[:12]}", ticket_id=body.ticket_id,
                    tools=tools, graph=graph, cfg=thread(state["run_id"]), lock=threading.Lock())
        with tasks_lock:
            tasks[task.task_id] = task
            while len(tasks) > MAX_TASKS:
                _, old = tasks.popitem(last=False)
                old.tools.close()
        with task.lock:
            run(task, state)
            return view(task)

    @app.get("/tasks/{task_id}", dependencies=[Depends(require_token)])
    def show(task_id: str) -> dict[str, Any]:
        return view(get_task(task_id))

    def decide(task_id: str, body: Decision, decision: str) -> dict[str, Any]:
        task = get_task(task_id)
        with task.lock:
            if status_of(task.graph.get_state(task.cfg)) != "awaiting_approval":
                raise HTTPException(409, "this task is not waiting for approval")
            if decision == "approve":
                answer = {"decision": "approve",
                          "approval": Approval.new(task.ticket_id, decided_by=body.reviewer).model_dump()}
            else:
                answer = {"decision": "reject", "decided_by": body.reviewer, "reason": body.reason}
            run(task, Command(resume=answer))
            return view(task)

    @app.post("/tasks/{task_id}/approve", dependencies=[Depends(require_token)])
    def approve(task_id: str, body: Decision) -> dict[str, Any]:
        return decide(task_id, body, "approve")

    @app.post("/tasks/{task_id}/reject", dependencies=[Depends(require_token)])
    def reject(task_id: str, body: Decision) -> dict[str, Any]:
        return decide(task_id, body, "reject")

    return app
