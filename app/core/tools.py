"""Tool-registry mirror (M-12, P-35/P-36/P-37).

``get_tools(session_id)`` mirrors the live package registry in
``app/core/tools/__init__.py`` — Python resolves ``from app.core.tools import
get_tools`` to the package (a package takes precedence over a same-named
module next to it), so this module is the legacy twin of the single registry
seam. Both lists are kept byte-for-byte compatible and pinned by a sync test
in ``tests/unit/test_tools_file_ops.py``; never edit one without the other.

Order (P-35 inserts the seven file-operation tools right after ``glob``;
P-36/P-37 append ``git``/``pkg`` right after them)::

    [read, write, edit, bash, grep, glob, list, find, delete, mkdir, move,
     copy, chmod, git, pkg, ...]

Usage::

    from app.core.tools import get_tools

    tools = get_tools(session_id)   # list[BaseTool]
"""

from __future__ import annotations

from langchain_core.tools import BaseTool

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


def get_tools(session_id: str | None = None) -> list[BaseTool]:
    """Return the tools available to the agent, mirroring ``app.core.tools``.

    The canonical six-tool MVP prefix stays at the head of the registry;
    P-35 inserts ``list, find, delete, mkdir, move, copy, chmod`` after
    ``glob`` and P-36/P-37 add ``git``/``pkg`` right after ``chmod``.
    ``session_id`` enables per-session ``CapabilityRegistry`` filtering while
    leaving the package registry's global list untouched.
    """
    from app.mcp.bridge import get_mcp_tools

    all_tools: list[BaseTool] = [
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

    if session_id:
        from app.core.tools.capability_registry import get_capability_registry
        from app.core.tools.context import TurnContext

        registry = get_capability_registry()
        context = TurnContext()
        return registry.filter_tools(all_tools, context)

    return all_tools
