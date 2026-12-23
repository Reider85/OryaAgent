"""Tool-registry exports (B-29)."""

from __future__ import annotations

from app.core.tools.capability_registry import (
    CapabilityRegistry,
    get_capability_registry,
    reset_capability_registry,
)
from app.core.tools.context import TurnContext
from app.core.tools.triggers import (
    LSP_LANGUAGES,
    create_triggers,
    get_tool_capabilities,
    get_trigger_for_tool,
    group_tools_by_capability,
)
from app.tools import (
    bash,
    chmod,
    code_chunker,
    copy,
    delete,
    edit,
    find,
    git,
    glob,
    grep,
    list,
    memory_search,
    mkdir,
    move,
    oriahs_delete,
    oriahs_health,
    oriahs_index,
    oriahs_search,
    oriahs_wait_index,
    pkg,
    read,
    reindex_codebase,
    task,
    todo_read,
    todo_write,
    web_fetch,
    web_search,
    write,
)
from app.tools.lsp import (
    lsp_call_hierarchy,
    lsp_code_action,
    lsp_definition,
    lsp_diagnostics,
    lsp_format,
    lsp_hover,
    lsp_organize_imports,
    lsp_references,
    lsp_rename,
    lsp_symbol_search,
)

__all__ = [
    "get_capability_registry",
    "reset_capability_registry",
    "CapabilityRegistry",
    "TurnContext",
    "create_triggers",
    "get_trigger_for_tool",
    "get_tool_capabilities",
    "group_tools_by_capability",
    "LSP_LANGUAGES",
    "get_tools",
]


def get_tools(session_id: str | None = None) -> list:
    """Get all available tools in the canonical M-12 order.

    Returns the registry in the architectural-invariant order
    ``[read, write, edit, bash, grep, glob, oriahs_health, oriahs_search,
    oriahs_index, code_chunker, oriahs_wait_index, oriahs_delete,
    reindex_codebase, memory_search]``
    (AGENTS.md #3 — the graph, the system-prompt builder and the UI all consume
    this list; P-00 appends the health probe, P-01 the semantic search tool,
    P-02 the incremental indexer, P-03 the AST-aware code chunker, P-04 the
    wait/delete pair, P-05 the git-aware reindexer and P-18 the memory search
    tool, without moving the canonical prefix).

    P-32 appends the ten LSP tools (7 baseline + format/organize-imports/
    call-hierarchy) after ``memory_search``; write tools stay permission-gated.

    ``session_id`` is reserved for per-session filtering (M-13+/BETA
    ``CapabilityRegistry``) and intentionally unused here: the agent loop
    calls ``get_tools(thread_id)`` (``app/core/agent.py``), so the parameter
    must exist even while the list stays global. Dynamic filtering is an
    explicit separate seam (``CapabilityRegistry.filter_tools`` /
    ``get_filtered_tools_for_session``), never an implicit side effect of
    ``get_tools``.

    P-28 appends the externally discovered ``mcp__<server>__<tool>`` tools
    at the END of the list; the canonical prefix never moves. The list is
    warmed once at startup by the lifespan and stays stable within a turn
    (the P-09 epoch fingerprint depends on it).

    P-35 inserts the seven file-operation tools directly after ``glob``:
    ``list, find, delete, mkdir, move, copy, chmod``. P-36 appends ``git``
    and P-37 ``pkg`` right after them (before the P-00+ tool block). The
    six MVP tools keep their relative order at the head of the registry.

    P-34 appends ``todo_write``, ``todo_read`` and ``task`` after the web
    tools (planning + generic subagent delegation).
    """
    from app.mcp.bridge import get_mcp_tools

    return [
        read,
        write,
        edit,
        bash,
        grep,
        glob,
        list,
        find,
        delete,
        mkdir,
        move,
        copy,
        chmod,
        git,
        pkg,
        oriahs_health,
        oriahs_search,
        oriahs_index,
        code_chunker,
        oriahs_wait_index,
        oriahs_delete,
        reindex_codebase,
        memory_search,
        lsp_hover,
        lsp_definition,
        lsp_references,
        lsp_symbol_search,
        lsp_rename,
        lsp_diagnostics,
        lsp_code_action,
        lsp_format,
        lsp_organize_imports,
        lsp_call_hierarchy,
        web_search,
        web_fetch,
        todo_write,
        todo_read,
        task,
        *get_mcp_tools(),
    ]
