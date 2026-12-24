"""Agent modes (P-39) — mode enum, read-only tool allowlist and prompt blocks.

Three modes share one cacheable prompt prefix and differ only in the dynamic
tail and the tools exposed to the model:

* ``build`` — full tool registry, no extra system-prompt instructions
  (byte-for-byte the pre-P-39 prompt);
* ``plan`` — read-only research + session-local ``todo_write``, returns a
  step-by-step implementation plan;
* ``architect`` — read-only research, returns a design with trade-offs.

Tool restrictions are an explicit **allowlist**, never a denylist: a tool added
to ``get_tools()`` later is unavailable in plan/architect until it is reviewed
and added to :data:`READ_ONLY_TOOLS`. Runtime enforcement (tool filtering /
permission policy) is wired separately; this module owns the definitions and
the per-context mode state.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar, Token
from typing import Any, Literal

from langchain_core.tools import BaseTool

AgentMode = Literal["build", "plan", "architect"]
AGENT_MODES: tuple[AgentMode, ...] = ("build", "plan", "architect")
DEFAULT_AGENT_MODE: AgentMode = "build"

_MODE_INFO: tuple[dict[str, Any], ...] = (
    {
        "id": "build",
        "label": "Build",
        "description": "Full access: investigate, edit files and run commands.",
        "read_only": False,
    },
    {
        "id": "plan",
        "label": "Plan",
        "description": "Read-only research and a step-by-step implementation plan.",
        "read_only": True,
    },
    {
        "id": "architect",
        "label": "Architect",
        "description": "Read-only exploration and high-level design with trade-offs.",
        "read_only": True,
    },
)

#: Explicit allowlist for plan and architect (P-39). Include only tools that
#: never mutate project files or run arbitrary commands; ``todo_write`` is
#: session-local planning state and is required by plan mode.
READ_ONLY_TOOLS: frozenset[str] = frozenset(
    {
        "read",
        "grep",
        "glob",
        "list",
        "find",
        "oriahs_health",
        "oriahs_search",
        "code_chunker",
        "oriahs_wait_index",
        "memory_search",
        "lsp_hover",
        "lsp_definition",
        "lsp_references",
        "lsp_symbol_search",
        "lsp_diagnostics",
        "lsp_code_action",
        "lsp_call_hierarchy",
        "web_search",
        "web_fetch",
        "todo_write",
        "todo_read",
        "task",
    }
)

_MODE_ALLOWLISTS: dict[AgentMode, frozenset[str]] = {
    "build": frozenset(),  # unused: build imposes no tool restrictions
    "plan": READ_ONLY_TOOLS,
    "architect": READ_ONLY_TOOLS,
}

_PLAN_BLOCK = """\
# Agent Mode: Plan
You are in planning mode (read-only). Explore the repository using read-only
tools only; do not modify files and do not run mutating commands. For
multi-step tasks, call `todo_write` first with the ordered plan and keep item
statuses current as you progress. Produce a step-by-step implementation plan
covering files to touch, seams to reuse, tests, verification steps and risks.
Do not implement the plan. When finished, ask the user to switch to build mode."""

_ARCHITECT_BLOCK = """\
# Agent Mode: Architect
You are in architecture mode (read-only). Explore the repository using
read-only tools only; do not write code, modify files, or run mutating
commands, and do not produce a step-by-step implementation plan. Present the
context and constraints, options with trade-offs, a recommended design,
component boundaries, interfaces and data flows, risks, migration/rollout and
a test strategy. When the design is settled, suggest switching to plan or build."""

_MODE_BLOCKS: dict[AgentMode, str] = {
    "build": "",
    "plan": _PLAN_BLOCK,
    "architect": _ARCHITECT_BLOCK,
}


def normalize_agent_mode(value: str | AgentMode | None) -> AgentMode:
    """Case-insensitive mode normalization; blank/None → ``"build"``.

    Raises ``ValueError`` for unknown values (fail closed instead of silently
    falling back to the permissive build mode).
    """
    if value is None:
        return DEFAULT_AGENT_MODE
    normalized = str(value).strip().lower()
    if not normalized:
        return DEFAULT_AGENT_MODE
    if normalized not in AGENT_MODES:
        raise ValueError(f"Unknown agent mode {value!r}; expected one of {AGENT_MODES}")
    return normalized  # type: ignore[return-value]


def modes_info() -> list[dict[str, Any]]:
    """Metadata for API/UI in canonical mode order (fresh dicts each call)."""
    return [dict(item) for item in _MODE_INFO]


def mode_allows_tool(mode: AgentMode | str | None, tool_name: str) -> bool:
    """Whether ``tool_name`` may be used in ``mode``.

    ``build`` has no restrictions; plan/architect consult the explicit
    :data:`READ_ONLY_TOOLS` allowlist, so unknown tool names are denied.
    """
    resolved = normalize_agent_mode(mode)
    if resolved == DEFAULT_AGENT_MODE:
        return True
    return tool_name in _MODE_ALLOWLISTS[resolved]


def filter_tools_for_mode(
    tools: Sequence[BaseTool], mode: AgentMode | str | None
) -> list[BaseTool]:
    """Filter ``tools`` for ``mode``, preserving the input order.

    ``build`` returns a copy of the entire registry; plan/architect keep only
    the allowlisted tools.
    """
    resolved = normalize_agent_mode(mode)
    if resolved == DEFAULT_AGENT_MODE:
        return list(tools)
    allowed = _MODE_ALLOWLISTS[resolved]
    return [tool for tool in tools if getattr(tool, "name", "") in allowed]


_agent_mode: ContextVar[AgentMode] = ContextVar(
    "orya_agent_mode", default=DEFAULT_AGENT_MODE
)


def current_agent_mode() -> AgentMode:
    """The active mode in this context (default ``"build"``)."""
    return _agent_mode.get()


def set_agent_mode(mode: AgentMode | str | None) -> Token[AgentMode]:
    """Bind ``mode`` for this context and return a token for manual reset."""
    return _agent_mode.set(normalize_agent_mode(mode))


def reset_agent_mode(token: Token[AgentMode]) -> None:
    """Restore the mode captured by :func:`set_agent_mode`."""
    _agent_mode.reset(token)


@contextmanager
def agent_mode_scope(mode: AgentMode | str | None) -> Iterator[None]:
    """Temporarily bind ``mode``, restoring the previous value on exit."""
    token = set_agent_mode(mode)
    try:
        yield
    finally:
        _agent_mode.reset(token)


def mode_block(mode: AgentMode | str | None = None) -> str:
    """Dynamic system-prompt block for the active (or given) mode.

    Returns ``""`` for build so its system prompt stays unchanged; the
    plan/architect blocks are appended after the cacheable prefix.
    """
    resolved = normalize_agent_mode(current_agent_mode() if mode is None else mode)
    return _MODE_BLOCKS[resolved]
