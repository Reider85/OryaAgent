"""LangGraph agent-loop (M-04) + permission gate (M-13) + failure recovery (M-28).

The core cycle of OryaAgent: user input -> LLM call -> tool calls ->
tool results -> LLM call, until the model answers without tool calls.

``build_graph(tools, model, checkpointer, policy)`` returns a compiled
``StateGraph`` with five nodes:

* ``agent``  — calls the chat model (the only place where the LLM is invoked);
* ``tools``  — ``langgraph.prebuilt.ToolNode`` executing the requested tools
  (parallel tool calls of a single AI message are executed concurrently by
  LangGraph itself). Its ``handle_tool_errors`` is wired to
  :func:`tool_error_text` (M-28): a failed call becomes a
  ``ToolMessage(status="error")`` instead of killing the run — langgraph
  1.2.x re-raises tool exceptions by default;
* ``human``  — permission review hook (M-13 ``app/core/permissions.py``).
  The node asks the policy to ``check()`` every pending tool call: an
  ``allow`` proceeds to the tool node, a ``deny`` returns refusal
  ``ToolMessage``s instead of executing anything, and an ``ask`` pauses the
  run with LangGraph's dynamic ``interrupt()`` so the UI (M-16) can collect
  the user's answer;
* ``assess`` — failure triage (M-28): looks at the tool results the ``tools``
  node just appended. No ``status="error"`` → back to ``agent`` (and the
  recovery budget resets). Errors and budget left → ``recover`` with
  ``recovery_rounds + 1``; budget exhausted → plain ``agent`` (no loop);
* ``recover`` — asks the model for alternative ways to perform the failed
  action (one tool call attempted per round) and feeds the answer through
  the same ``human`` permission gate. Its prompt nudge is invoke-local and
  is never written to the conversation history.

Edges: ``START -> agent``, ``agent -> human | tools | END`` (conditional:
tool calls pending and a policy present -> ``human``; otherwise ``tools``),
``tools -> assess``, ``recover -> human | tools | END`` (same conditional as
``agent``). The ``human`` node routes itself with ``Command(goto=...)`` — to
``tools`` when every call is allowed, to ``agent`` when any call was
refused; ``assess`` routes itself the same way.

The ask-pause is LangGraph's dynamic ``interrupt()`` inside the human node:
the run is checkpointed, the UI confirms the call and resumes with
``Command(resume=...)`` — see ``resume_command("approve" | "deny" |
"always")``. Refusals are batch-level: if any call in one AI message is
refused, the whole batch is refused (providers require exactly one
``ToolMessage`` per tool-call id).

Design constraints (see ``analytics/PROMPT_MVP.md`` §4, §9):

* the LLM is never called directly — the model instance is injected (built by
  the ``get_llm()`` seam of M-01);
* the tool list is never hardcoded here — it is injected by the caller
  (M-12 tool-registry);
* no ``langchain.agents.AgentExecutor`` — LangGraph only;
* ``recursion_limit`` is never hardcoded — it comes from the settings;
* neither are the M-28 recovery budgets — ``recovery_max_rounds`` /
  ``recovery_variants`` / ``llm_retry_attempts`` /
  ``llm_retry_backoff_seconds`` all come from the settings;
* no partner packages (``langchain_anthropic`` / ``langchain_openai`` / ...)
  are imported by this module.

Usage::

    from app.core.graph import build_graph, default_run_config
    from app.core.permissions import get_policy
    from app.db.checkpoints import get_checkpointer

    checkpointer = await get_checkpointer()
    graph = build_graph(tools, model, checkpointer, get_policy())
    result = await graph.ainvoke(
        {"messages": [HumanMessage("hi")]},
        default_run_config(session_id),
    )
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
import uuid
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, NotRequired, Optional, Protocol

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import ToolException
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.managed import RemainingSteps
from langgraph.types import Command, interrupt

from app.core.chaos import ChaosFault, maybe_delay
from app.core.config import get_settings
from app.core.observability.pii import mask_text
from app.core.observability.spans import (
    ORYA_SPAN_KEY,
    current_turn_trace_id,
    emit_span,
)
from app.core.security import sanitize_untrusted, session_id_from_config
from app.prompts.max_steps import (
    DOOM_LOOP_PROMPT,
    MAX_STEPS_PROMPT,
    STEP_LIMIT_FALLBACK,
    STOP_CONDITION_PROMPT,
)

logger = logging.getLogger(__name__)

#: Signature of the optional system-prompt builder injected into the graph.
#: M-05 (``app/core/prompt.py``) plugs its ``build_system_prompt`` in here —
#: the agent-loop itself must not import the prompt module (M-05 depends on
#: M-04, not the other way round).
SystemPromptFn = Callable[
    [Any, Sequence[Any]],
    "str | BaseMessage | Sequence[BaseMessage] | None",
]

#: Signature of the optional context trimmer injected into the graph.
#: M-06 (``app/core/context.py``) plugs its ``trim_messages`` in here —
#: the agent-loop itself must not import the context module (M-04 depends
#: on neither M-05 nor M-06; both are injected as seams).
TrimFn = Callable[[list[BaseMessage]], list[BaseMessage]]


class RecoveryState(MessagesState):
    """Graph state: the message list plus the M-28 recovery budget.

    ``recovery_rounds`` counts the consecutive failed tool batches the
    ``assess`` node has forwarded to ``recover``. It resets to ``0`` on a
    clean batch and at the start of a fresh user turn, and it never grows
    past ``settings.recovery_max_rounds`` — so a persistently failing tool
    cannot loop: after the budget is spent the run stays on the plain
    ``agent -> tools`` path until the model gives up (or the LangGraph
    ``recursion_limit`` stops it).

    ``int`` (not ``Annotated``) on purpose: the key is written whole, never
    incremented by a reducer, and checkpoints predating M-28 simply lack it
    (``state.get("recovery_rounds") or 0``).

    BETA-LIMITS: ``stop_reason`` is the human-readable reason the turn was
    finalized early (``doom_loop`` / ``recursion_guard`` / ``condition``);
    ``remaining_steps`` is LangGraph's managed countdown used to finalize
    before the hard ``recursion_limit`` can raise.
    """

    recovery_rounds: int
    #: P-21: set when a symbolic shortcut bypassed the executor LLM this turn.
    symbolic_used: bool
    #: P-21: a prepared rename exceeded the file cap and needs user approval.
    symbolic_confirm: bool
    #: BETA-LIMITS: reason for the soft finalize (empty = natural stop).
    stop_reason: str
    #: BETA-LIMITS: managed LangGraph countdown to ``recursion_limit``.
    remaining_steps: RemainingSteps
    #: P-34: session todo plan (checkpointed; mirrored in the DFC HOT layer).
    todo: NotRequired[list[dict[str, Any]]]
    #: Workspace snapshot captured at the start of the current user turn; the
    #: completion report diffs it against the workspace after the turn and it
    #: survives permission pauses in the checkpointer.
    turn_snapshot: NotRequired[dict[str, Any]]


#: Name of the M-28 alternatives node — also used by the runtime to keep
#: its intermediate prose out of the streamed assistant reply.
RECOVER_NODE_NAME = "recover"

#: Marker stamped on the AI message produced by the recover node so the
#: final-answer fallback never mistakes it for the real answer.
RECOVER_MESSAGE_MARKER = "orya_recover"

#: BETA-LIMITS: text-only node that ends the turn on a stop condition.
FINALIZE_NODE_NAME = "finalize"


def _finalize_prompt(reason: str) -> str:
    """Pick the model-facing directive for a soft stop (BETA-LIMITS)."""
    if reason == "doom_loop":
        return DOOM_LOOP_PROMPT
    if reason in {"recursion_guard", "max_steps"}:
        return MAX_STEPS_PROMPT
    return STOP_CONDITION_PROMPT


def tool_call_signature(call: Mapping[str, Any]) -> str:
    """Canonical identity of one tool call: name + stable argument digest.

    Key order and provider-generated call ids must not defeat doom-loop
    detection, so arguments are serialized with ``sort_keys=True`` and
    hashed. Anything that is not JSON-serializable falls back to ``str``.
    """
    name = str(call.get("name") or "")
    args = call.get("args") or {}
    try:
        payload = json.dumps(args, sort_keys=True, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        payload = str(args)
    return f"{name}:{hashlib.sha256(payload.encode('utf-8')).hexdigest()}"


def _turn_tool_calls(messages: Sequence[BaseMessage]) -> list[dict[str, Any]]:
    """Tool calls requested in the current user turn, in order.

    A new turn starts after the last ``HumanMessage``; calls from earlier
    turns must not contribute to the doom-loop counter.
    """
    start = 0
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            start = index + 1
            break
    calls: list[dict[str, Any]] = []
    for message in messages[start:]:
        if isinstance(message, AIMessage):
            calls.extend(dict(call) for call in (message.tool_calls or ()))
    return calls


def is_doom_loop(messages: Sequence[BaseMessage], threshold: int) -> bool:
    """True when the last ``threshold`` calls are identical (BETA-LIMITS).

    Mirrors opencode's detector: same tool name and identical arguments
    repeated N times in a row. ``threshold <= 0`` disables the check.
    """
    if threshold <= 0:
        return False
    calls = _turn_tool_calls(messages)
    if len(calls) < threshold:
        return False
    signatures = {tool_call_signature(call) for call in calls[-threshold:]}
    return len(signatures) == 1


def _remaining_steps(state: Any) -> int | None:
    """Managed LangGraph countdown, when the real graph injected it."""
    remaining = state.get("remaining_steps") if isinstance(state, Mapping) else None
    return remaining if isinstance(remaining, int) else None


def _remaining_low(state: Any, settings: Any, *, extra: int = 0) -> bool:
    """True when the hard recursion limit is close enough to finalize now."""
    remaining = _remaining_steps(state)
    if remaining is None:
        return False
    reserve = max(0, int(settings.agent_finalize_reserve)) + max(0, extra)
    return remaining <= reserve


def _unanswered_tool_calls(
    messages: Sequence[BaseMessage],
) -> list[dict[str, Any]]:
    """Calls of the latest AI message that still lack a ``ToolMessage``."""
    last_ai = -1
    for index in range(len(messages) - 1, -1, -1):
        message = messages[index]
        if isinstance(message, AIMessage) and getattr(message, "tool_calls", None):
            last_ai = index
            break
    if last_ai < 0:
        return []
    answered: set[str] = set()
    for message in messages[last_ai + 1 :]:
        if isinstance(message, ToolMessage):
            call_id = getattr(message, "tool_call_id", None)
            if call_id:
                answered.add(str(call_id))
    calls = getattr(messages[last_ai], "tool_calls", None) or []
    return [dict(call) for call in calls if str(call.get("id")) not in answered]


def _stop_reason(
    state: Any,
    until: Callable[[RecoveryState], bool] | None = None,
) -> str:
    """Reason the next step must be a text-only finalize (BETA-LIMITS).

    Order matches :func:`route_after_agent`: an explicit doom loop wins,
    then the recursion guard, then a caller-supplied ``until`` condition.
    """
    explicit = str(state.get("stop_reason") or "") if isinstance(state, Mapping) else ""
    if explicit:
        return explicit
    settings = get_settings()
    messages = state.get("messages") if isinstance(state, Mapping) else None
    messages = messages or []
    if settings.doom_loop_threshold > 0 and is_doom_loop(
        messages, settings.doom_loop_threshold
    ):
        return "doom_loop"
    if settings.agent_soft_stop_enabled and _remaining_low(state, settings):
        return "recursion_guard"
    if until is not None:
        try:
            if until(state):
                return "condition"
        except Exception:  # pragma: no cover - caller fault must not break the loop
            logger.warning("until() stop condition failed", exc_info=True)
    return "condition"


class DecisionLike(Protocol):
    """Minimal decision shape returned by ``PolicyLike.check`` (M-13)."""

    action: str
    reason: str


class PolicyLike(Protocol):
    """Minimal permission-policy contract used by the graph (M-13).

    The real implementation lives in ``app/core/permissions.py`` (M-13);
    M-04 only depends on the shape, so the graph stays testable with plain
    mocks.
    """

    def check(self, tool_call: dict) -> DecisionLike:
        """Decide for one pending tool call: ``allow`` / ``deny`` / ``ask``."""
        ...

    def record_session_allow(self, tool_name: str) -> None:
        """Remember "Approve & don't ask again for this tool in session"."""
        ...


#: Resume answers that approve a paused tool call (M-16 UI buttons).
#: The empty string is the legacy "approved, no extra data" marker of
#: ``resume_command()`` from M-04.
_APPROVE_STRINGS = frozenset({"", "approve", "approved", "yes", "y", "always"})


def _is_approved(answer: Any) -> bool:
    """Interpret a ``Command(resume=...)`` answer as approve/deny.

    Unknown values are denied (fail-closed): a resumed run must never
    execute a destructive call on an ambiguous answer.
    """
    if answer is True:
        return True
    return isinstance(answer, str) and answer.strip().lower() in _APPROVE_STRINGS


def _is_always(answer: Any) -> bool:
    """True when the answer is the "don't ask again this session" variant."""
    return isinstance(answer, str) and answer.strip().lower() == "always"


def route_after_agent(
    state: MessagesState,
    policy: PolicyLike | None = None,
    *,
    until: Callable[[RecoveryState], bool] | None = None,
) -> str:
    """Route the agent node: ``human`` with a policy, else ``tools``.

    Both destinations are only taken when tool calls are pending; without
    tool calls the run ends. With a policy present the batch goes through
    the ``human`` permission-review node first (M-13).

    BETA-LIMITS adds condition-based exits before any tool executes:

    * a detected doom loop goes to ``human`` (``doom_loop_action="ask"``)
      or straight to ``finalize``;
    * a near-exhausted ``recursion_limit`` goes to ``finalize``;
    * a caller-supplied ``until(state)`` condition goes to ``finalize``.
    """
    messages = state.get("messages") or []
    if not messages:
        return END
    last = messages[-1]
    if not getattr(last, "tool_calls", None):
        return END
    if state.get("stop_reason"):
        return FINALIZE_NODE_NAME
    settings = get_settings()
    if settings.doom_loop_threshold > 0 and is_doom_loop(
        messages, settings.doom_loop_threshold
    ):
        if settings.doom_loop_action == "ask" and policy is not None:
            return "human"
        return FINALIZE_NODE_NAME
    if settings.agent_soft_stop_enabled and _remaining_low(state, settings):
        return FINALIZE_NODE_NAME
    if until is not None:
        try:
            if until(state):
                return FINALIZE_NODE_NAME
        except Exception:  # pragma: no cover - caller fault must not break the loop
            logger.warning("until() stop condition failed", exc_info=True)
    if policy is not None:
        return "human"
    return "tools"


def _bind_tools(
    model: Any, tools: Sequence[Any], *, tool_choice: str | None = None
) -> Any:
    """Bind tools to the chat model (PROMPT_MVP M-12: ``graph.bind_tools``).

    Real providers (ChatAnthropic, ChatOpenAI, ...) implement
    ``bind_tools()``; test doubles and minimal fake models may raise
    ``NotImplementedError`` or lack the method entirely. The agent-loop
    must keep working either way - LangGraph's ``ToolNode`` executes
    whatever tool calls the model emits - so binding failures degrade
    to an unbound model with a debug log instead of crashing.

    P-38: ``tool_choice`` is forwarded to ``bind_tools`` for the planner
    preset. Providers that reject it degrade to an unrestricted binding.
    """
    bind = getattr(model, "bind_tools", None)
    if bind is None or not tools:
        return model
    kwargs = {"tool_choice": tool_choice} if tool_choice else {}
    try:
        return bind(list(tools), **kwargs)
    except NotImplementedError:
        logger.debug(
            "Model %s does not support bind_tools; running unbound",
            type(model).__name__,
        )
        return model
    except (TypeError, ValueError):
        if not kwargs:
            raise
        logger.debug(
            "Model %s rejected tool_choice=%s; running unrestricted",
            type(model).__name__,
            tool_choice,
        )
        try:
            return bind(list(tools))
        except NotImplementedError:
            return model


def _refusal_messages(refusals: Sequence[tuple[dict, str]]) -> list[ToolMessage]:
    """Build the refusal ``ToolMessage`` for each refused tool call."""
    return [
        ToolMessage(
            content=reason,
            tool_call_id=call.get("id", ""),
            name=call.get("name", ""),
        )
        for call, reason in refusals
    ]


# --- M-28: failure recovery -------------------------------------------------

#: Upper bound for one exponential backoff step of an LLM call (M-28).
_MAX_BACKOFF_SECONDS = 30.0

#: HTTP statuses where retrying an LLM call cannot help (M-28).
_NON_RETRYABLE_STATUS = frozenset({400, 401, 403, 404, 422})

#: Exception class names providers use for the same "don't retry" cases.
_NON_RETRYABLE_ERRORS = frozenset(
    {
        "AuthenticationError",
        "PermissionDeniedError",
        "BadRequestError",
        "NotFoundError",
        "UnprocessableEntityError",
        "InvalidRequestError",
        "ValidationError",
    }
)

#: Per-failure error text cap inside the recovery nudge (chars).
NUDGE_ERROR_CHARS = 500

#: How many failed calls a single nudge lists (the batch may be wider).
NUDGE_MAX_FAILURES = 5


def _is_retryable(exc: Exception) -> bool:
    """True when a failed LLM provider call is worth retrying (M-28).

    Network hiccups, timeouts, 429/5xx — yes. Authentication, permission
    and malformed-request failures repeat identically forever, so they are
    surfaced immediately. A closed pooled transport (``Cannot send a
    request, as the client has been closed``) also repeats on the same
    model instance, so retrying it only delays the error.
    ``asyncio.CancelledError`` and friends are ``BaseException``s and never
    reach this check.
    """
    status = getattr(exc, "status_code", None)
    if isinstance(status, int) and status in _NON_RETRYABLE_STATUS:
        return False
    if "client has been closed" in str(exc).lower():
        return False
    return type(exc).__name__ not in _NON_RETRYABLE_ERRORS


async def _ainvoke_with_retry(
    model: Any,
    messages: Sequence[BaseMessage],
    *,
    attempts: int,
    base_delay: float,
) -> Any:
    """Call ``model.ainvoke`` with retries and exponential backoff (M-28).

    A provider failure currently aborts the whole turn (the API layer
    surfaces it as ``status="error"``). Retrying here makes transient
    rate-limits and network blips invisible to the user.

    Args:
        model: The bound chat model (``bind_tools`` result).
        messages: Full prompt for this call.
        attempts: Total attempts — ``1`` disables retries.
        base_delay: First delay in seconds (``1, 2, 4, ...`` capped at
            ``_MAX_BACKOFF_SECONDS``). ``0`` retries instantly (tests).

    Returns: the model's response. Re-raises the last (or a
    non-retryable) exception once the budget is spent.
    """
    tries = max(1, attempts)
    delay = max(0.0, base_delay)
    for attempt in range(1, tries + 1):
        try:
            await maybe_delay(ChaosFault.LLM_DELAY)
            return await model.ainvoke(messages)
        except Exception as exc:
            if attempt >= tries or not _is_retryable(exc):
                raise
            logger.warning(
                "LLM call failed (attempt %d/%d): %s — retrying in %.2fs",
                attempt,
                tries,
                exc,
                delay,
            )
            if delay > 0:
                await asyncio.sleep(delay)
            delay = min(delay * 2, _MAX_BACKOFF_SECONDS)
    raise AssertionError("unreachable: the retry loop always returns or raises")


def tool_error_text(exc: Exception) -> str:
    """Render a failed tool call as its ``ToolMessage(status="error")`` body (M-28).

    Passed to ``ToolNode(handle_tool_errors=...)``: since langgraph 1.2.x the
    node **re-raises** tool failures by default (only argument-validation
    ``ToolInvocationError`` is converted), which aborts the whole turn — that
    is exactly the "an unsuccessful action stops the agent" symptom this
    ticket fixes. With this handler the failure becomes data the model (and
    the ``assess``/``recover`` pair) can act on.

    Our tools raise ``ToolException`` with a clean, model-actionable message;
    anything else is a bug in the tool — it keeps its class name and is
    logged with a traceback, but still reaches the model so the run survives.

    The ``Exception`` annotation is load-bearing: langgraph's
    ``_infer_handled_types()`` reads it to decide which failures are
    converted (``GraphBubbleUp`` interrupts and invalid resume values are
    re-raised by the tool node before this handler is ever consulted).
    """
    if isinstance(exc, ToolException):
        return str(exc)
    logger.error("tool call raised %s", type(exc).__name__, exc_info=exc)
    return f"{type(exc).__name__}: {exc}"


def _failed_tool_messages(messages: Sequence[BaseMessage]) -> list[ToolMessage]:
    """Errors of the batch the tool node just appended (M-28 triage input).

    Walks back over the trailing run of ``ToolMessage``s and stops at the
    AI message that requested them, collecting only ``status="error"``
    results — permission refusals carry no status, so a denied call never
    triggers recovery.
    """
    failed: list[ToolMessage] = []
    for message in reversed(list(messages)):
        if isinstance(message, ToolMessage):
            if message.status == "error":
                failed.append(message)
            continue
        break
    failed.reverse()
    return failed


def recovery_nudge(messages: Sequence[BaseMessage], *, variants: int) -> HumanMessage:
    """Build the invoke-local "propose alternatives" nudge (M-28).

    The recover node appends this to the prompt **without** persisting it:
    history stays free of repeated recovery chatter, and each round frames
    the fresh failures itself.

    Error payloads are tool output — untrusted model-facing data — so every
    error body is framed with :func:`sanitize_untrusted` (M-22), which also
    audits a suspected injection and never raises.

    Args:
        messages: Current conversation (the failed batch is at its tail).
        variants: How many alternative approaches to ask for
            (``settings.recovery_variants``).
    """
    failed = _failed_tool_messages(messages)[:NUDGE_MAX_FAILURES]
    calls_by_id: dict[str, dict] = {}
    for message in reversed(list(messages)):
        if isinstance(message, AIMessage) and getattr(message, "tool_calls", None):
            calls_by_id = {str(call.get("id")): call for call in message.tool_calls}
            break

    lines = ["# Recovery: the previous action failed", ""]
    for message in failed:
        call = calls_by_id.get(str(message.tool_call_id)) or {}
        args = call.get("args") or {}
        try:
            args_text = json.dumps(args, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            args_text = str(args)
        name = message.name or str(call.get("name") or "unknown")
        body = message.content
        if not isinstance(body, str):
            body = json.dumps(body, ensure_ascii=False, default=str)
        lines.append(f"- tool `{name}` with args {args_text}:")
        lines.append(sanitize_untrusted(body[:NUDGE_ERROR_CHARS], source="tool_error"))
        lines.append("")
    lines.append(
        f"Do not end the turn on this failure. First enumerate up to {variants} "
        "alternative ways to reach the same goal (another tool, different "
        "arguments, a different strategy), then act on the best one: call "
        "EXACTLY ONE tool. If no alternative can work, reply with a short "
        "explanation and no tool call."
    )
    return HumanMessage(content="\n".join(lines))


def _emit_user_decision_span(
    tool_name: str,
    action: str,
    *,
    session_allow: bool = False,
    reason: str | None = None,
) -> None:
    """Emit user decision span (A-03 audit-log spans)."""
    try:
        settings = get_settings()
        if not settings.permission_audit_enabled:
            return

        attributes = {
            "permission.tool": tool_name,
            "permission.action": action,
        }
        if session_allow:
            attributes["permission.session_allow"] = "true"
        if reason:
            attributes["permission.reason"] = reason

        emit_span(
            span_type="agent.permission",
            name=f"agent.permission:{tool_name}",
            attributes=attributes,
            status=action,
            provider="",  # Not applicable for permission spans
            model="",  # Not applicable for permission spans
        )
    except (
        Exception
    ):  # pragma: no cover - defensive: observability never breaks the agent
        logger.warning("User decision span emission failed", exc_info=True)


def build_human_node(
    policy: PolicyLike | None,
    *,
    can_interrupt: bool = True,
    doom_loop_threshold: int | None = None,
    doom_loop_action: str | None = None,
) -> Callable[[MessagesState], Awaitable[Command]]:
    """Build the ``human`` node — the permission-review hook (M-13).

    The node reviews every tool call requested by the last AI message with
    ``policy.check()``:

    * ``allow`` — the call proceeds to the tool node;
    * ``deny``  — every call in the batch gets a refusal ``ToolMessage`` and
      the loop continues at ``agent`` (nothing is executed);
    * ``ask``   — the run pauses via ``interrupt()``; the UI (M-16) resumes
      with ``resume_command("approve" | "deny" | "always")``. ``always``
      records the tool in the policy's session allowlist. When interruption
      is unavailable (no checkpointer) the call is denied (fail-closed).

    Batch semantics: once any call is refused, the whole batch is refused
    and no further prompts are shown — providers require exactly one
    ``ToolMessage`` per tool-call id, so a partially executed batch would
    desync the conversation history.

    The node routes itself with ``Command(goto=...)``: ``tools`` when every
    call is allowed, ``agent`` when any call was refused.
    """

    async def human_node(state: MessagesState) -> Command:
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        tool_calls = list(getattr(last, "tool_calls", None) or [])
        if policy is None or not tool_calls:
            return Command(goto="tools")

        settings = get_settings()
        threshold = (
            doom_loop_threshold
            if doom_loop_threshold is not None
            else settings.doom_loop_threshold
        )
        action = (
            doom_loop_action
            if doom_loop_action is not None
            else settings.doom_loop_action
        )
        if threshold > 0 and is_doom_loop(messages, threshold):
            pending = tool_calls[-1]
            name = str(pending.get("name", ""))
            reason_text = (
                f'Possible doom loop: "{name}" called {threshold} times '
                "with identical arguments"
            )
            if action == "ask" and getattr(policy, "auto_approve", False):
                # UI Auto Approve: no doom-loop confirmation prompt.
                logger.info("Doom loop auto-approved: %s", name)
            elif action == "ask" and can_interrupt:
                answer = interrupt(
                    {
                        "tool": name,
                        "args": pending.get("args") or {},
                        "reason": reason_text,
                    }
                )
                if not _is_approved(answer):
                    _emit_user_decision_span(name, "user_deny", reason="doom_loop")
                    refusals = _refusal_messages(
                        [(call, f"Denied: {reason_text}") for call in tool_calls]
                    )
                    return Command(
                        goto=FINALIZE_NODE_NAME,
                        update={
                            "messages": refusals,
                            "stop_reason": "doom_loop",
                        },
                    )
                logger.info("Doom loop approved by user: %s", name)
            else:
                reason = (
                    "Denied: doom loop detected"
                    if action == "ask"
                    else "Tools disabled: doom loop detected"
                )
                refusals = _refusal_messages([(call, reason) for call in tool_calls])
                return Command(
                    goto=FINALIZE_NODE_NAME,
                    update={"messages": refusals, "stop_reason": "doom_loop"},
                )

        refusals: list[tuple[dict, str]] = []
        for call in tool_calls:
            name = str(call.get("name", ""))
            decision = policy.check(call)
            if decision.action == "deny":
                logger.info("Permission denied by policy: %s", decision.reason)
                refusals.append((call, f"Denied by policy: {decision.reason}"))
                continue
            if decision.action != "ask":
                continue
            if not can_interrupt:
                refusals.append((call, "Denied: permission prompting unavailable"))
                # A-03: Emit fail-closed span (no checkpointer)
                _emit_user_decision_span(name, "deny", reason="no_checkpointer")
                continue
            if refusals:
                refusals.append(
                    (call, "Denied: another call in this batch was refused")
                )
                continue
            answer = interrupt(
                {
                    "tool": name,
                    "args": call.get("args") or {},
                    "reason": decision.reason,
                }
            )
            if not _is_approved(answer):
                logger.info("User denied tool call: %s", name)
                refusals.append((call, "Denied by user"))
                # A-03: Emit user deny span
                _emit_user_decision_span(name, "user_deny")
                continue
            if decision.no_persist:
                from app.core.agents_md.context import approve_protected_file

                approve_protected_file(str(call.get("args", {}).get("path", "")))
            if _is_always(answer):
                if not decision.no_persist:
                    policy.record_session_allow(name)
                # A-03: Emit user always span (session allowlist)
                _emit_user_decision_span(
                    name, "user_always", session_allow=not decision.no_persist
                )

        if not refusals:
            return Command(goto="tools")

        # A-03: Emit batch refusal span if there are multiple refusals
        if len(refusals) > 1:
            tool_names = [str(call.get("name", "")) for call, _ in refusals]
            _emit_user_decision_span(
                "batch",
                "deny",
                reason=f"permission.tools={','.join(tool_names)}",
            )

        # Batch semantics: one refusal refuses the whole batch — every
        # tool-call id must receive exactly one ToolMessage, so calls that
        # were approved (or allowed) still need a refusal placeholder.
        explicit = {call.get("id"): reason for call, reason in refusals}
        batch_refusals = [
            (
                call,
                explicit.get(call.get("id"))
                or "Denied: another call in this batch was refused",
            )
            for call in tool_calls
        ]
        return Command(
            goto="agent",
            update={"messages": _refusal_messages(batch_refusals)},
        )

    return human_node


def _result_messages(result: Any) -> list[Any]:
    """Extract the message list from a ToolNode result (list or dict)."""
    if isinstance(result, list):
        return list(result)
    if isinstance(result, dict):
        return list(result.get("messages") or [])
    return []


def _pending_tool_calls(state: Any) -> list[dict[str, Any]]:
    """The tool calls of the latest AI message in *state* (A-16 input)."""
    messages = (state.get("messages") if isinstance(state, dict) else None) or []
    for message in reversed(messages):
        calls = getattr(message, "tool_calls", None)
        if isinstance(message, AIMessage) and calls:
            return [dict(call) for call in calls]
    return []


_TOOL_INPUT_SUMMARY_CHARS = 200
_TOOL_OUTPUT_CAP = 2000


def _emit_tool_call_spans(
    tool_calls: Sequence[dict[str, Any]],
    result: Any,
    started: float,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, str]:
    """Emit one ``tool.call`` span per executed call (A-16); map id → span id.

    A-17: ``extra`` attributes (e.g. security.incident) are merged into every span.

    Attribute names follow the agent_obs SDK (``observability.py`` /
    ``content_sampling.attach_tool_content``): ``tool.name``,
    ``tool.input_summary`` (≤200 chars, PII-masked), ``tool.input_sha256``,
    ``tool.input_chars``, ``tool.output_text`` (PII-masked, capped).
    Gated by ``settings.agent_obs_enabled``; never raises.
    """
    span_ids: dict[str, str] = {}
    if not tool_calls:
        return span_ids
    try:
        if not get_settings().agent_obs_enabled:
            return span_ids
    except Exception:  # pragma: no cover - settings fault -> no spans
        return span_ids
    # A-17: merge extra attributes (e.g. security.incident from incident scope)
    extra_attrs: dict[str, Any] = dict(extra or {})
    by_id: dict[str, ToolMessage] = {}
    for message in _result_messages(result):
        if isinstance(message, ToolMessage):
            call_id = getattr(message, "tool_call_id", None)
            if call_id:
                by_id[str(call_id)] = message
    for call in tool_calls:
        try:
            name = str(call.get("name") or "")
            call_id = str(call.get("id") or "")
            args_text = json.dumps(
                call.get("args") or {}, default=str, ensure_ascii=False
            )
            message = by_id.get(call_id)
            attributes: dict[str, Any] = {
                "tool.name": name,
                "tool.input_summary": mask_text(args_text)[:_TOOL_INPUT_SUMMARY_CHARS],
                "tool.input_sha256": hashlib.sha256(
                    args_text.encode("utf-8")
                ).hexdigest(),
                "tool.input_chars": len(args_text),
            }
            # A-17: merge extra attributes (e.g. security.incident)
            if extra_attrs:
                attributes.update(extra_attrs)
            status = "ok"
            if message is not None:
                if getattr(message, "status", None) == "error":
                    status = "error"
                output = message.content
                if not isinstance(output, str):
                    output = str(output)
                attributes["tool.output_text"] = mask_text(output)[:_TOOL_OUTPUT_CAP]
            span_id = emit_span(
                span_type="tool.call",
                name=f"tool.call:{name}",
                attributes=attributes,
                status=status,
                start_time=started,
            )
            if span_id and call_id:
                span_ids[call_id] = span_id
        except Exception:  # pragma: no cover - defensive
            logger.warning("tool.call span emission failed", exc_info=True)
    return span_ids


def _stamp_tool_messages(result: Any, *, span_ids: dict[str, str] | None = None) -> Any:
    """Stamp ToolMessages with the turn trace id (A-06), best-effort.

    Tool results carry the turn root (``trace_id``); since A-16 they also
    carry the ``span_id`` of their ``tool.call`` span when one was emitted.
    The stamp rides on ``additional_kwargs`` into the checkpoint and the
    JSONL projection — the cross-link to the Langfuse turn trace.
    """
    trace_id = current_turn_trace_id()
    if trace_id is None:
        return result
    for message in _result_messages(result):
        kwargs = getattr(message, "additional_kwargs", None)
        if not isinstance(kwargs, dict):
            continue
        stamp: dict[str, str] = {"trace_id": trace_id}
        if span_ids:
            call_id = getattr(message, "tool_call_id", None)
            if call_id and str(call_id) in span_ids:
                stamp["span_id"] = span_ids[str(call_id)]
        kwargs[ORYA_SPAN_KEY] = stamp
    return result


def build_graph(
    tools: Sequence[Any],
    model: Any,
    checkpointer: Any = None,
    policy: PolicyLike | None = None,
    *,
    system_prompt_fn: SystemPromptFn | None = None,
    trim_fn: TrimFn | None = None,
    symbolic_classifier: Any = None,
    session_id: str | None = None,
    tool_choice: str | None = None,
    until: Callable[[RecoveryState], bool] | None = None,
) -> CompiledStateGraph:
    """Build the agent-loop graph.

    Args:
        tools: LangChain tools bound to the model (M-12 tool-registry).
        model: Chat model instance created via the ``get_llm()`` seam (M-01).
        checkpointer: LangGraph checkpointer (e.g. ``AsyncPostgresSaver``).
            ``None`` disables checkpointing (unit tests, one-shot runs).
        policy: Permission policy (M-13). When omitted, tool calls are not
            gated — they go straight to the tool node. When present, the
            batch passes the ``human`` review node (deny / ask via
            ``interrupt()``). Note: ``interrupt()`` requires a checkpointer;
            without one, ``ask`` decisions are denied (fail-closed).
        system_prompt_fn: Optional callable ``(state, tools) -> str |
            BaseMessage | Sequence[BaseMessage] | None`` used to prepend a
            system prompt. M-05 injects ``build_system_prompt`` here.
        trim_fn: Optional callable ``(messages) -> messages`` used to trim
            the history to the context-window budget before the model
            call. M-06 injects ``trim_messages`` here; the system prompt
            is built after trimming and never enters the state.
        symbolic_classifier: Optional injected P-21 classifier; ``session_id``
            is forwarded to its LSP tool calls for span attribution.
        tool_choice: Optional P-38 planner restriction (``"none"``) applied
            to the first ``agent`` call only; later calls and recovery are
            unrestricted.
        until: Optional BETA-LIMITS stop condition (opencode's ``until``).
            Checked after the model requests tools and before they execute;
            a true result routes to the text-only ``finalize`` node.

    Symbolic shortcut (P-21): when enabled, a deterministic rename/format/
    imports intent is executed directly before ``agent`` and the turn ends
    without an executor LLM call. Any failure (missing tool, denied policy,
    tool error) falls back to the regular path.

    Failure recovery (M-28): a tool batch containing an error result is
    routed by ``assess`` to ``recover``, which asks the model (up to
    ``settings.recovery_max_rounds`` consecutive times) for alternative
    ways to perform the failed action and tries one of them — always
    through the ``human`` permission gate. Transient provider failures
    are retried with exponential backoff (``settings.llm_retry_attempts``)
    before they surface to the API layer. Denials (policy or user) are
    not errors: they never trigger recovery.

    Returns:
        The compiled LangGraph state graph. ``tools`` are bound to the
        model via ``bind_tools`` when the model supports it (M-12);
        models without ``bind_tools`` (test doubles) run unbound.
    """
    graph = StateGraph(RecoveryState)
    tool_list = list(tools)

    async def tools_node(
        state: RecoveryState,
        # langgraph matches the *string* "Optional[RunnableConfig]" when
        # scanning node signatures under `from __future__ import annotations`.
        config: Optional[RunnableConfig] = None,  # noqa: UP045
    ) -> Any:
        """Run the tool batch through hooks framework, emit tool.call spans (A-16), stamp (A-06).

        The batch is timed as a whole (LangGraph runs the parallel calls
        concurrently — per-tool wall time is not observable here) and one
        span is emitted per call with the shared window. Each ToolMessage
        is stamped with its span id for the JSONL cross-link.
        B-04: All tool executions go through pre and post hooks.
        """
        from app.core.hooks_integration import HooksIntegratedToolNode

        # Create hooks-integrated tool node
        # M-28: tool failures become error ToolMessages; the handler must reach
        # the ToolNode that actually executes the calls (earlier it was passed
        # to a discarded instance).
        hooks_tool_node = HooksIntegratedToolNode(
            tool_list, handle_tool_errors=tool_error_text
        )

        tool_calls = _pending_tool_calls(state)
        started = time.time()
        result = await hooks_tool_node.ainvoke(state, config)
        # A-17: pass incident attributes from scope to span emission
        from app.core.observability.spans import _incident_bag

        incidents = _incident_bag.get()
        span_ids = _emit_tool_call_spans(tool_calls, result, started, extra=incidents)
        stamped = _stamp_tool_messages(result, span_ids=span_ids)
        # The locked langgraph rejects bare-list node returns
        # ("Expected dict, got [...]"): the node must return a partial-state
        # update. Tool results arrive as list[ToolMessage] from the hooks
        # wrapper (or as a dict-shaped ToolNode result) — normalize both.
        update: dict[str, Any] = (
            dict(stamped) if isinstance(stamped, dict) else {"messages": stamped}
        )
        # P-34: checkpoint the DFC todo plan on todo tool calls so it is
        # serialized in the session and survives compaction / restarts.
        effective_session_id = session_id or session_id_from_config(config)
        if effective_session_id and any(
            str(call.get("name")) in {"todo_write", "todo_read"} for call in tool_calls
        ):
            from app.core.dfc import active_dfc, ensure_dfc

            dfc = active_dfc() or ensure_dfc()
            update["todo"] = dfc.get_todos(effective_session_id)
        return update

    def _human_text(message: Any) -> str:
        """Flatten a HumanMessage payload into plain text (P-21)."""
        content = getattr(message, "content", "")
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(str(block.get("text", "")))
                else:
                    parts.append(str(getattr(block, "text", "")))
            return " ".join(part for part in parts if part)
        return str(content)

    async def symbolic_node(state: RecoveryState) -> dict[str, Any]:
        """Execute a deterministic LSP intent before the executor LLM (P-21)."""
        from app.core.workflow import symbolic_metrics
        from app.core.workflow.symbolic_classifier import try_symbolic_shortcut

        reset = {
            "symbolic_used": False,
            "symbolic_confirm": False,
            "stop_reason": "",
        }
        if not get_settings().symbolic_shortcut_enabled:
            return reset
        messages = list(state.get("messages") or [])
        if not messages or not isinstance(messages[-1], HumanMessage):
            return reset
        symbolic_metrics.count_turn()
        result = await try_symbolic_shortcut(
            _human_text(messages[-1]),
            tools=tool_list,
            policy=policy,
            classifier=symbolic_classifier,
            session_id=session_id,
        )
        if result is None:
            return reset
        call = {
            "name": result.tool.replace(".", "_"),
            "args": result.args,
            "id": f"symbolic-{uuid.uuid4().hex[:8]}",
        }
        if result.needs_confirm:
            if policy is None:
                return reset
            return {
                **reset,
                "messages": [AIMessage(content="", tool_calls=[call])],
                "symbolic_confirm": True,
            }
        return {
            **reset,
            "messages": [
                AIMessage(content="", tool_calls=[call]),
                ToolMessage(content=result.output or "ok", tool_call_id=call["id"]),
                AIMessage(content=f"Applied {result.tool} via symbolic shortcut."),
            ],
            "symbolic_used": True,
        }

    def route_after_symbolic(state: RecoveryState) -> str:
        """A bypassed turn ends; otherwise the regular agent path runs."""
        if state.get("symbolic_used"):
            return END
        if state.get("symbolic_confirm") and policy is not None:
            return "human"
        return "agent"

    bound_model = _bind_tools(model, tool_list)
    final_model: Any | None = None
    first_hop_model = (
        _bind_tools(model, tool_list, tool_choice=tool_choice)
        if tool_choice
        else bound_model
    )
    first_hop_pending = bool(tool_choice)

    async def call_model(
        state: RecoveryState,
        *,
        extra: Sequence[BaseMessage] = (),
        model_instance: Any | None = None,
    ) -> dict[str, Any]:
        """Invoke the model for ``state`` (shared by ``agent`` and ``recover``).

        Trim (M-06) → system prompt (M-05) → invoke-local ``extra`` messages
        → the provider call itself, which retries transient failures
        (M-28 ``_ainvoke_with_retry``). The ``extra`` messages (the recovery
        nudge) ride along only for this call and are never stored, so the
        conversation history stays clean.
        """
        # P-34: when resuming a checkpointed session with a plan but a cold
        # DFC, hydrate the session's DFC view before building the prompt.
        if session_id and state.get("todo"):
            from app.core.dfc import ensure_dfc

            dfc = ensure_dfc()
            if not dfc.get_todos(session_id):
                dfc.set_todos(session_id, list(state["todo"]))
        messages: list[BaseMessage] = list(state.get("messages") or [])
        if trim_fn is not None:
            messages = list(trim_fn(messages))
        if system_prompt_fn is not None:
            prompt = system_prompt_fn(state, tools)
            if isinstance(prompt, str):
                messages = [SystemMessage(content=prompt), *messages]
            elif isinstance(prompt, BaseMessage):
                messages = [prompt, *messages]
            elif prompt:
                messages = [*prompt, *messages]
        if extra:
            messages = [*messages, *extra]
        settings = get_settings()
        response = await _ainvoke_with_retry(
            model_instance or bound_model,
            messages,
            attempts=settings.llm_retry_attempts,
            base_delay=settings.llm_retry_backoff_seconds,
        )
        return {"messages": [response]}

    async def force_final(state: RecoveryState, reason: str) -> dict[str, Any]:
        """Produce a text-only final answer for a stop condition (BETA-LIMITS).

        Pending tool calls are answered with refusal ``ToolMessage``s so the
        provider history stays valid, then the model is invoked through the
        same seams with ``tool_choice="none"`` and an invoke-local directive
        from :mod:`app.prompts.max_steps`.         Provider failures degrade to the
        deterministic ``STEP_LIMIT_FALLBACK`` text — the UI never sees an
        exception for a limit.
        """
        nonlocal final_model
        if final_model is None:
            final_model = _bind_tools(model, tool_list, tool_choice="none")
        messages = list(state.get("messages") or [])
        pending = _unanswered_tool_calls(messages)
        refusals = _refusal_messages(
            [
                (call, "Tools are disabled: a stop condition was reached.")
                for call in pending
            ]
        )
        base: Any = {**state, "messages": [*messages, *refusals]} if refusals else state
        prompt = AIMessage(content=_finalize_prompt(reason))
        try:
            result = await call_model(base, extra=[prompt], model_instance=final_model)
            produced = list(result.get("messages") or [])
            response = produced[-1] if produced else None
            calls = getattr(response, "tool_calls", None) or []
            if calls:
                produced.extend(
                    _refusal_messages(
                        [
                            (dict(call), "Tools are disabled for this turn.")
                            for call in calls
                        ]
                    )
                )
            result["messages"] = [*refusals, *produced]
        except Exception as exc:
            logger.warning(
                "Soft finalize model call failed (%s); using fallback text",
                exc,
                exc_info=True,
            )
            result = {
                "messages": [
                    *refusals,
                    AIMessage(content=STEP_LIMIT_FALLBACK),
                ]
            }
        result["stop_reason"] = reason
        return result

    async def agent_node(state: RecoveryState) -> dict[str, Any]:
        """Call the model with the current conversation."""
        nonlocal first_hop_pending
        messages = state.get("messages") or []
        reset: dict[str, Any] = {}
        if messages and isinstance(messages[-1], HumanMessage):
            rounds = int(state.get("recovery_rounds") or 0)
            if rounds:
                logger.debug("New user turn: resetting recovery budget %d -> 0", rounds)
                reset["recovery_rounds"] = 0
            reset["stop_reason"] = ""
        settings = get_settings()
        if settings.agent_soft_stop_enabled and _remaining_low(
            state, settings, extra=1
        ):
            first_hop_pending = False
            logger.info("Recursion limit close: forcing a text-only finalize")
            update = dict(reset)
            update.update(await force_final(state, "recursion_guard"))
            return update
        restricted = first_hop_model if first_hop_pending else None
        first_hop_pending = False
        update = dict(reset)
        update.update(await call_model(state, model_instance=restricted))
        return update

    async def finalize_node(state: RecoveryState) -> dict[str, Any]:
        """End the turn with a text-only answer on a stop condition."""
        reason = _stop_reason(state, until)
        logger.info("Agent loop finalizing: reason=%s", reason)
        return await force_final(state, reason)

    async def recover_node(state: RecoveryState) -> dict[str, Any]:
        """Ask the model for alternative actions after a failed batch (M-28).

        One round = one nudge listing up to ``settings.recovery_variants``
        alternative approaches and demanding exactly one tool call, so side
        effects (write/edit/bash) are attempted sequentially — never in
        parallel — and the model picks a different variant each round. The
        answer flows through the very same routing as an ``agent`` answer:
        ``human`` (permission gate, M-13) → ``tools`` → ``assess``.

        A text-only answer here must not silently end the turn: it is
        stamped with :data:`RECOVER_MESSAGE_MARKER` (so the final-answer
        fallback skips it) and ``stop_reason="recovery_stalled"`` is set so
        the route sends it through the text-only ``finalize`` node instead.
        """
        settings = get_settings()
        nudge = recovery_nudge(
            state.get("messages") or [], variants=settings.recovery_variants
        )
        logger.info(
            "Recovery round %d/%d: asking the model for alternatives",
            int(state.get("recovery_rounds") or 0),
            settings.recovery_max_rounds,
        )
        result = await call_model(state, extra=[nudge])
        produced: list[Any] = []
        for message in result.get("messages") or []:
            if isinstance(message, AIMessage):
                kwargs = dict(message.additional_kwargs or {})
                kwargs[RECOVER_MESSAGE_MARKER] = True
                message = message.model_copy(update={"additional_kwargs": kwargs})
            produced.append(message)
        if produced:
            result["messages"] = produced
        last = produced[-1] if produced else None
        if last is not None and not getattr(last, "tool_calls", None):
            result["stop_reason"] = "recovery_stalled"
        return result

    async def assess_node(state: RecoveryState) -> Command:
        """Triage the tool batch just executed (M-28); routes itself.

        * clean batch → ``agent`` and the recovery budget resets;
        * errors with budget left → ``recover`` (``recovery_rounds + 1``);
        * errors with an exhausted budget → ``agent`` without a reset, so
          further failures keep going down the plain path instead of
          looping recovery forever.
        """
        failed = _failed_tool_messages(state.get("messages") or [])
        rounds = int(state.get("recovery_rounds") or 0)
        max_rounds = get_settings().recovery_max_rounds
        if not failed:
            if rounds:
                logger.debug(
                    "Action succeeded: resetting recovery budget %d -> 0", rounds
                )
                return Command(goto="agent", update={"recovery_rounds": 0})
            return Command(goto="agent")
        if rounds >= max_rounds:
            logger.warning(
                "Recovery budget exhausted after %d round(s); %d error(s) left "
                "to the plain agent loop",
                rounds,
                len(failed),
            )
            return Command(goto="agent")
        logger.info(
            "Failed action (%d error(s)): recovery round %d/%d",
            len(failed),
            rounds + 1,
            max_rounds,
        )
        return Command(goto=RECOVER_NODE_NAME, update={"recovery_rounds": rounds + 1})

    loop_settings = get_settings()
    human_node = build_human_node(
        policy,
        can_interrupt=checkpointer is not None,
        doom_loop_threshold=loop_settings.doom_loop_threshold,
        doom_loop_action=loop_settings.doom_loop_action,
    )

    graph.add_node("symbolic", symbolic_node)
    graph.add_node("agent", agent_node)
    graph.add_node("tools", tools_node)
    graph.add_node("human", human_node)
    graph.add_node("assess", assess_node)
    graph.add_node(RECOVER_NODE_NAME, recover_node)
    graph.add_node(FINALIZE_NODE_NAME, finalize_node)

    graph.add_edge(START, "symbolic")
    graph.add_conditional_edges("symbolic", route_after_symbolic)
    graph.add_edge(FINALIZE_NODE_NAME, END)
    graph.add_conditional_edges(
        "agent",
        lambda state: route_after_agent(state, policy, until=until),
    )
    graph.add_edge("tools", "assess")

    def route_after_recover(state: RecoveryState) -> str:
        """Route recover: tool calls still gate through ``human``.

        Unlike the regular agent path, a text-only answer from ``recover``
        does not end the turn silently: ``recover_node`` already set
        ``stop_reason="recovery_stalled"`` and the turn is finalized with an
        explicit answer + completion report instead.
        """
        messages = state.get("messages") or []
        last = messages[-1] if messages else None
        if last is not None and not getattr(last, "tool_calls", None):
            return FINALIZE_NODE_NAME
        return route_after_agent(state, policy, until=until)

    # ``recover`` tool calls go through the same permission gate (M-13 —
    # retries are never exempt); a text-only answer routes to ``finalize``
    # so the user always gets an explicit (and reported) stop instead of a
    # silently truncated run.
    graph.add_conditional_edges("recover", route_after_recover)
    # The ``human`` and ``assess`` nodes route themselves with
    # Command(goto=...): ``human`` to ``tools``/``agent``/``finalize``,
    # ``assess`` to ``recover``/``agent``.

    compiled = graph.compile(checkpointer=checkpointer)
    logger.debug(
        "Agent graph built: nodes=agent,tools,human,assess,recover,finalize "
        "policy=%s checkpointer=%s tools_bound=%s",
        type(policy).__name__ if policy is not None else "none",
        type(checkpointer).__name__ if checkpointer is not None else "none",
        bound_model is not model,
    )
    return compiled


def default_run_config(
    thread_id: str,
    *,
    recursion_limit: int | None = None,
    **extra: Any,
) -> dict[str, Any]:
    """Build the LangGraph run config for a session/thread.

    The ``thread_id`` ties the run to the checkpoint history (LangGraph
    resumes the same thread). ``recursion_limit`` caps the agent-loop
    iterations and is never hardcoded — it comes from the settings.
    """
    limit = (
        recursion_limit
        if recursion_limit is not None
        else get_settings().recursion_limit
    )
    config: dict[str, Any] = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": limit,
    }
    config.update(extra)
    return config


def resume_command(value: Any = "") -> Command:
    """Build the ``Command`` that resumes an interrupted run (M-13/M-16).

    The human node (M-13) pauses on ``ask`` via ``interrupt()``; the UI
    answers with this command. Recognized answers: ``"approve"`` (or the
    legacy empty string) to run the call, ``"deny"`` to refuse it, and
    ``"always"`` to approve and stop asking about this tool for the rest
    of the session. Unknown values are treated as a denial (fail-closed).

    The resume value must not be ``None``: langgraph 1.2.x fails with an
    ``UnboundLocalError`` when a ``Command`` carries ``resume=None``, so the
    empty string is used as the "approved, no extra data" marker.
    """
    return Command(resume="" if value is None else value)
