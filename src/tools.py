"""Week 3 tools: lookup_customer, search_policy and update_ticket.

Each tool checks its typed inputs before doing anything, then returns either
an ok result or a ToolError with a name. A tool problem is never raised and
never swallowed: it comes back as a value, so the graph can take an edge on it.

The positional arguments are the ones in the spec. The keyword-only ones after
the * come from the task state (the graph passes them), never from a model:

  lookup_customer(policy_number, *, task_policy_number, task_customer_id=None)
      ok                  the customer record (customers file)
      invalid_input       not a policy number (HM-12345 or HM-12345-67)
      policy_not_on_task  not the policy number on this task: refused before
                          the customers file is read, so nothing comes back.
                          Also when the number belongs to a customer other
                          than the task's (task_customer_id, from the task
                          token): refused, and the record is not returned.
      unknown_policy      no customer has this exact number. Never a "close" match.

  search_policy(query, *, customer_id)
      the week 2 retrieve() as this customer, then the week 2 "missing"
      cut-off: evidence "found" with the handbook passages that reach it, or
      evidence "missing". The search result is kept for week 2 answer().
      search_failed       the search could not run (no index, no key, ...)

  start_task(ticket_id)     (not a model tool: run once when the task starts)
      Swaps TICKET_TOKEN for a task token from the ticket service. The task
      token reaches only this ticket's customer; the Toolbox keeps it in
      memory and the tools below use it.

  update_ticket(ticket_id, status, note, *, approval)
      The only function in the repo that writes to a ticket.
      approval_required   no approval record with an approval id (checked
                          first, before any other check or any HTTP call)
      task_not_started    start_task has not run, so there is no task token
      ticket_not_on_task  not this task's ticket: refused here before any
                          HTTP call, and by the ticket service as well
      approval_mismatch   the approval is for a different ticket
      sandbox_unavailable 503 twice: the first 503 is retried once, never more
      bad_request         400 from the service: never retried
      timeout             no answer within SANDBOX_TIMEOUT_SECONDS: not
                          retried, because the write may have landed
      unauthorized / forbidden / not_found / sandbox_unreachable / sandbox_error

Every call to start_task, lookup_customer, search_policy, update_ticket and
get_ticket writes one audit line (src/audit.py): tool name, redacted args,
latency, outcome. A search that takes longer than SEARCH_TIMEOUT_SECONDS is
recorded as a timeout and run again as keyword-only search (no OpenAI call,
no reranker); the result says so in "fallback".

Neither token (TICKET_TOKEN from .env, or the task token) is ever put in a
result, an error message, a log line or an audit line.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict

from audit import AuditLog
from intake import _summarize
from retrieval import (
    AccessError,
    Mode,
    RetrievalConfig,
    RetrievalResult,
    clears_cutoff,
    default_index,
    cutoff_is_set,
    cutoffs,
    retrieve,
)

ROOT = Path(__file__).resolve().parents[1]
CUSTOMERS_PATH = ROOT / "data" / "customers.json"
AUDIT_LOG_PATH = ROOT / "runs" / "week-3" / "audit.jsonl"

POLICY_NUMBER = r"^HM-\d{5}(-\d{2})?$"
TICKET_ID = r"^T-\d{4}$"
APPROVAL_ID = r"^apr-[0-9a-f]{32}$"
MAX_UPDATE_ATTEMPTS = 2  # the first try plus one retry, and only after a 503

log = logging.getLogger("harbourline.tools")


class AgentConfig(BaseSettings):
    """Week 3 settings, read from environment variables or .env at the repo root."""

    model_config = SettingsConfigDict(
        env_file=ROOT / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
    )

    # A secret: pydantic shows it as '**********' if it is ever printed.
    ticket_token: SecretStr | None = None
    sandbox_url: str = "http://127.0.0.1:8765"
    sandbox_timeout_seconds: float = Field(default=5.0, gt=0)
    # A search slower than this is recorded as a timeout and rerun as keyword-only search.
    search_timeout_seconds: float = Field(default=30.0, gt=0)
    # Where tool calls are logged, one JSON line each. Tests point this at a temp file.
    audit_log_path: Path = AUDIT_LOG_PATH
    # Claude calls allowed in one run, across every node. Past it, the run escalates.
    step_budget: int = Field(default=8, ge=1)
    # How many times the graph asks a person for a corrected policy number.
    max_policy_corrections: int = Field(default=2, ge=0)
    # Week 4: which answer prompt the draft step uses (prompts/answer_<v>.md). v1 keeps week 3
    # as it was; v2 uses the plan and keeps agent notes out of the reply; v3 is v2 that mentions
    # no plan but the customer's own. Rolling back = set the previous version.
    prompt_version: Literal["v1", "v2", "v3"] = "v1"


# ------------------------------------------------------------------ results

ErrorName = Literal[
    "invalid_input",
    "policy_not_on_task",
    "unknown_policy",
    "customers_unavailable",
    "search_failed",
    "access_violation",
    "approval_required",
    "approval_mismatch",
    "task_not_started",
    "ticket_not_on_task",
    "unauthorized",
    "forbidden",
    "not_found",
    "bad_request",
    "timeout",
    "sandbox_unavailable",
    "sandbox_unreachable",
    "sandbox_error",
]


class ToolError(BaseModel):
    """A named error, returned (not raised) so the graph can act on it."""

    model_config = ConfigDict(extra="forbid")

    ok: Literal[False] = False
    tool: Literal["lookup_customer", "search_policy", "update_ticket", "get_ticket", "start_task"]
    error: ErrorName
    message: str
    attempts: int = 0  # HTTP requests sent (update_ticket only)


class Customer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    customer_id: str
    name: str
    policy_number: str
    plan: str
    status: Literal["active", "inactive"]


class LookupOk(BaseModel):
    ok: Literal[True] = True
    customer: Customer


class Passage(BaseModel):
    chunk_id: str
    title: str | None
    score: float
    text: str


class SearchOk(BaseModel):
    ok: Literal[True] = True
    evidence: Literal["found", "missing"]
    passages: list[Passage]
    mode: str
    result: RetrievalResult  # the full week 2 search result, for answer()
    # Set when the normal search timed out and keyword-only search ran instead.
    fallback: dict[str, Any] | None = None


class TaskScope(BaseModel):
    """What this task's token may reach. The token itself is not in here."""

    ticket_id: str
    customer_id: str
    expires_at: str
    run_id: str | None = None


class Ticket(BaseModel):
    model_config = ConfigDict(extra="ignore")

    ticket_id: str
    project: str
    customer_id: str
    subject: str
    status: str
    notes: list[dict[str, Any]] = []
    approval_ids: list[str] = []
    updated_at: str | None = None


class TicketOk(BaseModel):
    ok: Literal[True] = True
    ticket: Ticket
    attempts: int
    duplicate: bool  # the service had already applied this approval id; nothing new written


# ------------------------------------------------------------------- inputs


class LookupCustomerInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    policy_number: str = Field(pattern=POLICY_NUMBER)


class SearchPolicyInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    query: str = Field(min_length=1, max_length=4000)


class UpdateTicketInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    ticket_id: str = Field(pattern=TICKET_ID)
    status: Literal["reply_approved", "closed"]
    note: str = Field(min_length=1, max_length=4000)


class Approval(BaseModel):
    """What a person's "approve" produces. The graph keeps it on the task state."""

    model_config = ConfigDict(extra="forbid")

    approval_id: str = Field(pattern=APPROVAL_ID)
    ticket_id: str
    decision: Literal["approve"]
    decided_by: str = Field(min_length=1)
    decided_at: str

    @classmethod
    def new(cls, ticket_id: str, decided_by: str) -> Approval:
        return cls(approval_id=f"apr-{uuid.uuid4().hex}", ticket_id=ticket_id, decision="approve",
                   decided_by=decided_by,
                   decided_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))


# -------------------------------------------------------------------- tools

_KEY_LIKE = re.compile(r"\b(sk|key|tok)-[A-Za-z0-9_\-*]{6,}")


def _safe(text: str, limit: int = 300) -> str:
    """An error text that is safe to return: key-like strings masked, length capped."""
    text = _KEY_LIKE.sub("[redacted]", text)
    return text if len(text) <= limit else text[: limit - 3] + "..."


class Toolbox:
    """The three tools, sharing one config, one HTTP client and one customers file."""

    def __init__(
        self,
        config: AgentConfig | None = None,
        *,
        http: httpx.Client | None = None,
        customers_path: Path = CUSTOMERS_PATH,
        retrieve_fn: Callable[..., RetrievalResult] = retrieve,
        retrieval_config: RetrievalConfig | None = None,
        search_mode: Mode = "hybrid_rerank",
        run_id: str | None = None,
        audit: AuditLog | None = None,
    ):
        self.config = config or AgentConfig()
        self.run_id = run_id or f"run-{uuid.uuid4().hex[:12]}"
        self.audit = audit or AuditLog(self.config.audit_log_path, secrets=self._secret_values)
        self._detail: dict[str, Any] = {}
        self.http = http or httpx.Client(timeout=self.config.sandbox_timeout_seconds)
        self.customers_path = customers_path
        self.retrieve_fn = retrieve_fn
        self.retrieval_config = retrieval_config
        self.search_mode = search_mode
        self.task: TaskScope | None = None
        self._task_token: SecretStr | None = None

    def close(self) -> None:
        self.http.close()

    # ------------------------------------------- the public, audited calls
    # Each writes exactly one audit line, whatever happens inside.

    def start_task(self, ticket_id: str) -> TaskScope | ToolError:
        """Swap TICKET_TOKEN for a task token that reaches only this ticket's customer."""
        return self._audited("start_task", {"ticket_id": ticket_id}, lambda: self._start_task(ticket_id))

    def lookup_customer(
        self, policy_number: str, *, task_policy_number: str, task_customer_id: str | None = None
    ) -> LookupOk | ToolError:
        return self._audited(
            "lookup_customer",
            {"policy_number": policy_number, "task_policy_number": task_policy_number,
             "task_customer_id": task_customer_id},
            lambda: self._lookup_customer(policy_number, task_policy_number=task_policy_number,
                                          task_customer_id=task_customer_id))

    def search_policy(self, query: str, *, customer_id: str) -> SearchOk | ToolError:
        return self._audited("search_policy", {"query": query, "customer_id": customer_id},
                             lambda: self._search_policy(query, customer_id=customer_id))

    def update_ticket(
        self, ticket_id: str, status: str, note: str, *, approval: Approval | dict[str, Any] | None
    ) -> TicketOk | ToolError:
        return self._audited(
            "update_ticket",
            {"ticket_id": ticket_id, "status": status, "note": note, "approval": approval},
            lambda: self._update_ticket(ticket_id, status, note, approval=approval))

    def get_ticket(self, ticket_id: str) -> Ticket | ToolError:
        """Read one ticket (for showing before and after). Not offered to a model."""
        return self._audited("get_ticket", {"ticket_id": ticket_id}, lambda: self._get_ticket(ticket_id))

    def _audited(self, tool: str, args: dict[str, Any], call: Callable[[], Any]) -> Any:
        self._detail = {}
        started = time.perf_counter()
        result = call()
        detail = dict(self._detail)
        if isinstance(result, ToolError):
            outcome = result.error
            # An invalid_input message may quote the input (customer text), so it is not logged.
            detail["message"] = ("(not logged: may quote the input)" if result.error == "invalid_input"
                                 else result.message)
        else:
            outcome = "ok"
        self.audit.write(run_id=self.run_id, tool=tool, args=args,
                         latency_ms=round((time.perf_counter() - started) * 1000),
                         outcome=outcome, detail=detail or None)
        return result

    def _secret_values(self) -> list[str]:
        values = []
        if self.config.ticket_token is not None:
            values.append(self.config.ticket_token.get_secret_value())
        if self._task_token is not None:
            values.append(self._task_token.get_secret_value())
        return values

    # --------------------------------------- start_task (not a model tool)

    def _start_task(self, ticket_id: str) -> TaskScope | ToolError:
        if self.config.ticket_token is None:
            return ToolError(tool="start_task", error="unauthorized",
                             message="TICKET_TOKEN is not set in .env (python scripts/make_token.py)")
        try:
            response = self.http.post(
                self._url("/task-tokens"), json={"ticket_id": ticket_id},
                headers={"Authorization": f"Bearer {self.config.ticket_token.get_secret_value()}"},
                timeout=self.config.sandbox_timeout_seconds)
        except httpx.TimeoutException:
            return ToolError(tool="start_task", error="timeout", attempts=1,
                             message=f"no answer within {self.config.sandbox_timeout_seconds}s")
        except httpx.TransportError as exc:
            return ToolError(tool="start_task", error="sandbox_unreachable", attempts=1,
                             message=f"could not reach the ticket service: {type(exc).__name__}")
        if not response.is_success:
            return ToolError(tool="start_task", error=_error_name(response), attempts=1,
                             message=_server_message(response))
        data = response.json()
        self._task_token = SecretStr(data["token"])
        self.task = TaskScope(ticket_id=data["ticket_id"], customer_id=data["customer_id"],
                              expires_at=data["expires_at"], run_id=self.run_id)
        return self.task

    # ---------------------------------------------------------- lookup_customer

    def _lookup_customer(
        self, policy_number: str, *, task_policy_number: str, task_customer_id: str | None = None
    ) -> LookupOk | ToolError:
        try:
            args = LookupCustomerInput.model_validate({"policy_number": policy_number})
        except ValidationError as exc:
            return ToolError(tool="lookup_customer", error="invalid_input", message=_summarize(exc))
        if args.policy_number != task_policy_number:
            # Refused before the customers file is opened: nothing about anyone comes back.
            return ToolError(tool="lookup_customer", error="policy_not_on_task",
                             message="this policy number is not the one on this task; lookup refused")
        try:
            raw = json.loads(self.customers_path.read_text(encoding="utf-8"))
            records = [Customer.model_validate(item) for item in raw]
        except (OSError, ValueError) as exc:
            return ToolError(tool="lookup_customer", error="customers_unavailable",
                             message=_safe(f"could not read the customers file: {type(exc).__name__}"))
        for record in records:
            if record.policy_number == args.policy_number:  # exact match only
                if task_customer_id is not None and record.customer_id != task_customer_id:
                    return ToolError(tool="lookup_customer", error="policy_not_on_task",
                                     message="this policy number belongs to a customer outside this task; "
                                             "lookup refused")
                return LookupOk(customer=record)
        return ToolError(tool="lookup_customer", error="unknown_policy",
                         message="no customer has this policy number; ask the customer to confirm it")

    # ------------------------------------------------------------ search_policy

    def _search_policy(self, query: str, *, customer_id: str) -> SearchOk | ToolError:
        try:
            args = SearchPolicyInput.model_validate({"query": query})
        except ValidationError as exc:
            return ToolError(tool="search_policy", error="invalid_input", message=_summarize(exc))
        config = self.retrieval_config or RetrievalConfig()
        cut = cutoffs(config)
        if not cutoff_is_set(self.search_mode, cut):
            return ToolError(tool="search_policy", error="search_failed",
                             message=f"no 'missing' cut-off set for mode {self.search_mode}: set MIN_SCORE_* in .env")
        fallback: dict[str, Any] | None = None
        try:
            result = self._retrieve_with_timeout(args.query, customer_id, self.search_mode)
        except SearchTimedOut:
            seconds = self.config.search_timeout_seconds
            fallback = {"reason": "timeout", "from_mode": self.search_mode, "to_mode": "keyword",
                        "after_seconds": seconds}
            log.warning("search_policy: %s search took longer than %ss; falling back to keyword search",
                        self.search_mode, seconds)
            if not cutoff_is_set("keyword", cut):
                return ToolError(tool="search_policy", error="search_failed",
                                 message=f"{self.search_mode} search timed out after {seconds}s and no "
                                         "keyword cut-off is set (MIN_SCORE_KEYWORD) for the fallback")
            try:
                result = self.retrieve_fn(args.query, customer_id, k=5, mode="keyword")
            except Exception as exc:  # returned as a named error, never swallowed
                return ToolError(tool="search_policy", error="search_failed",
                                 message=_safe(f"keyword fallback failed: {type(exc).__name__}: {exc}"))
        except AccessError as exc:
            return ToolError(tool="search_policy", error="access_violation", message=_safe(str(exc)))
        except Exception as exc:  # returned as a named error, never swallowed
            return ToolError(tool="search_policy", error="search_failed",
                             message=_safe(f"{type(exc).__name__}: {exc}"))
        # Week 2 rule: only current handbook clauses that reach the cut-off count as evidence.
        passages = [
            Passage(chunk_id=hit.chunk_id, title=hit.title, score=hit.score, text=hit.text)
            for hit in result.hits
            if hit.clause_id is not None and not hit.superseded_by
            and clears_cutoff(hit.scores, result.mode, cut)
        ]
        self._detail = {"mode": result.mode, "evidence": "found" if passages else "missing",
                        "passages": [p.chunk_id for p in passages], **({"fallback": fallback} if fallback else {})}
        return SearchOk(evidence="found" if passages else "missing", passages=passages,
                        mode=result.mode, result=result, fallback=fallback)

    def _retrieve_with_timeout(self, query: str, customer_id: str, mode: Mode) -> RetrievalResult:
        """Run the search, but give up waiting after SEARCH_TIMEOUT_SECONDS (raises SearchTimedOut).

        The slow search cannot be stopped; it finishes in a background thread and
        its result is ignored. Keyword search is fast and runs without a timer.
        """
        if mode == "keyword":
            return self.retrieve_fn(query, customer_id, k=5, mode=mode)
        if self.retrieve_fn is retrieve:
            default_index()  # open the index here, so a fallback never opens it a second time
        box: dict[str, Any] = {}
        done = threading.Event()

        def work() -> None:
            try:
                box["result"] = self.retrieve_fn(query, customer_id, k=5, mode=mode)
            except BaseException as exc:  # handed back to the caller below
                box["error"] = exc
            finally:
                done.set()

        threading.Thread(target=work, name="search_policy", daemon=True).start()
        if not done.wait(self.config.search_timeout_seconds):
            raise SearchTimedOut(mode)
        if "error" in box:
            raise box["error"]
        return box["result"]

    # ------------------------------------------------------------ update_ticket

    def _update_ticket(
        self,
        ticket_id: str,
        status: str,
        note: str,
        *,
        approval: Approval | dict[str, Any] | None,
    ) -> TicketOk | ToolError:
        # 1. The gate, before anything else.
        if approval is None or (isinstance(approval, dict) and not approval.get("approval_id")):
            return ToolError(tool="update_ticket", error="approval_required",
                             message="no approval id on the task state; a person must approve first")
        try:
            approved = approval if isinstance(approval, Approval) else Approval.model_validate(approval)
        except ValidationError as exc:
            return ToolError(tool="update_ticket", error="approval_required",
                             message=f"the approval record is not valid: {_summarize(exc)}")
        # 2. The inputs.
        try:
            args = UpdateTicketInput.model_validate({"ticket_id": ticket_id, "status": status, "note": note})
        except ValidationError as exc:
            return ToolError(tool="update_ticket", error="invalid_input", message=_summarize(exc))
        scope_error = self._scope_error("update_ticket", args.ticket_id)
        if scope_error is not None:
            return scope_error
        if approved.ticket_id != args.ticket_id:
            return ToolError(tool="update_ticket", error="approval_mismatch",
                             message=f"the approval is for ticket {approved.ticket_id}, not {args.ticket_id}")

        # 3. The write: one retry, and only after a 503.
        body = {"status": args.status, "note": args.note, "approval_id": approved.approval_id}
        attempts = 0
        tries: list[dict[str, Any]] = []
        self._detail = {"attempts": tries}
        while True:
            attempts += 1
            started = time.perf_counter()
            try:
                response = self.http.patch(self._url(f"/tickets/{args.ticket_id}"), json=body,
                                           headers=self._auth(),
                                           timeout=self.config.sandbox_timeout_seconds)
            except httpx.TimeoutException:
                tries.append({"attempt": attempts, "result": "timeout",
                              "ms": round((time.perf_counter() - started) * 1000)})
                log.warning("update_ticket %s attempt %d: timeout after %.1fs (not retried)",
                            args.ticket_id, attempts, self.config.sandbox_timeout_seconds)
                return ToolError(tool="update_ticket", error="timeout", attempts=attempts,
                                 message=f"no answer within {self.config.sandbox_timeout_seconds}s; "
                                         "the write may or may not have landed")
            except httpx.TransportError as exc:
                tries.append({"attempt": attempts, "result": "unreachable"})
                return ToolError(tool="update_ticket", error="sandbox_unreachable", attempts=attempts,
                                 message=_safe(f"could not reach the ticket service: {type(exc).__name__}"))
            ms = round((time.perf_counter() - started) * 1000)
            log.info("update_ticket %s attempt %d: HTTP %d in %d ms",
                     args.ticket_id, attempts, response.status_code, ms)
            retry = response.status_code == 503 and attempts < MAX_UPDATE_ATTEMPTS
            tries.append({"attempt": attempts, "result": f"HTTP {response.status_code}", "ms": ms,
                          **({"then": "retry once"} if retry else {})})
            if retry:
                continue
            break

        if response.is_success:
            data = response.json()
            return TicketOk(ticket=Ticket.model_validate(data["ticket"]), attempts=attempts,
                            duplicate=bool(data.get("duplicate")))
        return ToolError(tool="update_ticket", error=_error_name(response),
                         attempts=attempts, message=_server_message(response))

    # ------------------------------------------------- not a tool: read a ticket

    def _get_ticket(self, ticket_id: str) -> Ticket | ToolError:
        scope_error = self._scope_error("get_ticket", ticket_id)
        if scope_error is not None:
            return scope_error
        try:
            response = self.http.get(self._url(f"/tickets/{ticket_id}"), headers=self._auth(),
                                     timeout=self.config.sandbox_timeout_seconds)
        except httpx.TimeoutException:
            return ToolError(tool="get_ticket", error="timeout", attempts=1, message="ticket read timed out")
        except httpx.TransportError as exc:
            return ToolError(tool="get_ticket", error="sandbox_unreachable", attempts=1,
                             message=f"could not reach the ticket service: {type(exc).__name__}")
        if response.is_success:
            return Ticket.model_validate(response.json()["ticket"])
        return ToolError(tool="get_ticket", error=_error_name(response), attempts=1,
                         message=_server_message(response))

    def _url(self, path: str) -> str:
        return self.config.sandbox_url.rstrip("/") + path

    def _scope_error(self, tool: str, ticket_id: str) -> ToolError | None:
        """The tool-side half of the scope: only this task's ticket, and only with a task token."""
        if self.task is None or self._task_token is None:
            return ToolError(tool=tool, error="task_not_started",
                             message="no task token: run start_task(ticket_id) first")
        if ticket_id != self.task.ticket_id:
            return ToolError(tool=tool, error="ticket_not_on_task",
                             message=f"ticket {ticket_id} is not this task's ticket; refused")
        return None

    def _auth(self) -> dict[str, str]:
        assert self._task_token is not None
        return {"Authorization": f"Bearer {self._task_token.get_secret_value()}"}


class SearchTimedOut(Exception):
    """The normal search did not finish within SEARCH_TIMEOUT_SECONDS."""


def _error_name(response: httpx.Response) -> ErrorName:
    try:
        given = response.json().get("error")
    except ValueError:
        given = None
    if given == "ticket_not_on_task":
        return "ticket_not_on_task"
    named: dict[int, ErrorName] = {400: "bad_request", 401: "unauthorized", 403: "forbidden",
                                   404: "not_found", 428: "approval_required", 503: "sandbox_unavailable"}
    if response.status_code in named:
        return named[response.status_code]
    return "bad_request" if 400 <= response.status_code < 500 else "sandbox_error"


def _server_message(response: httpx.Response) -> str:
    try:
        data = response.json()
        text = f"{data.get('error')}: {data.get('message')}"
    except ValueError:
        text = response.text
    return _safe(f"HTTP {response.status_code} from the ticket service ({text})")
