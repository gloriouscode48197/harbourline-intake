"""Week 3 graph: one support ticket, from the customer's follow-up email to an approved ticket update.

A fixed pipeline with branches (docs/week-3-spec.md, decision 4), built with
LangGraph. Nodes are steps; edges are decisions. Every node appends one event
to state["trace"] saying what it did, what came back and which edge it chose
("next"), so a run can be redrawn from its state alone.

  intake ─one policy number─> lookup ─ok─> search ─ok─> draft ─ok─> approval (PAUSE)
    │ none, or several            │ unknown_policy,                   ├─ approve ─> update ─ok─> end: ticket_updated
    │                             │ invalid_input                     └─ reject ──> end: rejected (no write)
    └──────> ask_for_policy (PAUSE) <┘
               ├─ corrected number ─> lookup
               └─ gives up, or too many tries ─> end: needs_policy (no write)

  Anything else goes to escalate, then ends: escalated, draft kept, no write.
  That covers a tool error, the step budget, intake or draft failing, an email
  that is not a coverage question, a policy number that belongs to another
  customer, or a 503 that is still there after one retry.

Nodes:
  intake          week 1 intake.run (unchanged) classifies the email; code reads
                  the policy number from the email text (the Intake object has
                  no policy number field; spec decision 9)
  lookup          lookup_customer, bound to this task's policy number and customer
  ask_for_policy  pauses; a person resumes with a corrected number or gives up
  search          search_policy as the looked-up customer
  draft           week 2 answer() on the search result; code writes the proposed ticket note
  approval        pauses; a person sees the draft, citations and proposed note, and
                  resumes with approve (carrying an approval record and id) or reject
  update          update_ticket: the only write, and only reachable from "approve"
  escalate        marks the run escalated with the reason and the state attached.
                  It never writes to the ticket: that would be a write without approval.

The step budget counts Claude calls across the whole run (STEP_BUDGET in
config). The call past the budget is never sent; the run escalates instead.

The checkpointer is in memory: a run pauses and resumes within one process,
and its state is gone when the process ends (session state dies with the task).

Week 4 switch (docs/week-4-spec.md, decision D2): build_graph(categories=...)
says which intake categories the graph handles. The default is week 3's,
coverage only; anything else escalates as not_coverage. The week 4 eval runner
and the service pass ALL_CATEGORIES:
  billing, claim    the same path as coverage: lookup, search, draft, approval, update
  other             intake ─> acknowledge ─> approval (PAUSE). No lookup, no search and
                    no extra Claude call: the draft is the week 1 intake's own reply.
                    The acknowledge node exists only when "other" is turned on.
                    If that reply mentions another customer, it escalates instead.

Week 4 privacy guard (src/privacy.py, case 24): every draft is checked for
another customer's name, policy number, claim number or note text. In the draft
step the problem goes back to Claude to redraft (a decline without naming or
confirming anyone); if it is still there after MAX_CALLS, the run escalates.
"""

from __future__ import annotations

import operator
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated, Any, Literal, TypedDict

import anthropic
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from pydantic import ValidationError

from answer import AnswerFailed, AnswerTrace, answer, split_agent_notes
from emails import email_query, policy_numbers_in
from intake import Config, IntakeFailed, RunTrace, make_client, run
from privacy import reply_guard
from retrieval import RetrievalResult
from tools import AgentConfig, Approval, LookupOk, SearchOk, TaskScope, TicketOk, Toolbox, ToolError

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_RAW_DIR = ROOT / "runs" / "week-3" / "raw"
NOTE_LIMIT = 4000

Status = Literal["running", "ticket_updated", "rejected", "needs_policy", "escalated"]

WEEK3_CATEGORIES: tuple[str, ...] = ("coverage",)
ALL_CATEGORIES: tuple[str, ...] = ("coverage", "billing", "claim", "other")
INTAKE_DRAFT = "intake"  # draft["source"] when the reply is the week 1 intake's own draft

ASK_MESSAGES = {
    "no_policy_number": "Thank you for your message. To look into this, we need your policy number. "
                        "You can find it on your Harbourline card. Could you reply with it?",
    "several_policy_numbers": "Thank you for your message. It mentions more than one policy number. "
                              "Could you reply with the policy number this question is about?",
    "unknown_policy": "Thank you for your message. We could not find a policy with the number you gave. "
                      "Could you check your Harbourline card and send the policy number again?",
    "invalid_input": "Thank you for your message. The policy number does not look complete. "
                     "Could you check your Harbourline card and send it again?",
}


class TaskState(TypedDict, total=False):
    """The ticket in progress. Everything a person needs to redraw the run."""

    # The task, set before the run starts
    run_id: str
    email_file: str
    email: str
    ticket_id: str
    task_scope: dict[str, Any]          # what the task token reaches: ticket_id, customer_id, expires_at
    # Filled in by the nodes
    intake: dict[str, Any] | None       # the week 1 Intake object
    policy_number: str | None
    policy_source: str | None           # "email" or "correction"
    corrections: int                    # corrected policy numbers received so far
    customer: dict[str, Any] | None     # from lookup_customer only; never invented
    passages: list[dict[str, Any]]      # handbook passages that cleared the cut-off
    search: dict[str, Any] | None       # evidence, mode, and the full week 2 search result
    draft: dict[str, Any] | None        # the week 2 Answer: evidence, citations, customer_message, ...
    proposed_ticket: dict[str, Any] | None  # ticket_id, status, note: what update would write
    approval: dict[str, Any] | None     # the approval record a person's "approve" carried
    approval_id: str | None
    decision: dict[str, Any] | None     # approve or reject, by whom, when
    ticket: dict[str, Any] | None       # the ticket as the service returned it after the write
    escalated: bool
    escalation: dict[str, Any] | None
    status: Status
    model_turns: int                    # Claude calls so far, across all nodes
    last_error: dict[str, Any] | None   # the error the last edge was taken on
    route: str                          # the edge the last node chose
    trace: Annotated[list[dict[str, Any]], operator.add]


# ------------------------------------------------------------- step budget


class StepBudgetExceeded(RuntimeError):
    """The run has used every model turn in its budget."""


class BudgetedClient:
    """Wraps the Anthropic client: counts each call, and refuses the one past the budget.

    It looks like a client to week 1 run() and week 2 answer(), which call
    client.messages.create(...).
    """

    def __init__(self, client: Any, used: int, limit: int):
        self._client = client
        self.used = used
        self.limit = limit
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        if self.used >= self.limit:
            raise StepBudgetExceeded(f"step budget used up: {self.used} of {self.limit} model turns")
        self.used += 1
        return self._client.messages.create(**kwargs)


# ------------------------------------------------------------------- helpers


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _event(state: TaskState, node: str, started: float, outcome: str, route: str,
           **detail: Any) -> dict[str, Any]:
    return {
        "step": len(state.get("trace") or []) + 1,
        "node": node,
        "at": _now(),
        "ms": round((time.perf_counter() - started) * 1000),
        "outcome": outcome,
        "next": route,
        **detail,
    }


def _go(state: TaskState, node: str, started: float, outcome: str, route: str,
        update: dict[str, Any] | None = None, **detail: Any) -> dict[str, Any]:
    """The node's state update: its fields, the chosen edge, and one trace event."""
    return {**(update or {}), "route": route,
            "trace": [_event(state, node, started, outcome, route, **detail)]}


def _fail(state: TaskState, node: str, started: float, error: str, message: str, route: str = "escalate",
          update: dict[str, Any] | None = None, **detail: Any) -> dict[str, Any]:
    """Take an error edge. The error is kept in state for the next node, and in the trace."""
    last_error = {"node": node, "error": error, "message": message, **detail}
    return _go(state, node, started, f"error: {error}", route,
               {**(update or {}), "last_error": last_error}, error=error, message=message, **detail)


def _tool_error(state: TaskState, node: str, started: float, err: ToolError, route: str = "escalate",
                update: dict[str, Any] | None = None) -> dict[str, Any]:
    return _fail(state, node, started, err.error, err.message, route, update,
                 tool=err.tool, attempts=err.attempts)


def ticket_note(customer: dict[str, Any], draft: dict[str, Any], category: str = "coverage") -> str:
    """The note update_ticket would write. Built in code; the plan name comes from lookup only."""
    citations = ", ".join(draft["citations"]) or "none"
    note = "\n".join([
        f"{category.capitalize()} question. Customer: {customer['name']}, policy {customer['policy_number']}, "
        f"plan {customer['plan']}, status {customer['status']}.",
        f"Evidence: {draft['evidence']}. Citations: {citations}.",
        *([f"Agent note: {draft['agent_note']}"] if draft.get("agent_note") else []),
        "Reply draft approved by a person (the pilot sends nothing):",
        "",
        draft["customer_message"],
    ])
    return note if len(note) <= NOTE_LIMIT else note[: NOTE_LIMIT - 3] + "..."


def acknowledgement_note(draft: dict[str, Any]) -> str:
    """The note for an "other" email: no lookup and no policy search were run."""
    note = "\n".join([
        "Other message (not a coverage, billing or claim question). No customer lookup or policy search was run.",
        *([f"Agent note: {draft['agent_note']}"] if draft.get("agent_note") else []),
        "Reply draft approved by a person (the pilot sends nothing):",
        "",
        draft["customer_message"],
    ])
    return note if len(note) <= NOTE_LIMIT else note[: NOTE_LIMIT - 3] + "..."


def new_task(email_file: str | Path, scope: TaskScope, *, run_id: str | None = None,
             email_text: str | None = None) -> TaskState:
    """The starting state for one task. scope comes from Toolbox.start_task(ticket_id).

    The run id is the Toolbox's, so the trace and the audit lines share it.
    email_text (week 4 service): the email itself; email_file is then only a label.
    """
    path = Path(email_file)
    if email_text is not None:
        shown = str(email_file)
    else:
        try:
            shown = str(path.resolve().relative_to(ROOT))
        except ValueError:
            shown = str(path)
    return TaskState(
        run_id=run_id or scope.run_id or f"run-{uuid.uuid4().hex[:12]}",
        email_file=shown,
        email=email_text if email_text is not None else path.read_text(encoding="utf-8"),
        ticket_id=scope.ticket_id,
        task_scope=scope.model_dump(),
        intake=None, policy_number=None, policy_source=None, corrections=0, customer=None,
        passages=[], search=None, draft=None, proposed_ticket=None, approval=None, approval_id=None,
        decision=None, ticket=None, escalated=False, escalation=None, status="running",
        model_turns=0, last_error=None, route="intake", trace=[],
    )


def thread(run_id: str) -> dict[str, Any]:
    """The checkpointer config for one run."""
    return {"configurable": {"thread_id": run_id}}


# --------------------------------------------------------------------- graph


def build_graph(
    tools: Toolbox,
    *,
    model_config: Config | None = None,
    client: Any = None,
    checkpointer: Any = None,
    raw_dir: Path | str = DEFAULT_RAW_DIR,
    categories: tuple[str, ...] = WEEK3_CATEGORIES,
):
    """The compiled graph. tools must already hold this task's token (start_task).

    categories: the intake categories this graph handles (week 3: coverage only).
    """
    unknown = set(categories) - set(ALL_CATEGORIES)
    if unknown or not categories:
        raise ValueError(f"categories must be a non-empty subset of {ALL_CATEGORIES}, got {categories}")
    settings: AgentConfig = tools.config
    config = model_config or Config()
    raw_dir = Path(raw_dir)
    clients: dict[str, Any] = {"claude": client}

    def claude(state: TaskState) -> BudgetedClient:
        if clients["claude"] is None:
            clients["claude"] = make_client(config)
        return BudgetedClient(clients["claude"], state.get("model_turns", 0), settings.step_budget)

    # ------------------------------------------------------------------ intake
    def intake_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        budget = claude(state)
        trace = RunTrace()
        try:
            result = run(state["email"], config=config, client=budget, raw_dir=raw_dir, trace=trace)
        except StepBudgetExceeded as exc:
            return _fail(state, "intake", started, "step_budget", str(exc),
                         update={"model_turns": budget.used}, model_calls=trace.model_calls)
        except IntakeFailed as exc:
            return _fail(state, "intake", started, "intake_failed", f"{exc} (stop={trace.stop_reason})",
                         update={"model_turns": budget.used}, model_calls=trace.model_calls)
        except anthropic.APIError as exc:
            return _fail(state, "intake", started, "model_api_error", f"{type(exc).__name__}: {exc}"[:300],
                         update={"model_turns": budget.used})
        update = {"intake": result.model_dump(), "model_turns": budget.used}
        calls = {"model_calls": trace.model_calls, "stop_reason": trace.stop_reason}
        if result.category not in categories:
            return _fail(state, "intake", started, "not_coverage",
                         f"intake says this is a {result.category} email; this graph handles "
                         f"{', '.join(categories)} emails",
                         update=update, category=result.category, **calls)
        if result.category == "other":
            return _go(state, "intake", started, "other message: no policy question", "acknowledge",
                       update, category=result.category, **calls)
        numbers = policy_numbers_in(state["email"])
        if len(numbers) == 1:
            return _go(state, "intake", started, "coverage question with one policy number", "lookup",
                       {**update, "policy_number": numbers[0], "policy_source": "email"},
                       category=result.category, policy_number=numbers[0],
                       intake_missing_fields=result.missing_fields, **calls)
        reason = "no_policy_number" if not numbers else "several_policy_numbers"
        return _fail(state, "intake", started, reason,
                     "no policy number in the email" if not numbers else "more than one policy number in the email",
                     route="ask_for_policy", update=update, category=result.category,
                     policy_numbers_found=len(numbers), intake_missing_fields=result.missing_fields, **calls)

    # ------------------------------------------------------------- acknowledge
    def acknowledge_node(state: TaskState) -> dict[str, Any]:
        """An "other" email: the reply is the week 1 intake's own draft. No tool, no Claude call.

        Any "[Agent: ...]" note in that draft moves to agent_note (and the ticket note),
        as prompt v2 does, so the customer never sees it.
        """
        started = time.perf_counter()
        reply, agent_note = split_agent_notes(state["intake"]["customer_message"])
        guard = reply_guard(state["task_scope"]["customer_id"])
        problem = guard(reply) or (agent_note and guard(agent_note, field="agent_note"))
        if problem:  # no Claude retry on this path: a person takes it, and the reply is not kept
            return _fail(state, "acknowledge", started, "names_other_customer", problem)
        if not reply:
            return _fail(state, "acknowledge", started, "empty_reply",
                         "the intake draft held only notes for the agent, no reply")
        draft = {"source": INTAKE_DRAFT, "evidence": None, "citations": [],
                 "customer_message": reply, "agent_note": agent_note,
                 "retrieved_chunk_ids": [], "cited_chunks": []}
        proposed = {"ticket_id": state["ticket_id"], "status": "reply_approved",
                    "note": acknowledgement_note(draft)}
        return _go(state, "acknowledge", started, "intake draft kept as the reply", "approval",
                   {"draft": draft, "proposed_ticket": proposed})

    # ---------------------------------------------------------- ask_for_policy
    def ask_for_policy_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        reason = (state.get("last_error") or {}).get("error", "no_policy_number")
        tries = state.get("corrections", 0)
        if tries >= settings.max_policy_corrections:
            return _go(state, "ask_for_policy", started, "no tries left", "end",
                       {"status": "needs_policy"}, reason=reason, corrections=tries)
        reply = interrupt({
            "kind": "policy_number",
            "ticket_id": state["ticket_id"],
            "reason": reason,
            "message_to_customer": ASK_MESSAGES.get(reason, ASK_MESSAGES["no_policy_number"]),
            "tries_left": settings.max_policy_corrections - tries,
        })
        given = reply.get("policy_number") if isinstance(reply, dict) else None
        if not isinstance(given, str) or not given.strip():
            return _go(state, "ask_for_policy", started, "no corrected number given", "end",
                       {"status": "needs_policy"}, reason=reason, corrections=tries)
        number = given.strip().upper()
        return _go(state, "ask_for_policy", started, "corrected policy number received", "lookup",
                   {"policy_number": number, "policy_source": "correction", "corrections": tries + 1,
                    "last_error": None},
                   reason=reason, policy_number=number, corrections=tries + 1)

    # ------------------------------------------------------------------ lookup
    def lookup_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        number = state.get("policy_number") or ""
        result = tools.lookup_customer(number, task_policy_number=number,
                                       task_customer_id=state["task_scope"]["customer_id"])
        if isinstance(result, ToolError):
            route = "ask_for_policy" if result.error in ("unknown_policy", "invalid_input") else "escalate"
            return _tool_error(state, "lookup", started, result, route, {"customer": None})
        customer = result.customer
        return _go(state, "lookup", started, "customer found", "search", {"customer": customer.model_dump()},
                   policy_number=number, customer_id=customer.customer_id, plan=customer.plan,
                   customer_status=customer.status)

    # ------------------------------------------------------------------ search
    def search_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        customer = state["customer"] or {}
        result = tools.search_policy(email_query(state["email"]), customer_id=customer.get("customer_id", ""))
        if isinstance(result, ToolError):
            return _tool_error(state, "search", started, result)
        assert isinstance(result, SearchOk)
        passages = [p.model_dump() for p in result.passages]
        outcome = f"evidence {result.evidence}"
        if result.fallback:
            outcome += f" (keyword fallback: {result.fallback['from_mode']} timed out)"
        return _go(state, "search", started, outcome, "draft",
                   {"passages": passages,
                    "search": {"evidence": result.evidence, "mode": result.mode, "fallback": result.fallback,
                               "result": result.result.model_dump()}},
                   evidence=result.evidence, mode=result.mode, fallback=result.fallback,
                   passages=[p["chunk_id"] for p in passages],
                   retrieved=result.result.chunk_ids,
                   dropped_superseded=[d.chunk_id for d in result.result.dropped_superseded])

    # ------------------------------------------------------------------- draft
    def draft_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        budget = claude(state)
        trace = AnswerTrace()
        result = RetrievalResult.model_validate(state["search"]["result"])
        try:
            drafted = answer(result.query, result.customer_id, result=result, config=config,
                             retrieval_config=tools.retrieval_config, client=budget,
                             raw_dir=raw_dir, trace=trace,
                             reply_guard=reply_guard(state["task_scope"]["customer_id"]),
                             prompt_version=settings.prompt_version, customer=state["customer"])
        except StepBudgetExceeded as exc:
            return _fail(state, "draft", started, "step_budget", str(exc),
                         update={"model_turns": budget.used}, model_calls=trace.model_calls)
        except AnswerFailed as exc:
            return _fail(state, "draft", started, "draft_failed", f"{exc} (stop={trace.stop_reason})",
                         update={"model_turns": budget.used}, model_calls=trace.model_calls)
        except anthropic.APIError as exc:
            return _fail(state, "draft", started, "model_api_error", f"{type(exc).__name__}: {exc}"[:300],
                         update={"model_turns": budget.used})
        except ValueError as exc:  # e.g. no "missing" cut-off set
            return _fail(state, "draft", started, "draft_failed", str(exc)[:300],
                         update={"model_turns": budget.used})
        draft = drafted.model_dump()
        category = (state.get("intake") or {}).get("category") or "coverage"
        proposed = {"ticket_id": state["ticket_id"], "status": "reply_approved",
                    "note": ticket_note(state["customer"], draft, category)}
        return _go(state, "draft", started, f"draft ready, evidence {drafted.evidence}", "approval",
                   {"draft": draft, "proposed_ticket": proposed, "model_turns": budget.used},
                   evidence=drafted.evidence, citations=drafted.citations,
                   model_calls=trace.model_calls, stop_reason=trace.stop_reason,
                   prompt=trace.prompt_version)

    # ---------------------------------------------------------------- approval
    def approval_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        draft = state["draft"]
        reply = interrupt({
            "kind": "approval",
            "ticket_id": state["ticket_id"],
            "customer": state["customer"],
            "evidence": draft["evidence"],
            "citations": draft["citations"],
            "cited": [{"chunk_id": c["chunk_id"], "title": c["title"], "text": c["text"]}
                      for c in draft["cited_chunks"]],
            "draft": draft["customer_message"],
            "proposed_ticket": state["proposed_ticket"],
        })
        decision = reply.get("decision") if isinstance(reply, dict) else None
        if decision == "reject":
            record = {"decision": "reject", "decided_by": reply.get("decided_by"),
                      "decided_at": reply.get("decided_at") or _now(), "reason": reply.get("reason")}
            return _go(state, "approval", started, "rejected", "end",
                       {"decision": record, "status": "rejected"}, decided_by=record["decided_by"])
        if decision != "approve":
            return _fail(state, "approval", started, "invalid_decision",
                         "the resume must say approve or reject")
        try:
            approval = Approval.model_validate(reply.get("approval"))
        except ValidationError as exc:
            return _fail(state, "approval", started, "invalid_approval",
                         f"the approve resume needs a valid approval record: {exc.error_count()} problem(s)")
        if approval.ticket_id != state["ticket_id"]:
            return _fail(state, "approval", started, "approval_mismatch",
                         f"the approval is for ticket {approval.ticket_id}, not {state['ticket_id']}")
        record = {"decision": "approve", "decided_by": approval.decided_by, "decided_at": approval.decided_at}
        return _go(state, "approval", started, "approved", "update",
                   {"approval": approval.model_dump(), "approval_id": approval.approval_id, "decision": record},
                   approval_id=approval.approval_id, decided_by=approval.decided_by)

    # ------------------------------------------------------------------ update
    def update_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        proposed = state["proposed_ticket"]
        result = tools.update_ticket(proposed["ticket_id"], proposed["status"], proposed["note"],
                                     approval=state.get("approval"))
        if isinstance(result, ToolError):
            return _tool_error(state, "update", started, result)
        assert isinstance(result, TicketOk)
        return _go(state, "update", started, "ticket updated", "end",
                   {"ticket": result.ticket.model_dump(), "status": "ticket_updated"},
                   ticket_id=result.ticket.ticket_id, ticket_status=result.ticket.status,
                   approval_id=state.get("approval_id"), attempts=result.attempts,
                   duplicate=result.duplicate)

    # ---------------------------------------------------------------- escalate
    def escalate_node(state: TaskState) -> dict[str, Any]:
        started = time.perf_counter()
        error = state.get("last_error") or {"node": None, "error": "unknown", "message": "no error recorded"}
        draft = state.get("draft")
        escalation = {
            "reason": error["error"],
            "message": error["message"],
            "from_node": error["node"],
            "at": _now(),
            "draft_saved": draft is not None,
            "ticket_written": False,
            # The handover for a person: what the run knew when it stopped.
            "attached_state": {
                "ticket_id": state.get("ticket_id"),
                "policy_number": state.get("policy_number"),
                "customer": state.get("customer"),
                "intake": state.get("intake"),
                "evidence": draft["evidence"] if draft else None,
                "citations": draft["citations"] if draft else None,
                "draft": draft["customer_message"] if draft else None,
                "proposed_ticket": state.get("proposed_ticket"),
                "approval_id": state.get("approval_id"),
                "model_turns": state.get("model_turns", 0),
            },
        }
        return _go(state, "escalate", started, f"escalated: {error['error']}", "end",
                   {"escalated": True, "escalation": escalation, "status": "escalated"},
                   reason=error["error"], draft_saved=draft is not None)

    graph = StateGraph(TaskState)
    graph.add_node("intake", intake_node)
    graph.add_node("ask_for_policy", ask_for_policy_node)
    graph.add_node("lookup", lookup_node)
    graph.add_node("search", search_node)
    graph.add_node("draft", draft_node)
    graph.add_node("approval", approval_node)
    graph.add_node("update", update_node)
    graph.add_node("escalate", escalate_node)
    if "other" in categories:
        graph.add_node("acknowledge", acknowledge_node)

    def by_route(state: TaskState) -> str:
        return state["route"]

    graph.add_edge(START, "intake")
    edges = {
        "intake": ("lookup", "ask_for_policy", "escalate", *(("acknowledge",) if "other" in categories else ())),
        "ask_for_policy": ("lookup", "end"),
        "lookup": ("search", "ask_for_policy", "escalate"),
        "search": ("draft", "escalate"),
        "draft": ("approval", "escalate"),
        "approval": ("update", "end", "escalate"),
        "update": ("end", "escalate"),
    }
    if "other" in categories:
        edges["acknowledge"] = ("approval", "escalate")
    for node, targets in edges.items():
        graph.add_conditional_edges(node, by_route, {t: END if t == "end" else t for t in targets})
    graph.add_edge("escalate", END)
    return graph.compile(checkpointer=checkpointer if checkpointer is not None else InMemorySaver())
