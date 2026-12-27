"""Permission ask-prompt (M-16): Chainlit buttons for the M-13 gate.

The graph's ``human`` node (M-13) pauses an ``ask`` decision with
LangGraph's dynamic ``interrupt()`` and waits for the UI to resume the
run with ``resume_command("approve" | "deny" | "always")``. This module
owns the Chainlit half of that contract:

* :func:`get_pending_interrupt` / :class:`PendingInterrupt` - the
  payload extraction lives in :mod:`app.core.agent` (shared with the
  FastAPI layer, M-20) and is re-exported here for UI callers;
* :func:`format_prompt` - the ask text (PROMPT_MVP M-16 wording);
* :func:`ask_permission` - show ``cl.AskActionMessage`` with three
  buttons (Approve / Deny / Approve & don't ask again) and map the
  answer to the resume value.

Timeout contract: a prompt timeout is **not** an implicit deny. An
explicit click on Deny still maps to ``"deny"`` (and unknown values stay
fail-closed); when nobody answers in time the function returns
:data:`TIMEOUT` so the caller can leave the run paused on the server
until the user actually decides. The prompt timeout is configurable
through ``ORYA_PERMISSION_PROMPT_TIMEOUT_S`` (default one hour).

The Chainlit round-trip is injectable (``ask=``) so the mapping is unit
testable without a Chainlit websocket context.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

import chainlit as cl

from app.core.agent import PendingInterrupt, get_pending_interrupt
from app.core.config import get_settings

__all__ = [
    "ALWAYS",
    "ANSWERS",
    "APPROVE",
    "DENY",
    "TIMEOUT",
    "PendingInterrupt",
    "ask_permission",
    "default_timeout_s",
    "format_prompt",
    "get_pending_interrupt",
    "normalize_answer",
    "permission_actions",
]

#: Resume answers understood by ``resume_command`` (M-13 ``app.core.graph``).
APPROVE = "approve"
DENY = "deny"
ALWAYS = "always"

#: Sentinel returned when the user did not answer before the prompt timeout.
TIMEOUT = "timeout"

#: The three button values of the ask-prompt, in render order.
ANSWERS = (APPROVE, DENY, ALWAYS)

#: Cap for the args preview inside the prompt text.
_ARGS_PREVIEW_CHARS = 500

#: Fallback when settings cannot be read (tests / partial configuration).
_DEFAULT_TIMEOUT_S = 3600


def _args_text(args: dict[str, Any]) -> str:
    """Render tool args as bounded single-line JSON."""
    try:
        text = json.dumps(args, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        text = str(args)
    if len(text) > _ARGS_PREVIEW_CHARS:
        return f"{text[:_ARGS_PREVIEW_CHARS]}... (+{len(text) - _ARGS_PREVIEW_CHARS} chars)"
    return text


def format_prompt(pending: PendingInterrupt) -> str:
    """Render the ask-prompt text (PROMPT_MVP M-16 wording)."""
    text = (
        f"Tool `{pending.tool}` wants to run with args: "
        f"`{_args_text(pending.args)}`. Approve?"
    )
    if pending.reason:
        text += f"\n\nReason: {pending.reason}"
    return text


def permission_actions() -> list[cl.Action]:
    """Build the three Approve / Deny / don't-ask-again buttons."""
    return [
        cl.Action(name=APPROVE, payload={"value": APPROVE}, label="Approve"),
        cl.Action(name=DENY, payload={"value": DENY}, label="Deny"),
        cl.Action(
            name=ALWAYS,
            payload={"value": ALWAYS},
            label="Approve & don't ask again",
            tooltip="Allow this tool for the rest of the session",
        ),
    ]


def default_timeout_s() -> int:
    """Prompt timeout from settings (``ORYA_PERMISSION_PROMPT_TIMEOUT_S``)."""
    try:
        return max(1, int(get_settings().permission_prompt_timeout_s))
    except Exception:  # pragma: no cover - settings fault -> safe fallback
        return _DEFAULT_TIMEOUT_S


def normalize_answer(answer: Any) -> str:
    """Map an ask response to a resume value.

    Explicit unknown answers fail closed to ``deny``; ``None`` is Chainlit's
    timeout/empty result and maps to :data:`TIMEOUT` (not ``deny``) so the
    caller can keep the run paused instead of silently refusing the tool.
    """
    if answer is None:
        return TIMEOUT
    if not isinstance(answer, str):
        return DENY
    value = answer.strip().lower()
    return value if value in ANSWERS else DENY


async def ask_permission(
    pending: PendingInterrupt,
    *,
    ask: Callable[[str, list[cl.Action]], Awaitable[Any]] | None = None,
    timeout: int | None = None,
) -> str:
    """Ask the user; return the ``resume_command`` answer for the run.

    Buttons: ``Approve`` (run the call), ``Deny`` (refuse - the agent
    continues with a "Denied by user" tool result), ``Approve & don't
    ask again`` (approve and record the tool in the policy's session
    allowlist via the ``always`` resume value, M-13).

    Returns ``TIMEOUT`` when the prompt expired without an explicit click
    (Chainlit returns ``None`` or raises ``TimeoutError`` in that case).
    The caller must not resume the run with ``deny`` on a timeout.

    The Chainlit round-trip is injectable (``ask=``) so the mapping is
    unit-testable without a Chainlit websocket context; the injected
    callable receives and returns the same shapes as
    ``cl.AskActionMessage`` (``content``, ``actions`` -> response dict
    or ``None``).
    """
    content = format_prompt(pending)
    actions = permission_actions()
    timeout_s = default_timeout_s() if timeout is None else max(1, int(timeout))
    try:
        if ask is not None:
            response = await ask(content, actions)
        else:
            response = await cl.AskActionMessage(
                content=content, actions=actions, timeout=timeout_s
            ).send()
    except TimeoutError:
        return TIMEOUT
    if isinstance(response, dict):
        response = response.get("name")
    return normalize_answer(response)
