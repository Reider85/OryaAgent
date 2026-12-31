"""Sessions API (M-20/M-24): /sessions CRUD, JSON turns and SSE streaming.

REST endpoints for every client — the Chainlit UI (M-24), CI, batch jobs
and the future Next.js frontend. Both layers reuse the shared runtime in
:mod:`app.core.agent` (graph assembly, checkpointer resolution,
``stream_turn``/``run_turn``) so nothing is duplicated.

* ``POST   /sessions``               — create a session (server-side uuid);
* ``GET    /sessions``               — paginated list (``?page=1&size=20``);
* ``GET    /sessions/{id}``          — metadata + typed messages;
* ``POST   /sessions/{id}/messages`` — run one full turn. Default: JSON
  response (``status`` is ``ok`` or ``interrupted`` at the M-13
  permission gate); ``?stream=true``: ``text/event-stream`` with
  ``token`` / ``tool_start`` / ``tool_end`` / ``interrupt`` / ``done``
  (``error`` on a mid-run failure) — the transport the Chainlit UI uses;
* ``POST   /sessions/{id}/resume``   — answer a pending interrupt
  (``decision``: ``allow`` / ``deny`` / ``always``), JSON or SSE with
  the same flag;
* ``PATCH  /sessions/{id}``          — partial update of ``working_dir``
  (the UI's «Open project» browser) and/or persistent ``agent_mode``
  (P-41: ``build`` / ``plan`` / ``architect``);
* ``DELETE /sessions/{id}``          — soft-delete (``status='closed'``).

Settings overrides: ``messages``/``resume`` accept the UI settings-panel
state (``model``, ``permission_mode``, ``allow_list``, ``working_dir``)
so the server — not the client — assembles the graph with the chosen
model and policy. ``working_dir`` opens a project directory for the
session (app/core/workspace.py): it is validated (400 when unusable),
persisted on the ``sessions`` row and bound to the turn so every tool
resolves relative paths and runs subprocesses against it.

Cost-aware routing (A-13): while ``ORYA_COST_ROUTER_ENABLED`` is on,
each turn first asks :func:`~app.core.llm.cost_router.resolve_turn_model`
— the budget identity is the JWT user when auth stamped one, else the
session id; at >=70% of the daily budget the graph is built with the
fallback model (a ``budget`` SSE frame / ``budget`` payload field
reports ``degraded``/``warning``), at >=100% the request is refused
with 429. Selection happens before graph assembly, so switching is
between turns only; LLM calls during the turn feed the counter through
the cost-identity contextvar.

Graph-build failures are mapped instead of leaking: a ``ValueError`` from
the LLM seam (missing API key, unknown model) is a 400 with the reason —
before this mapping every misconfiguration surfaced as a bare 500.

Permission policy note: each session caches one :class:`PermissionPolicy`
process-wide so the M-13 session allowlist («Approve & don't ask again»)
survives across ``/messages`` and ``/resume`` calls — the same lifetime
the Chainlit UI gave it via ``cl.user_session``. Changing the settings
overrides rebuilds the policy and carries the allowlist over.

Database failures surface as 503 in JSON mode (soft-fail only in the UI
layer); the SSE mode mirrors the UI's best-effort logging and reports
``degraded: true`` in ``done`` instead. An unreachable Postgres
checkpointer degrades to in-memory state everywhere.

Streaming partial results (P-17): every SSE payload carries an explicit
``label`` of ``partial`` or ``final``; ``?partial_results=false`` switches
the stream to final-only mode (``app.core.streaming_partial``).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from langchain_core.messages import BaseMessage, SystemMessage
from pydantic import BaseModel, Field

from app.core.agent import (
    PendingInterrupt,
    TurnResult,
    build_session_graph,
    get_pending_interrupt,
    has_pending_interrupt,
    resolve_checkpointer,
    run_resume,
    run_turn,
    stream_resume,
    stream_turn,
)
from app.core.agent_modes import (
    DEFAULT_AGENT_MODE,
    agent_mode_scope,
    normalize_agent_mode,
    set_agent_mode,
)
from app.core.agents_md.api import parse_agents_md, parse_options_for_workspace
from app.core.agents_md.context import agents_md_scope
from app.core.branch_manager import get_branch_manager
from app.core.config import get_settings
from app.core.cost_tracker import set_cost_identity, with_cost_identity
from app.core.epoch import TurnEpoch, epoch_span_context, prepare_turn_epoch
from app.core.experiments import (
    Assignment,
    assign,
    assignment_for_variant,
    default_experiment,
    record_event,
    set_feedback,
)
from app.core.graph import default_run_config
from app.core.hooks_audit import record_hook_execution
from app.core.llm.cost_router import ModelSelection, resolve_turn_model
from app.core.llm_migration import (
    MigrationSelection,
    migration_span_context,
    record_outcome,
    resolve_migration,
)
from app.core.observability.spans import (
    current_turn_trace_id,
    emit_span,
    get_span_buffer,
)
from app.core.permissions import PermissionPolicy, build_policy
from app.core.prompt import build_system_prompt
from app.core.shadow_traffic import record_primary_event, schedule_shadow
from app.core.slash import SlashCommand, get_slash_registry
from app.core.streaming_partial import (
    PartialResultTracker,
    StreamingMode,
    label_frame,
)
from app.core.tenants import with_current_tenant
from app.core.tools import get_tools
from app.core.workspace import open_workspace, set_workspace, workspace_scope
from app.db.session_log import (
    create_session,
    ensure_session,
    get_session,
    list_messages,
    list_sessions,
    log_message,
    set_session_agent_mode,
    set_session_status,
    set_session_working_dir,
)

logger = logging.getLogger(__name__)

try:
    # Try to import langgraph 1.x+ error
    from langgraph.errors import GraphRecursionError
except ImportError:
    # Fallback for older langgraph versions
    GraphRecursionError = None

router = APIRouter(prefix="/sessions", tags=["sessions"])

#: Process-wide per-session permission policies (M-13 session allowlist
#: lifetime). Keyed by session_id → ``(settings key, policy)``; recreated
#: on process restart. The settings key is ``(mode, allow_list, agent_mode)``
#: — a change rebuilds the policy and carries the session allowlist over.
_session_policies: dict[str, tuple[tuple[Any, ...], PermissionPolicy]] = {}

#: SSE response headers: no buffering anywhere in the chain (M-24).
_SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}

#: System-message prefix recording a permission pause in the session log so
#: ``GET /sessions/{id}`` can restore it after a UI timeout / reconnect.
_PENDING_INTERRUPT_MARKER = "__orya_pending_interrupt__:"


def _pending_interrupt_from_messages(messages: list[dict[str, Any]]) -> dict | None:
    """Latest unresolved permission pause from the session message log."""
    for item in reversed(messages or []):
        if item.get("role") != "system":
            continue
        content = str(item.get("content") or "")
        if content.startswith("permission "):
            return None  # an answered pause resolves the pending state
        if content.startswith(_PENDING_INTERRUPT_MARKER):
            try:
                payload = json.loads(content[len(_PENDING_INTERRUPT_MARKER) :])
            except (TypeError, ValueError):
                return None
            if isinstance(payload, dict) and payload.get("tool"):
                return {
                    "tool": str(payload.get("tool", "")),
                    "args": dict(payload.get("args") or {}),
                    "reason": str(payload.get("reason") or ""),
                }
            return None
    return None


class SessionCreate(BaseModel):
    """Request body for ``POST /sessions``."""

    experiment_id: str | None = None
    title: str | None = None
    provider: str | None = None
    model: str | None = None
    working_dir: str | None = None
    agent_mode: Literal["build", "plan", "architect"] = "build"
    metadata: dict[str, Any] | None = None


class TurnSettings(BaseModel):
    """UI settings-panel overrides applied to the graph of this request."""

    provider: str | None = Field(
        default=None,
        description=(
            "Provider key from providers.yaml; omit for «Auto» (the "
            "config/env default, or the alias' own provider)."
        ),
    )
    model: str | None = None
    permission_mode: Literal["strict", "permissive", "auto"] | None = None
    allow_list: list[str] = Field(default_factory=list)
    auto_approve: bool = Field(
        default=False,
        description=(
            "UI «Auto Approve» toggle: approve all permission prompts by "
            "default while keeping hard deny rules and read-only agent modes."
        ),
    )
    working_dir: str | None = Field(
        default=None,
        description=(
            "Project directory to open for this session (the tools' root). "
            "Persisted on the session; omit to keep the stored one."
        ),
    )
    tier: Literal["small", "large", "tournament"] | None = Field(
        default=None,
        description="A-18 model tier; slash presets override it for /plan.",
    )
    command: str | None = Field(
        default=None,
        description=(
            "Raw P-38 slash command ('/review path'). The server resolves "
            "it and builds the preset; clients never send prompt text."
        ),
    )


class MessageCreate(TurnSettings):
    """Request body for ``POST /sessions/{id}/messages``."""

    content: str = Field(min_length=1)


class ResumeRequest(TurnSettings):
    """Request body for ``POST /sessions/{id}/resume``."""

    decision: Literal["allow", "deny", "always"]


class SessionPatch(BaseModel):
    """Request body for ``PATCH /sessions/{id}`` (P-41 partial update).

    Only fields explicitly present in the JSON body are touched
    (``model_fields_set``): ``working_dir`` opens a project directory
    (validated like the per-turn override), ``None`` closes the project so
    the tools fall back to the server cwd; ``agent_mode`` switches the
    session's persistent agent mode. An empty body is a 400.
    """

    working_dir: str | None = None
    agent_mode: Literal["build", "plan", "architect"] | None = None


class ForkSessionRequest(BaseModel):
    """Request body for ``POST /sessions/{id}/fork``."""

    turn_id: str | int | None = Field(
        default=None, description="Specific turn to fork from (defaults to latest)"
    )
    branch_name: str | None = Field(
        default=None, description="Name for the new branch (auto-generated if None)"
    )


class BranchInfoResponse(BaseModel):
    """Response for branch information."""

    id: str
    name: str
    parent_session_id: str
    parent_turn_id: str
    created_at: str
    status: str
    metadata: dict[str, Any]


class BranchListResponse(BaseModel):
    """Response for listing branches."""

    branches: list[BranchInfoResponse]
    total: int


def _policy_for(
    session_id: str,
    mode: str | None = None,
    allow_list: list[str] | None = None,
    agent_mode: str = DEFAULT_AGENT_MODE,
    auto_approve: bool = False,
) -> PermissionPolicy:
    """Return the cached per-session policy for the requested settings.

    Created on first use; rebuilt when the client changes the permission
    mode, allow-list, Auto Approve toggle or agent mode (P-40), with the M-13
    session allowlist carried over so «don't ask again» decisions survive a
    settings edit. The read-only agent-mode gate still wins over the carried
    allowlist.
    """
    key: tuple[Any, ...] = (
        mode,
        tuple(allow_list or ()),
        normalize_agent_mode(agent_mode),
        bool(auto_approve),
    )
    cached = _session_policies.get(session_id)
    if cached is not None and cached[0] == key:
        return cached[1]

    policy = build_policy(
        mode,
        allow_patterns=allow_list or (),
        agent_mode=agent_mode,
        auto_approve=auto_approve,
    )
    if cached is not None:
        for tool in cached[1].session_allowed_tools():
            policy.record_session_allow(tool)
    _session_policies[session_id] = (key, policy)
    return policy


def _agent_mode_from_row(session_row: dict | None) -> str:
    """Read the session's agent mode (P-41 column, absent until then → build)."""
    try:
        return normalize_agent_mode(
            (session_row or {}).get("agent_mode") or DEFAULT_AGENT_MODE
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _resolve_workspace(
    session_id: str,
    requested: str | None,
    stored: str | None,
    *,
    soft: bool,
) -> tuple[Path | None, bool]:
    """Resolve the project directory («open project») of this turn.

    ``requested`` (the request's ``working_dir`` override) wins and is
    persisted on the session row so later turns keep the project open;
    otherwise the value stored on the session is used. Returns
    ``(path_or_None, degraded)`` — ``None`` keeps the process cwd as the
    tools' root. An unusable path is a client error: HTTP 400.
    """
    candidate = requested if requested is not None else stored
    if not candidate:
        return None, False
    try:
        workspace = open_workspace(candidate)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    degraded = False
    if requested is not None and str(workspace) != (stored or ""):
        if soft:
            degraded = await _soft_db(
                set_session_working_dir(session_id, str(workspace))
            )
        else:
            await _db(set_session_working_dir(session_id, str(workspace)))
    return workspace, degraded


async def _stream_in_workspace(
    events: AsyncIterator[Any], workspace: Path | None
) -> AsyncIterator[Any]:
    """Bind ``workspace`` for the whole stream (tools read it per task).

    The SSE body is iterated *after* the endpoint returned, so the
    ``ContextVar`` is bound inside the stream, not around it. The reset
    writes ``None`` (the documented default) instead of a token, because
    a stream may be driven from more than one task context.
    """
    set_workspace(workspace)
    try:
        async for event in events:
            yield event
    finally:
        set_workspace(None)


async def _stream_in_agent_mode(
    events: AsyncIterator[Any], agent_mode: str
) -> AsyncIterator[Any]:
    """Bind ``agent_mode`` for the whole SSE stream (P-40).

    Same reason and reset contract as :func:`_stream_in_workspace`: the
    response body is iterated *after* the endpoint returned, so the
    ContextVar must be bound inside the async generator. Subagents and
    tools spawned by this turn inherit the read-only mode through it.
    """
    set_agent_mode(agent_mode)
    try:
        async for event in events:
            yield event
    finally:
        set_agent_mode(None)


async def _stream_with_cost_identity(
    events: AsyncIterator[Any],
    identity: str,
    tenant_id: str | None = None,
    epoch: TurnEpoch | None = None,
    migration: MigrationSelection | None = None,
) -> AsyncIterator[Any]:
    """Bind the A-13 cost identity (and P-06 tenant) for the whole stream.

    Same reason and reset contract as :func:`_stream_in_workspace`: the
    SSE body is iterated *after* the endpoint returned, so the contextvars
    must be bound inside the stream. LLM calls during the turn then bill
    the identity's daily budget counter and write to the right tenant.
    P-09/P-10 add the epoch and canary span attributes for the turn.
    """
    with with_current_tenant(tenant_id):
        set_cost_identity(identity)
        epoch_scope = epoch_span_context(epoch) if epoch is not None else nullcontext()
        migration_scope = migration_span_context(migration)
        with epoch_scope, migration_scope:
            try:
                async for event in events:
                    yield event
            finally:
                set_cost_identity(None)


def _pending_dict(pending: PendingInterrupt | None) -> dict[str, Any] | None:
    """Serialize a :class:`PendingInterrupt` for the JSON/SSE payload."""
    if pending is None:
        return None
    return {"tool": pending.tool, "args": pending.args, "reason": pending.reason}


def _budget_payload(selection: ModelSelection | None) -> dict[str, Any] | None:
    """Serializable budget report — only when the degrade is active (A-13)."""
    if selection is None or not (selection.degraded or selection.warning):
        return None
    return selection.as_dict()


def _result_dict(
    session_id: str,
    result: TurnResult,
    degraded: bool,
    budget: ModelSelection | None = None,
    agent_mode: str = DEFAULT_AGENT_MODE,
) -> dict[str, Any]:
    """Build the shared response shape of the JSON /messages and /resume."""
    payload: dict[str, Any] = {
        "session_id": session_id,
        "status": result.status,
        "reply": result.reply,
        "tool_steps": result.tool_steps,
        "pending_interrupt": _pending_dict(result.pending),
        "degraded": degraded,
        "stop_reason": result.stop_reason,
        "agent_mode": agent_mode,
        "report": result.report,
    }
    budget_report = _budget_payload(budget)
    if budget_report is not None:
        payload["budget"] = budget_report
    return payload


def _sse(event: str, data: Any) -> str:
    """Serialize one Server-Sent Event frame (BACKLOG5 M-20/M-24 shape)."""
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"


async def _db(coro: Any) -> Any:
    """Await a session_log coroutine, mapping DB failures to HTTP 503."""
    try:
        return await coro
    except Exception as exc:
        logger.warning("sessions API database failure: %s", exc)
        raise HTTPException(status_code=503, detail="database unavailable") from exc


async def _soft_db(coro: Any) -> bool:
    """Best-effort session_log write for the SSE path (UI semantics).

    Returns ``True`` when the write failed — the caller reports the turn
    as ``degraded`` instead of aborting a chat the UI already started.
    """
    try:
        await coro
        return False
    except Exception as exc:
        logger.warning("stream session log skipped (database): %s", exc)
        return True


async def _sse_turn(
    session_id: str,
    events: AsyncIterator[Any],
    degraded: bool,
    budget: ModelSelection | None = None,
    on_done: Callable[[str], Awaitable[None]] | None = None,
    *,
    partial_results: bool = True,
    agent_mode: str = DEFAULT_AGENT_MODE,
) -> AsyncIterator[str]:
    """Forward a turn stream as labelled SSE frames and log the reply.

    P-17: every SSE payload carries an explicit ``label`` (``partial`` or
    ``final``). With ``partial_results=False`` (``StreamingMode.FINAL``) all
    intermediate frames (tokens, tool starts, partial progress) are dropped
    so only final frames reach the client; ``done`` still carries the full
    aggregated reply. The terminal ``done`` carries the aggregated outcome
    (plus ``degraded``), and a pause additionally emits the ``interrupt``
    frame the UI asks the user about (M-16). When the A-13 budget degraded
    the model, a ``budget`` frame goes out first and the ``done`` payload
    carries the same report. Failures after the response started surface as
    ``error`` + a final ``done`` with ``status="error"`` so the client always
    sees an end.
    """
    reply = ""
    status = "ok"
    finished = False
    mode = StreamingMode.PARTIAL if partial_results else StreamingMode.FINAL
    tracker = PartialResultTracker(
        get_settings().streaming_partial_min_duration_seconds
    )
    budget_report = _budget_payload(budget)
    if budget_report is not None:
        labelled = label_frame("budget", budget_report, mode=mode, tracker=tracker)
        if labelled is not None:
            yield _sse("budget", labelled)

    def _frame(kind: str, data: Any) -> str | None:
        labelled = label_frame(kind, data, mode=mode, tracker=tracker)
        return None if labelled is None else _sse(kind, labelled)

    def _done_payload(data: dict[str, Any], status_: str) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "session_id": session_id,
            "status": status_,
            "reply": reply,
            "tool_steps": data.get("tool_steps") or [],
            "pending_interrupt": _pending_dict(data.get("pending")),
            "degraded": degraded,
            "stop_reason": str(data.get("stop_reason") or ""),
            "report": data.get("report"),
            "partial_results": partial_results,
            "agent_mode": agent_mode,
        }
        if budget_report is not None:
            payload["budget"] = budget_report
        return payload

    try:
        async for kind, data in events:
            if kind != "done":
                frame = _frame(kind, data)
                if frame is not None:
                    yield frame
                continue
            finished = True
            status = str(data.get("status", "ok"))
            reply = str(data.get("reply") or "")
            if status == "interrupted":
                pending = _pending_dict(data.get("pending"))
                if pending is not None:
                    await _soft_db(
                        log_message(
                            session_id,
                            "system",
                            _PENDING_INTERRUPT_MARKER
                            + json.dumps(pending, ensure_ascii=False, default=str),
                        )
                    )
                    frame = _frame("interrupt", pending)
                    if frame is not None:
                        yield frame
            frame = _frame("done", _done_payload(data, status))
            if frame is not None:
                yield frame
    except Exception as exc:
        logger.exception("SSE run failed (session_id=%s)", session_id)

        # Friendly message for recursion limit errors
        if GraphRecursionError and isinstance(exc, GraphRecursionError):
            detail = (
                "The agent reached its step limit and stopped. "
                "Try increasing the recursion limit with ORYA_RECURSION_LIMIT=100, "
                "or break the task into smaller parts."
            )
        else:
            detail = str(exc)

        if on_done is not None:
            await on_done("error")
        frame = _frame("error", {"detail": detail})
        if frame is not None:
            yield frame
        frame = _frame("done", _done_payload({}, "error"))
        if frame is not None:
            yield frame
        return

    if not finished:
        frame = _frame("error", {"detail": "turn stream ended without a done event"})
        if frame is not None:
            yield frame
        if on_done is not None:
            await on_done("error")
        return
    if on_done is not None:
        await on_done(status)
    if status == "ok" and reply:
        await _soft_db(log_message(session_id, "assistant", reply))


def _require_session(session: dict | None, session_id: str) -> dict:
    """Return the session or raise 404."""
    if session is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id!r} not found")
    return session


def _cost_identity(request: Request, session_id: str) -> str:
    """Budget identity for the turn (A-13): JWT user or the session.

    AuthMiddleware (A-00) stamps ``user_id`` into the ASGI scope state;
    with auth off (the default) every session budgets independently,
    matching PROMPT_ALPHA's «budget tracking per session». With RLS on
    (P-06) the counterpart is namespaced by tenant so two tenants never
    share a cost bucket.
    """
    user_id = getattr(request.state, "user_id", None)
    counterpart = f"user:{user_id}" if user_id else f"session:{session_id}"
    if get_settings().rls_enabled:
        tenant_id = _tenant_id(request)
        if tenant_id:
            return f"tenant:{tenant_id}:{counterpart}"
    return counterpart


def _tenant_id(request: Request) -> str | None:
    """Tenant resolved by TenantMiddleware (P-06); ``None`` = system default."""
    return getattr(request.state, "tenant_id", None)


def _sticky_key(request: Request) -> str:
    """Stable P-07 assignment key (JWT user, else client IP / anonymous).

    Namespaced by tenant when RLS is on so two tenants never share an
    assignment. The raw key is hashed inside the experiments seam — only the
    hash reaches spans and events.
    """
    user_id = getattr(request.state, "user_id", None)
    counterpart = f"user:{user_id}" if user_id else "ip:anonymous"
    if not user_id:
        client = getattr(request, "client", None)
        if client is not None and getattr(client, "host", None):
            counterpart = f"ip:{client.host}"
    tenant_id = _tenant_id(request)
    if get_settings().rls_enabled and tenant_id:
        return f"tenant:{tenant_id}:{counterpart}"
    return counterpart


async def _assign_session(
    request: Request, experiment_id: str | None
) -> Assignment | None:
    """Sticky assignment for a new session (no-op when the kill-switch is off)."""
    if not get_settings().experiments_enabled:
        return None
    if not experiment_id:
        default = await default_experiment()
        experiment_id = default.experiment_id if default else None
    if not experiment_id:
        return None
    return await assign(experiment_id, _sticky_key(request))


async def _assignment_for_turn(
    request: Request, session_row: dict | None
) -> Assignment | None:
    """Restore the sticky assignment stored on the session row (P-07)."""
    if not session_row or not get_settings().experiments_enabled:
        return None
    experiment_id = session_row.get("experiment_id")
    variant_name = session_row.get("experiment_variant")
    if not experiment_id or not variant_name:
        return None
    return await assignment_for_variant(
        experiment_id, str(variant_name), _sticky_key(request)
    )


def _versioned_prompt_fn(version: str):
    """Wrap the injected system-prompt seam with a variant version marker."""

    def build(state: Any, tools: Any) -> list[Any]:
        return [
            *build_system_prompt(state, tools),
            SystemMessage(content=f"Experiment prompt version: {version}"),
        ]

    return build


def _agents_md_prompt_fn(base, parsed):
    """Bind P-27 instructions around the synchronous prompt seam."""

    def build(state: Any, tools: Any) -> list[Any]:
        with agents_md_scope(parsed):
            return base(state, tools)

    return build


def _slash_prompt_fn(base, command: SlashCommand):
    """Append the P-38 preset last, after every cacheable prompt section."""
    block = command.prompt_block()

    def build(state: Any, tools: Any) -> list[Any]:
        prompt = base(state, tools)
        preset = SystemMessage(content=block)
        if isinstance(prompt, str):
            return [SystemMessage(content=prompt), preset]
        if isinstance(prompt, BaseMessage):
            return [prompt, preset]
        return [*list(prompt or ()), preset]

    return build


async def _resolve_slash_command(
    session_id: str, text: str | None, *, audit: bool = True
) -> SlashCommand | None:
    """Resolve a command server-side and record its audit trail."""
    command = get_slash_registry().resolve(text)
    if command is None or not audit:
        return command
    emit_span(
        span_type="slash.command",
        name=f"slash:{command.name}",
        attributes={
            "slash.name": command.name,
            "slash.args": command.args[:512],
            "slash.tier": command.tier or "",
            "slash.tool_choice": command.tool_choice or "",
        },
    )
    try:
        await record_hook_execution(
            session_id,
            "slash",
            f"slash:{command.name}",
            "command",
            True,
            message=command.args[:512],
        )
    except Exception as exc:
        logger.debug("slash audit skipped (session_id=%s): %s", session_id, exc)
    return command


async def _load_agents_md(workspace: Path | None):
    """Load per-turn AGENTS.md instructions; never fail a turn on errors."""
    if not get_settings().agents_md_enabled:
        return None

    def on_error(message: str) -> None:
        if "no instructions to include" in message:
            logger.debug("AGENTS.md: %s", message)
            return
        logger.warning("AGENTS.md: %s", message)
        emit_span(
            span_type="agents_md.error",
            name="agents_md:error",
            attributes={"agents_md.error": message[:512]},
            status="error",
        )

    try:
        return await parse_agents_md(
            parse_options_for_workspace(workspace), on_error=on_error
        )
    except Exception as exc:
        on_error(f"loader failed: {exc}")
        return None


async def _prepare_turn_epoch(
    session_id: str,
    prompt_version: str | None,
    provider: str | None,
    model: str,
    workspace: Path | None = None,
) -> TurnEpoch | None:
    """Resolve the P-09 epoch once per turn (no graph-seam changes)."""
    if not get_settings().context_epoch_enabled:
        return None
    with workspace_scope(workspace):
        return await prepare_turn_epoch(
            thread_id=session_id,
            tools=get_tools(session_id),
            prompt_version=prompt_version,
            provider=provider,
            model=model,
        )


def _turn_usage() -> tuple[float, int]:
    """Cost and tool-step count of the current turn from its span buffer."""
    trace_id = current_turn_trace_id()
    cost = 0.0
    steps = 0
    for span in get_span_buffer():
        if trace_id is not None and span.trace_id != trace_id:
            continue
        if span.span_type == "tool.call":
            steps += 1
        try:
            cost += float((span.attributes or {}).get("cost.usd") or 0.0)
        except (TypeError, ValueError):
            continue
    return cost, steps


async def _record_experiment_outcome(
    session_id: str, assignment: Assignment | None, status: str
) -> None:
    """Best-effort P-07 event for a finished turn (never affects the reply)."""
    if assignment is None:
        return
    cost, steps = _turn_usage()
    try:
        await record_event(
            session_id=session_id,
            assignment=assignment,
            success=status == "ok",
            cost_usd=cost,
            steps=steps,
        )
    except Exception as exc:
        logger.warning("experiment outcome skipped: %s", exc)


async def _record_predictive_feedback(prompt: str) -> None:
    """Best-effort P-22 turn feedback; never affects the streamed reply."""
    if not get_settings().predictive_planner_enabled:
        return
    try:
        from app.core.workflow.predictive_planner import get_predictive_planner

        planner = get_predictive_planner()
        prediction = planner.last_prediction()
        await planner.feedback(
            prompt,
            prediction.predicted_prompt if prediction else None,
        )
    except Exception as exc:
        logger.warning("predictive planner feedback skipped: %s", exc)


async def _resolve_turn_model_or_raise(
    identity: str,
    requested_model: str | None,
    requested_provider: str | None,
    *,
    sticky_key: str = "",
    session_id: str | None = None,
    prompt_version: str | None = None,
    assignment: dict[str, Any] | None = None,
    tier: str | None = None,
) -> tuple[ModelSelection, MigrationSelection]:
    """P-10 canary selection followed by the A-13 budget check (429 when spent).

    The migration runs first so an explicit model/provider override still
    wins, while budget degradation and the 100% block stay authoritative.
    Switching happens only between turns — the graph is built from the
    returned ``ModelSelection``.
    """
    migration = await resolve_migration(
        requested_model,
        requested_provider,
        sticky_key=sticky_key,
        session_id=session_id,
        prompt_version=prompt_version,
        assignment=assignment,
    )
    selection = await resolve_turn_model(
        identity,
        migration.model or requested_model,
        migration.provider or requested_provider,
        tier=tier,
    )
    if selection.blocked:
        raise HTTPException(
            status_code=429,
            detail=(
                f"daily budget exhausted ({selection.ratio:.0%} of limit spent); "
                "retry after the counter resets or raise the limit"
            ),
        )
    return selection, migration


async def _record_migration_outcome(
    session_id: str, migration: MigrationSelection, status: str
) -> None:
    """Best-effort P-10 outcome for both canary and control turns."""
    if not migration.migration_id or migration.rolled_back:
        return
    cost, _ = _turn_usage()
    try:
        await record_outcome(
            migration.migration_id,
            in_canary=migration.in_canary,
            success=status == "ok",
            cost_usd=cost,
        )
    except Exception as exc:
        logger.warning("LLM migration outcome skipped: %s", exc)


def _build_graph_or_raise(
    session_id: str,
    checkpointer: Any,
    *,
    model: Any = None,
    provider: str | None = None,
    policy: Any | None = None,
    system_prompt_fn: Callable[..., Any] | None = None,
    tool_choice: str | None = None,
    agent_mode: str = DEFAULT_AGENT_MODE,
) -> Any:
    """Assemble the session graph, mapping failures to HTTP errors.

    ``get_llm`` raises ``ValueError`` for the fixable configuration
    problems (missing API key, unknown provider/model alias) — those are
    reported as 400 so the client sees the reason instead of a bare 500;
    anything else is a 502, matching the run/resume failure contract.
    """
    kwargs: dict[str, Any] = {
        "model": model,
        "provider": provider,
        "policy": policy,
    }
    if system_prompt_fn is not None:
        kwargs["system_prompt_fn"] = system_prompt_fn
    if tool_choice is not None:
        kwargs["tool_choice"] = tool_choice
    # Build has no mode-specific graph behaviour; pass only non-default modes
    # so legacy/simple build_session_graph doubles stay compatible.
    if normalize_agent_mode(agent_mode) != DEFAULT_AGENT_MODE:
        kwargs["agent_mode"] = agent_mode
    try:
        return build_session_graph(session_id, checkpointer, **kwargs)
    except ValueError as exc:
        logger.exception("graph configuration failed (session_id=%s)", session_id)
        raise HTTPException(
            status_code=400, detail=f"configuration error: {exc}"
        ) from exc
    except Exception as exc:
        logger.exception("graph build failed (session_id=%s)", session_id)
        raise HTTPException(
            status_code=502, detail=f"graph build failed: {exc}"
        ) from exc


@router.post("")
async def create_new_session(
    request: Request, body: SessionCreate | None = None
) -> dict:
    """Create a new session (M-20): server generates the ``session_id``.

    P-07: when the framework is enabled, a sticky variant is assigned before
    the INSERT so ``experiment_id`` / ``experiment_variant`` are part of the
    returned row. Assignment failures never block session creation.
    """
    body = body or SessionCreate()
    assignment = await _assign_session(request, body.experiment_id)
    session = await _db(
        create_session(
            title=body.title,
            provider=body.provider,
            model=body.model,
            working_dir=body.working_dir,
            agent_mode=body.agent_mode,
            metadata=body.metadata,
            experiment_id=assignment.experiment_id if assignment else None,
            experiment_variant=assignment.variant_name if assignment else None,
        )
    )
    logger.info("session created: %s", session["session_id"])
    return session


@router.get("")
async def list_sessions_endpoint(
    page: int = Query(1, ge=1),
    size: int = Query(20, ge=1, le=100),
) -> dict:
    """List sessions newest-activity-first with pagination."""
    rows, total = await _db(list_sessions(limit=size, offset=(page - 1) * size))
    return {"items": rows, "total": total, "page": page, "size": size}


@router.get("/{session_id}")
async def get_session_endpoint(session_id: str) -> dict:
    """Session metadata plus its typed message log (M-14 ``messages``)."""
    session = _require_session(await _db(get_session(session_id)), session_id)
    messages = await _db(list_messages(session_id))
    return {
        **session,
        "messages": messages,
        "pending_interrupt": _pending_interrupt_from_messages(messages),
    }


@router.post("/{session_id}/messages")
async def post_message(
    request: Request,
    session_id: str,
    body: MessageCreate,
    stream: bool = Query(False),
    partial_results: bool = Query(
        True,
        description=(
            "P-17: stream partial frames with explicit partial/final labels; "
            "false emits final frames only"
        ),
    ),
) -> Any:
    """Run one full agent turn (M-20 JSON, M-24 SSE with ``?stream=true``).

    The turn is driven through the shared runtime: the user message is
    logged (M-14), the graph is assembled per session from the request's
    settings overrides, and the run is either aggregated into JSON or
    forwarded as an SSE stream (``token`` / ``tool_start`` / ``tool_end``
    / ``interrupt`` / ``done``). When the M-13 permission gate pauses the
    run the response reports ``status="interrupted"`` with the pending
    tool call; the client answers via ``POST /sessions/{id}/resume``.

    A-13: while the cost router is enabled the budget check runs first
    (429 when spent), the graph is built with the selected alias, and a
    ``budget`` frame / payload field reports an active degrade.
    P-17: every SSE payload carries a ``label`` of ``partial`` or ``final``;
    ``partial_results=false`` switches the SSE stream to final-only mode.
    """
    degraded = False
    session_row: dict | None = None
    if stream:
        # UI semantics: the chat already started — report, don't abort.
        degraded |= await _soft_db(ensure_session(session_id))
        degraded |= await _soft_db(log_message(session_id, "user", body.content))
        try:
            session_row = await get_session(session_id)
        except Exception as exc:
            logger.warning("workspace lookup skipped (database): %s", exc)
            degraded = True
    else:
        # Lenient auto-create: CI/batch clients may write into a fresh id.
        await _db(ensure_session(session_id))
        await _db(log_message(session_id, "user", body.content))
        session_row = await _db(get_session(session_id))

    workspace, ws_degraded = await _resolve_workspace(
        session_id,
        body.working_dir,
        None if session_row is None else session_row.get("working_dir"),
        soft=stream,
    )
    degraded = bool(degraded or ws_degraded)
    agent_mode = _agent_mode_from_row(session_row)

    checkpointer, ck_degraded = await resolve_checkpointer()
    degraded = bool(degraded or ck_degraded)
    identity = _cost_identity(request, session_id)
    slash = await _resolve_slash_command(session_id, body.command or body.content)
    assignment = await _assignment_for_turn(request, session_row)
    overrides = assignment.overrides() if assignment else {}
    prompt_version = overrides.get("prompt_version")
    selection, migration = await _resolve_turn_model_or_raise(
        identity,
        overrides.get("model") or body.model,
        overrides.get("provider") or body.provider,
        sticky_key=_sticky_key(request),
        session_id=session_id,
        prompt_version=prompt_version,
        assignment=overrides or None,
        tier=(slash.tier if slash else None) or body.tier,
    )
    effective_provider = (
        migration.provider or overrides.get("provider") or body.provider
    )
    turn_agents_md = await _load_agents_md(workspace)
    with agents_md_scope(turn_agents_md):
        turn_epoch = await _prepare_turn_epoch(
            session_id, prompt_version, effective_provider, selection.model, workspace
        )
    prompt_fn = _versioned_prompt_fn(prompt_version) if prompt_version else None
    if turn_agents_md is not None and turn_agents_md.system_prompt:
        prompt_fn = _agents_md_prompt_fn(
            prompt_fn or build_system_prompt, turn_agents_md
        )
    if slash is not None:
        prompt_fn = _slash_prompt_fn(prompt_fn or build_system_prompt, slash)
    graph = _build_graph_or_raise(
        session_id,
        checkpointer,
        model=selection.model,
        provider=effective_provider,
        policy=_policy_for(
            session_id,
            body.permission_mode,
            body.allow_list,
            agent_mode=agent_mode,
            auto_approve=body.auto_approve,
        ),
        system_prompt_fn=prompt_fn,
        tool_choice=slash.tool_choice if slash else None,
        agent_mode=agent_mode,
    )
    config = default_run_config(session_id)
    # P-11: start the isolated shadow run before the primary turn so the two
    # variants overlap. The returned id only correlates the two event rows.
    shadow_turn_id = schedule_shadow(
        session_id=session_id,
        user_input=body.content,
        assignment=assignment,
        primary_model=selection.model,
        primary_provider=effective_provider,
        prompt_version=prompt_version,
        workspace=workspace,
    )
    primary_started = time.time()

    if stream:
        events = _stream_in_agent_mode(
            _stream_with_cost_identity(
                _stream_in_workspace(
                    stream_turn(graph, body.content, config), workspace
                ),
                identity,
                _tenant_id(request),
                epoch=turn_epoch,
                migration=migration,
            ),
            agent_mode,
        )

        async def record_stream(status: str) -> None:
            await _record_experiment_outcome(session_id, assignment, status)
            await _record_predictive_feedback(body.content)
            await _record_migration_outcome(session_id, migration, status)
            cost, _ = _turn_usage()
            record_primary_event(
                shadow_turn_id,
                session_id=session_id,
                experiment_id=assignment.experiment_id if assignment else "",
                variant=assignment.variant_name if assignment else "",
                prompt_version=prompt_version,
                model=selection.model,
                status=status,
                duration_ms=(time.time() - primary_started) * 1000,
                cost_usd=cost,
            )

        return StreamingResponse(
            _sse_turn(
                session_id,
                events,
                degraded,
                budget=selection,
                on_done=record_stream,
                partial_results=partial_results,
                agent_mode=agent_mode,
            ),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    try:
        with (
            agent_mode_scope(agent_mode),
            workspace_scope(workspace),
            with_cost_identity(identity),
            with_current_tenant(_tenant_id(request)),
            epoch_span_context(turn_epoch) if turn_epoch else nullcontext(),
            migration_span_context(migration),
        ):
            result = await run_turn(graph, body.content, config)
    except Exception as exc:
        logger.exception("API run failed (session_id=%s)", session_id)
        raise HTTPException(status_code=502, detail=f"run failed: {exc}") from exc

    await _record_experiment_outcome(session_id, assignment, result.status)
    await _record_predictive_feedback(body.content)
    await _record_migration_outcome(session_id, migration, result.status)
    cost, _ = _turn_usage()
    record_primary_event(
        shadow_turn_id,
        session_id=session_id,
        experiment_id=assignment.experiment_id if assignment else "",
        variant=assignment.variant_name if assignment else "",
        prompt_version=prompt_version,
        model=selection.model,
        status=result.status,
        duration_ms=(time.time() - primary_started) * 1000,
        cost_usd=cost,
    )
    if result.status == "ok" and result.reply:
        await _db(log_message(session_id, "assistant", result.reply))

    return _result_dict(
        session_id, result, degraded, budget=selection, agent_mode=agent_mode
    )


@router.post("/{session_id}/resume")
async def post_resume(
    request: Request,
    session_id: str,
    body: ResumeRequest,
    stream: bool = Query(False),
    partial_results: bool = Query(
        True,
        description=(
            "P-17: stream partial frames with explicit partial/final labels; "
            "false emits final frames only"
        ),
    ),
) -> Any:
    """Answer a pending permission interrupt (M-20, BACKLOG5 /resume).

    ``decision`` maps to the M-13/M-16 resume contract: ``allow`` →
    approve the tool call, ``deny`` → refuse it, ``always`` → approve and
    record the tool in the session allowlist. 409 when nothing is pending.
    ``?stream=true`` (M-24) forwards the continuation (tool execution +
    the agent's answer) as SSE instead of aggregating it. P-17: every
    frame carries a ``partial``/``final`` label; ``partial_results=false``
    emits final frames only.
    """
    session_row = _require_session(await _db(get_session(session_id)), session_id)
    workspace, ws_degraded = await _resolve_workspace(
        session_id,
        body.working_dir,
        session_row.get("working_dir"),
        soft=stream,
    )
    agent_mode = _agent_mode_from_row(session_row)

    checkpointer, ck_degraded = await resolve_checkpointer()
    degraded = bool(ws_degraded or ck_degraded)
    identity = _cost_identity(request, session_id)
    slash = await _resolve_slash_command(session_id, body.command, audit=False)
    assignment = await _assignment_for_turn(request, session_row)
    overrides = assignment.overrides() if assignment else {}
    prompt_version = overrides.get("prompt_version")
    selection, migration = await _resolve_turn_model_or_raise(
        identity,
        overrides.get("model") or body.model,
        overrides.get("provider") or body.provider,
        sticky_key=_sticky_key(request),
        session_id=session_id,
        prompt_version=prompt_version,
        assignment=overrides or None,
        tier=(slash.tier if slash else None) or body.tier,
    )
    effective_provider = (
        migration.provider or overrides.get("provider") or body.provider
    )
    turn_agents_md = await _load_agents_md(workspace)
    with agents_md_scope(turn_agents_md):
        turn_epoch = await _prepare_turn_epoch(
            session_id, prompt_version, effective_provider, selection.model, workspace
        )
    prompt_fn = _versioned_prompt_fn(prompt_version) if prompt_version else None
    if turn_agents_md is not None and turn_agents_md.system_prompt:
        prompt_fn = _agents_md_prompt_fn(
            prompt_fn or build_system_prompt, turn_agents_md
        )
    if slash is not None:
        prompt_fn = _slash_prompt_fn(prompt_fn or build_system_prompt, slash)
    graph = _build_graph_or_raise(
        session_id,
        checkpointer,
        model=selection.model,
        provider=effective_provider,
        policy=_policy_for(
            session_id,
            body.permission_mode,
            body.allow_list,
            agent_mode=agent_mode,
            auto_approve=body.auto_approve,
        ),
        system_prompt_fn=prompt_fn,
        tool_choice=slash.tool_choice if slash else None,
        agent_mode=agent_mode,
    )
    config = default_run_config(session_id)

    if not await has_pending_interrupt(graph, config):
        raise HTTPException(
            status_code=409, detail="no pending interrupt for this session"
        )
    state = await graph.aget_state(config)
    pending = get_pending_interrupt(state)

    answer = {"allow": "approve", "deny": "deny", "always": "always"}[body.decision]
    tool_name = pending.tool if pending else "batch"
    permission_log = f"permission {body.decision}: {tool_name}"

    if stream:
        degraded |= await _soft_db(log_message(session_id, "system", permission_log))
        events = _stream_in_agent_mode(
            _stream_with_cost_identity(
                _stream_in_workspace(stream_resume(graph, answer, config), workspace),
                identity,
                _tenant_id(request),
                epoch=turn_epoch,
                migration=migration,
            ),
            agent_mode,
        )

        async def record_stream(status: str) -> None:
            await _record_experiment_outcome(session_id, assignment, status)
            await _record_migration_outcome(session_id, migration, status)

        return StreamingResponse(
            _sse_turn(
                session_id,
                events,
                degraded,
                budget=selection,
                on_done=record_stream,
                partial_results=partial_results,
                agent_mode=agent_mode,
            ),
            media_type="text/event-stream",
            headers=_SSE_HEADERS,
        )

    try:
        with (
            agent_mode_scope(agent_mode),
            workspace_scope(workspace),
            with_cost_identity(identity),
            with_current_tenant(_tenant_id(request)),
            epoch_span_context(turn_epoch) if turn_epoch else nullcontext(),
            migration_span_context(migration),
        ):
            result = await run_resume(graph, answer, config)
    except Exception as exc:
        logger.exception("API resume failed (session_id=%s)", session_id)
        raise HTTPException(status_code=502, detail=f"resume failed: {exc}") from exc

    await _record_experiment_outcome(session_id, assignment, result.status)
    await _record_migration_outcome(session_id, migration, result.status)
    await _db(log_message(session_id, "system", permission_log))
    if result.status == "ok" and result.reply:
        await _db(log_message(session_id, "assistant", result.reply))

    return _result_dict(
        session_id, result, degraded, budget=selection, agent_mode=agent_mode
    )


class ExperimentFeedback(BaseModel):
    """Thumbs rating for the latest experiment event of a session (P-07)."""

    rating: Literal[-1, 1]


@router.post("/{session_id}/experiment/feedback")
async def post_experiment_feedback(session_id: str, body: ExperimentFeedback) -> dict:
    """Stamp user satisfaction on the session's latest A/B event (P-07).

    Best-effort: with the framework disabled or no database row to update the
    response is ``{"recorded": false}`` — never an error banner in the UI.
    """
    if not get_settings().experiments_enabled:
        return {"session_id": session_id, "recorded": False}
    try:
        recorded = await set_feedback(session_id, body.rating)
    except Exception as exc:
        logger.warning("experiment feedback skipped: %s", exc)
        recorded = False
    return {"session_id": session_id, "recorded": recorded}


@router.post("/{session_id}/predict")
async def post_predict(
    session_id: str, refresh: bool = Query(default=False)
) -> dict[str, Any]:
    """Debug view of the P-22 planner; never surfaces degrade as an error."""
    if not get_settings().predictive_planner_enabled:
        return {"session_id": session_id, "enabled": False, "prediction": None}
    try:
        from app.core.workflow.predictive_planner import get_predictive_planner

        planner = get_predictive_planner()
        prediction = (
            await planner.predict_now() if refresh else planner.last_prediction()
        )
        return {
            "session_id": session_id,
            "enabled": True,
            "running": planner.running,
            "prediction": prediction.to_dict() if prediction else None,
        }
    except Exception as exc:
        logger.warning("predictive planner debug view skipped: %s", exc)
        return {"session_id": session_id, "enabled": True, "prediction": None}


@router.patch("/{session_id}")
async def patch_session(session_id: str, body: SessionPatch) -> dict:
    """Partially update a session: agent mode and/or project directory (P-41).

    Only fields explicitly present in the JSON body (``model_fields_set``)
    are written: ``{"agent_mode": "plan"}`` switches the persistent mode
    without touching ``working_dir``; ``{"working_dir": null}`` closes the
    project without touching ``agent_mode``. An empty body is a 400.
    ``working_dir`` is validated through ``open_workspace`` (400 on an
    unusable path); invalid modes are rejected by the ``Literal`` (422).
    Returns the updated row so the UI can apply both settings at once.
    """
    current = _require_session(await _db(get_session(session_id)), session_id)
    fields = body.model_fields_set
    if not fields & {"agent_mode", "working_dir"}:
        raise HTTPException(status_code=400, detail="empty patch")

    row = current
    if "working_dir" in fields:
        if body.working_dir is None:
            row = _require_session(
                await _db(set_session_working_dir(session_id, None)), session_id
            )
            logger.info("session project closed: %s", session_id)
        else:
            try:
                workspace = open_workspace(body.working_dir)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            row = _require_session(
                await _db(set_session_working_dir(session_id, str(workspace))),
                session_id,
            )
            logger.info("session project opened: %s -> %s", session_id, workspace)

    if "agent_mode" in fields and body.agent_mode is not None:
        previous_mode = _agent_mode_from_row(row)
        new_mode = normalize_agent_mode(body.agent_mode)
        row = _require_session(
            await _db(set_session_agent_mode(session_id, new_mode)), session_id
        )
        _session_policies.pop(session_id, None)
        logger.info(
            "session agent mode switched: %s %s -> %s",
            session_id,
            previous_mode,
            new_mode,
        )
        if previous_mode != new_mode:
            try:
                emit_span(
                    span_type="mode.switch",
                    name="mode.switch",
                    attributes={
                        "session.id": session_id,
                        "mode.from": previous_mode,
                        "mode.to": new_mode,
                        "agent.mode": new_mode,
                    },
                )
            except (
                Exception
            ) as exc:  # pragma: no cover - observability never fails PATCH
                logger.debug("mode.switch span skipped: %s", exc)
    return row


@router.delete("/{session_id}")
async def delete_session(session_id: str) -> dict:
    """Soft-delete a session (M-20): flip ``status`` to ``closed``."""
    row = await _db(set_session_status(session_id, "closed"))
    _require_session(row, session_id)
    _session_policies.pop(session_id, None)
    logger.info("session soft-deleted: %s", session_id)

    # Trigger final memory extraction on session close (B-22)
    try:
        from app.core.memory.extractor import get_memory_extractor

        extractor = await get_memory_extractor()
        # Run final extraction for the entire session
        await extractor.extract_facts(session_id)
        logger.info(f"Final memory extraction completed for session {session_id}")
    except Exception as e:
        logger.error(
            f"Failed to perform final memory extraction for session {session_id}: {e}"
        )

    return {"session_id": session_id, "status": "closed"}


@router.post("/{session_id}/fork")
async def fork_session(
    session_id: str,
    body: ForkSessionRequest | None = None,
) -> dict:
    """Create a new branch from any session turn (B-09).

    Creates a new session that inherits state from the parent session
    up to the specified turn. Returns the new branch session ID.
    """
    body = body or ForkSessionRequest()
    branch_manager = get_branch_manager()

    try:
        branch_session_id = await branch_manager.fork_session(
            session_id=session_id,
            turn_id=body.turn_id,
            branch_name=body.branch_name,
        )

        logger.info("session forked: %s -> %s", session_id, branch_session_id)
        return {
            "session_id": session_id,
            "branch_session_id": branch_session_id,
            "turn_id": body.turn_id,
            "branch_name": body.branch_name,
        }
    except Exception as exc:
        logger.exception("session fork failed (session_id=%s)", session_id)
        raise HTTPException(status_code=400, detail=f"fork failed: {exc}") from exc


@router.get("/{session_id}/branches")
async def list_branches(session_id: str) -> BranchListResponse:
    """List all branches for a session (B-09)."""
    if await _db(get_session(session_id)) is None:
        raise HTTPException(status_code=404, detail=f"Session {session_id} not found")
    branch_manager = get_branch_manager()
    branches = await branch_manager.list_branches(session_id)

    branch_responses = []
    for branch in branches:
        branch_responses.append(
            BranchInfoResponse(
                id=branch["id"],
                name=branch["name"],
                parent_session_id=branch["parent_session_id"],
                parent_turn_id=branch["parent_turn_id"] or "",
                created_at=branch["created_at"].isoformat(),
                status=branch["status"],
                metadata=branch["metadata"],
            )
        )

    return BranchListResponse(branches=branch_responses, total=len(branch_responses))


@router.get("/{session_id}/branches/{branch_id}")
async def get_branch_info(session_id: str, branch_id: str) -> BranchInfoResponse:
    """Get information about a specific branch (B-09)."""
    branch_manager = get_branch_manager()
    branch_info = await branch_manager.get_branch_info(branch_id)

    if branch_info is None:
        raise HTTPException(status_code=404, detail=f"Branch {branch_id} not found")

    return BranchInfoResponse(
        id=branch_info["id"],
        name=branch_info["name"],
        parent_session_id=branch_info["parent_session_id"],
        parent_turn_id=branch_info["parent_turn_id"] or "",
        created_at=branch_info["created_at"].isoformat(),
        status=branch_info["status"],
        metadata=branch_info["metadata"],
    )


@router.delete("/{session_id}/branches/{branch_id}")
async def delete_branch(session_id: str, branch_id: str) -> dict:
    """Delete a branch session (B-09)."""
    branch_manager = get_branch_manager()
    success = await branch_manager.delete_branch(branch_id)

    if not success:
        raise HTTPException(status_code=404, detail=f"Branch {branch_id} not found")

    logger.info("branch deleted: %s", branch_id)
    return {"branch_id": branch_id, "status": "deleted"}


class MergeBranchRequest(BaseModel):
    """Request for merging a branch into the current session."""

    source_session_id: str = Field(..., description="ID of the branch session to merge")
    merge_strategy: str = Field(
        "append", description="Merge strategy: 'append', 'interleave', 'replace'"
    )
    conflict_resolution: str = Field(
        "manual", description="Conflict resolution: 'manual', 'auto', 'source'"
    )


class MergeBranchResponse(BaseModel):
    """Response for branch merge operation."""

    success: bool
    source_session: str
    target_session: str
    merge_strategy: str
    merged_turns: int
    merge_results: list[dict[str, Any]]
    conflicts_resolved: int
    merge_id: str


@router.post("/{session_id}/merge", response_model=MergeBranchResponse)
async def merge_branch(
    session_id: str, body: MergeBranchRequest
) -> MergeBranchResponse:
    """Merge a branch into the current session (B-10).

    Merges tool-call sequences from a branch session into the current session.
    Supports multiple merge strategies and conflict resolution options.
    """
    from app.core.observability.spans import timed_span

    @timed_span(
        span_type="branch.merge",
        name="branch.merge",
        attributes={
            "branch.source_session": body.source_session_id,
            "branch.target_session": session_id,
            "branch.merge_strategy": body.merge_strategy,
            "branch.conflict_resolution": body.conflict_resolution,
        },
    )
    async def _merge_branch():
        branch_manager = get_branch_manager()

        # Validate merge strategy
        valid_strategies = ["append", "interleave", "replace"]
        if body.merge_strategy not in valid_strategies:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid merge strategy. Must be one of: {valid_strategies}",
            )

        # Validate conflict resolution
        valid_resolutions = ["manual", "auto", "source"]
        if body.conflict_resolution not in valid_resolutions:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid conflict resolution. Must be one of: {valid_resolutions}",
            )

        # Perform the merge
        merge_result = await branch_manager.merge_branches(
            source_session_id=body.source_session_id,
            target_session_id=session_id,
            merge_strategy=body.merge_strategy,
            conflict_resolution=body.conflict_resolution,
        )

        # Generate merge ID for tracking
        merge_id = (
            f"merge-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        )

        # Update merge result with tracking ID
        merge_result["merge_id"] = merge_id

        logger.info(
            "Branch merged: %s -> %s using strategy '%s' (merge_id: %s)",
            body.source_session_id,
            session_id,
            body.merge_strategy,
            merge_id,
        )

        return merge_result

    try:
        merge_result = await _merge_branch()
        return MergeBranchResponse(
            success=merge_result["success"],
            source_session=merge_result["source_session"],
            target_session=merge_result["target_session"],
            merge_strategy=merge_result["merge_strategy"],
            merged_turns=merge_result["merged_turns"],
            merge_results=merge_result["merge_results"],
            conflicts_resolved=merge_result["conflicts_resolved"],
            merge_id=merge_result["merge_id"],
        )
    except Exception as e:
        logger.error(f"Failed to merge branch: {e}")
        raise HTTPException(status_code=400, detail=f"Failed to merge branch: {str(e)}")
