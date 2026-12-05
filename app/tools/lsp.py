"""LSP tools for native code intelligence — 7 baseline + 3 from P-32."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Annotated, Any

from langchain_core.tools import tool

from app.core.lsp.bus import get_lsp_bus
from app.core.lsp.metrics import record_call
from app.core.lsp.protocol import path_to_uri
from app.core.lsp.refactor_recipes import get_refactor_recipes_for_language
from app.core.observability.spans import emit_span
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)


class LSPToolException(Exception):
    """Exception for LSP tool errors."""

    def __init__(self, message: str, degraded: bool = False):
        super().__init__(message)
        self.degraded = degraded


def _degraded_result(
    tool: str,
    language: str,
    reason: str,
    file_path: Path,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return a normal-looking result for a missing/unavailable LSP server."""
    record_call(tool, language or "unknown", "degraded")
    emit_span(
        span_type="lsp.call",
        name=f"lsp.call:{tool}",
        attributes={
            "lsp.language": language or "unknown",
            "lsp.method": tool,
            "lsp.degraded": True,
            "lsp.reason": reason,
            **(extra or {}),
        },
    )
    return {
        "success": True,
        "degraded": True,
        "reason": reason,
        "fallback": "read+grep",
        "language": language,
        "file_path": str(file_path),
        **(extra or {}),
    }


async def _lsp_target(
    *, file_path: str, workspace: str, tool: str
) -> tuple[Path, str, Any] | dict[str, Any]:
    """Validate, detect language and start the server, or degrade."""
    resolved = validate_path(file_path)
    workspace_path = validate_path(workspace)
    bus = get_lsp_bus()
    language = bus.detect_language(resolved)
    if not language:
        return _degraded_result(tool, "", "unsupported_file_type", resolved)
    if not bus.registry.is_enabled(language):
        return _degraded_result(tool, language, "language_disabled", resolved)
    try:
        server = await bus.ensure_server(language, workspace_path)
    except Exception as exc:  # noqa: BLE001 - degrade, never raise into the UI
        logger.warning("LSP server unavailable for %s: %s", language, exc)
        return _degraded_result(
            tool, language, f"server_unavailable:{type(exc).__name__}", resolved
        )
    return resolved, language, server


@tool
async def lsp_hover(
    file_path: str, line: int, column: int, workspace: str = "."
) -> dict[str, Any]:
    """Get hover information for a position in a file.

    Args:
        file_path: Path to the file
        line: Line number (0-based)
        column: Column number (0-based)
        workspace: Workspace directory

    Returns:
        Dictionary containing hover information with signature, type, and documentation
    """
    try:
        # Validate file path
        file_path = validate_path(file_path)
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Detect language
        language = lsp_bus.detect_language(file_path)
        if not language:
            raise LSPToolException(f"Unsupported file type: {file_path.suffix}")

        # Ensure server is running
        server = await lsp_bus.ensure_server(language, workspace_path)

        # Get hover information
        result = await server.hover(
            file_path=file_path, position={"line": line, "character": column}
        )

        return {
            "success": True,
            "language": language,
            "hover": result,
            "position": {"line": line, "column": column},
            "file_path": str(file_path),
        }

    except Exception as e:
        logger.error(f"Error in lsp_hover: {e}")
        raise LSPToolException(f"Hover failed: {str(e)}")


@tool
async def lsp_definition(
    file_path: str, line: int, column: int, workspace: str = "."
) -> dict[str, Any]:
    """Get definition location for a symbol at the given position.

    Args:
        file_path: Path to the file
        line: Line number (0-based)
        column: Column number (0-based)
        workspace: Workspace directory

    Returns:
        Dictionary containing definition location information
    """
    try:
        # Validate file path
        file_path = validate_path(file_path)
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Detect language
        language = lsp_bus.detect_language(file_path)
        if not language:
            raise LSPToolException(f"Unsupported file type: {file_path.suffix}")

        # Ensure server is running
        server = await lsp_bus.ensure_server(language, workspace_path)

        # Get definition
        result = await server.definition(
            file_path=file_path, position={"line": line, "column": column}
        )

        return {
            "success": True,
            "language": language,
            "definition": result,
            "position": {"line": line, "column": column},
            "file_path": str(file_path),
        }

    except Exception as e:
        logger.error(f"Error in lsp_definition: {e}")
        raise LSPToolException(f"Definition lookup failed: {str(e)}")


@tool
async def lsp_references(
    file_path: str,
    line: int,
    column: int,
    include_declaration: bool = True,
    workspace: str = ".",
) -> dict[str, Any]:
    """Get all references to a symbol at the given position.

    Args:
        file_path: Path to the file
        line: Line number (0-based)
        column: Column number (0-based)
        include_declaration: Whether to include the declaration itself
        workspace: Workspace directory

    Returns:
        Dictionary containing list of reference locations
    """
    try:
        # Validate file path
        file_path = validate_path(file_path)
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Detect language
        language = lsp_bus.detect_language(file_path)
        if not language:
            raise LSPToolException(f"Unsupported file type: {file_path.suffix}")

        # Ensure server is running
        server = await lsp_bus.ensure_server(language, workspace_path)

        # Get references
        result = await server.references(
            file_path=file_path,
            position={"line": line, "column": column},
            context={"includeDeclaration": include_declaration},
        )

        return {
            "success": True,
            "language": language,
            "references": result,
            "position": {"line": line, "column": column},
            "include_declaration": include_declaration,
            "file_path": str(file_path),
        }

    except Exception as e:
        logger.error(f"Error in lsp_references: {e}")
        raise LSPToolException(f"References lookup failed: {str(e)}")


@tool
async def lsp_symbol_search(
    query: str, workspace: str = ".", limit: int = 10
) -> dict[str, Any]:
    """Search for symbols in the workspace.

    Args:
        query: Search query
        workspace: Workspace directory
        limit: Maximum number of results

    Returns:
        Dictionary containing list of matching symbols
    """
    try:
        # Validate workspace path
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Try each supported language
        all_results = []

        for language in lsp_bus.get_supported_languages():
            try:
                server = await lsp_bus.ensure_server(language, workspace_path)

                # Search symbols
                results = await server.symbol_search(query, limit)

                # Add language information
                for result in results:
                    result["language"] = language

                all_results.extend(results)

            except Exception as e:
                logger.warning(f"Symbol search failed for {language}: {e}")
                continue

        return {
            "success": True,
            "query": query,
            "symbols": all_results[:limit],
            "total_found": len(all_results),
            "workspace": str(workspace_path),
        }

    except Exception as e:
        logger.error(f"Error in lsp_symbol_search: {e}")
        raise LSPToolException(f"Symbol search failed: {str(e)}")


@tool
async def lsp_rename(
    file_path: str, line: int, column: int, new_name: str, workspace: str = "."
) -> dict[str, Any]:
    """Rename a symbol at the given position.

    Args:
        file_path: Path to the file
        line: Line number (0-based)
        column: Column number (0-based)
        new_name: New name for the symbol
        workspace: Workspace directory

    Returns:
        Dictionary containing rename result with changes
    """
    try:
        # Validate file path
        file_path = validate_path(file_path)
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Detect language
        language = lsp_bus.detect_language(file_path)
        if not language:
            raise LSPToolException(f"Unsupported file type: {file_path.suffix}")

        # Ensure server is running
        server = await lsp_bus.ensure_server(language, workspace_path)

        # Perform rename
        result = await server.rename(
            file_path=file_path,
            position={"line": line, "column": column},
            new_name=new_name,
        )

        return {
            "success": True,
            "language": language,
            "rename_result": result,
            "old_name": result.get("originalName", "unknown"),
            "new_name": new_name,
            "position": {"line": line, "column": column},
            "file_path": str(file_path),
        }

    except Exception as e:
        logger.error(f"Error in lsp_rename: {e}")
        raise LSPToolException(f"Rename failed: {str(e)}")


@tool
async def lsp_diagnostics(file_path: str, workspace: str = ".") -> dict[str, Any]:
    """Get diagnostics for a file.

    Args:
        file_path: Path to the file
        workspace: Workspace directory

    Returns:
        Dictionary containing list of diagnostics (errors, warnings, etc.)
    """
    try:
        # Validate file path
        file_path = validate_path(file_path)
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Detect language
        language = lsp_bus.detect_language(file_path)
        if not language:
            raise LSPToolException(f"Unsupported file type: {file_path.suffix}")

        # Ensure server is running
        server = await lsp_bus.ensure_server(language, workspace_path)

        # Get diagnostics
        result = await server.diagnostics(file_path=file_path)

        return {
            "success": True,
            "language": language,
            "diagnostics": result,
            "file_path": str(file_path),
            "error_count": len([d for d in result if d.get("severity") == 1]),
            "warning_count": len([d for d in result if d.get("severity") == 2]),
            "info_count": len([d for d in result if d.get("severity") == 3]),
        }

    except Exception as e:
        logger.error(f"Error in lsp_diagnostics: {e}")
        raise LSPToolException(f"Diagnostics failed: {str(e)}")


@tool
async def lsp_code_action(
    file_path: str, line: int, column: int, workspace: str = "."
) -> dict[str, Any]:
    """Get available code actions at the given position.

    Args:
        file_path: Path to the file
        line: Line number (0-based)
        column: Column number (0-based)
        workspace: Workspace directory

    Returns:
        Dictionary containing list of available code actions and mapped refactor actions
    """
    try:
        # Validate file path
        file_path = validate_path(file_path)
        workspace_path = validate_path(workspace)

        # Get LSP bus
        lsp_bus = get_lsp_bus()

        # Detect language
        language = lsp_bus.detect_language(file_path)
        if not language:
            raise LSPToolException(f"Unsupported file type: {file_path.suffix}")

        # Ensure server is running
        server = await lsp_bus.ensure_server(language, workspace_path)

        # Get code actions
        result = await server.code_action(
            file_path=file_path,
            range={
                "start": {"line": line, "character": column},
                "end": {"line": line, "character": column},
            },
        )

        # Get refactor recipes for this language
        refactor_recipes = get_refactor_recipes_for_language(language)

        # Map LSP code actions to refactor actions
        mapped_actions = refactor_recipes.map_lsp_actions(result)

        return {
            "success": True,
            "language": language,
            "code_actions": result,
            "refactor_actions": mapped_actions,
            "position": {"line": line, "column": column},
            "file_path": str(file_path),
            "action_count": len(result),
            "refactor_action_count": len(mapped_actions),
        }

    except Exception as e:
        logger.error(f"Error in lsp_code_action: {e}")
        raise LSPToolException(f"Code action lookup failed: {str(e)}")


@tool
async def lsp_format(
    file_path: Annotated[str, "Path to the file to format"],
    workspace: Annotated[str, "Workspace directory"] = ".",
) -> dict[str, Any]:
    """Format a file via ``textDocument/formatting`` (P-32, write operation)."""
    target = await _lsp_target(
        file_path=file_path, workspace=workspace, tool="lsp_format"
    )
    if isinstance(target, dict):
        return target
    path, language, server = target
    try:
        if not server.supports("textDocument/formatting"):
            return _degraded_result(
                "lsp_format",
                language,
                "formatting_unsupported",
                path,
                {"lsp.format.fallback": True},
            )
        edits = await server.formatting(path)
        applied = await server.apply_workspace_edit(
            {"changes": {path_to_uri(path): edits or []}}
        )
        status = "ok" if applied.get("applied") else "error"
        record_call("lsp_format", language, status)
        return {
            "success": status == "ok",
            "language": language,
            "applied": applied.get("applied", False),
            "edit_count": len(edits or []),
            "file_path": str(path),
        }
    except Exception as exc:
        record_call("lsp_format", language, "error")
        raise LSPToolException(f"Format failed: {exc}") from exc


@tool
async def lsp_organize_imports(
    file_path: Annotated[str, "Path to the file whose imports should be organized"],
    workspace: Annotated[str, "Workspace directory"] = ".",
) -> dict[str, Any]:
    """Apply ``source.organizeImports`` as a WorkspaceEdit (P-32, write)."""
    target = await _lsp_target(
        file_path=file_path, workspace=workspace, tool="lsp_organize_imports"
    )
    if isinstance(target, dict):
        return target
    path, language, server = target
    try:
        result = await server.organize_imports(path)
        status = "ok" if result.get("applied") else "degraded"
        record_call("lsp_organize_imports", language, status)
        return {
            "success": result.get("applied", False),
            "language": language,
            "applied": result.get("applied", False),
            "reason": result.get("reason"),
            "file_path": str(path),
        }
    except Exception as exc:
        record_call("lsp_organize_imports", language, "error")
        raise LSPToolException(f"Organize imports failed: {exc}") from exc


@tool
async def lsp_call_hierarchy(
    file_path: Annotated[str, "Path to the file with the symbol"],
    line: Annotated[int, "Line number (0-based)"],
    column: Annotated[int, "Column number (0-based)"],
    direction: Annotated[str, "prepare, incoming, outgoing or both"] = "both",
    workspace: Annotated[str, "Workspace directory"] = ".",
) -> dict[str, Any]:
    """Get incoming/outgoing call hierarchy for a symbol (P-32, read-only)."""
    target = await _lsp_target(
        file_path=file_path, workspace=workspace, tool="lsp_call_hierarchy"
    )
    if isinstance(target, dict):
        return target
    path, language, server = target
    try:
        if not server.supports("textDocument/prepareCallHierarchy"):
            return _degraded_result(
                "lsp_call_hierarchy", language, "call_hierarchy_unsupported", path
            )
        await server.ensure_open(path)
        items = await server.prepare_call_hierarchy(
            path, {"line": line, "character": column}
        )
        prepared = items[0] if isinstance(items, list) and items else {}
        incoming = (
            await server.incoming_calls(prepared)
            if direction in {"incoming", "both"}
            else []
        )
        outgoing = (
            await server.outgoing_calls(prepared)
            if direction in {"outgoing", "both"}
            else []
        )
        record_call("lsp_call_hierarchy", language, "ok")
        return {
            "success": True,
            "language": language,
            "items": items,
            "incoming_calls": incoming,
            "outgoing_calls": outgoing,
            "file_path": str(path),
        }
    except Exception as exc:
        record_call("lsp_call_hierarchy", language, "error")
        raise LSPToolException(f"Call hierarchy failed: {exc}") from exc


# Tool definitions for LangChain
LSP_TOOLS = [
    {
        "name": "lsp_hover",
        "description": "Get hover information for a position in a file (signature, type, documentation)",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "line": {"type": "integer", "description": "Line number (0-based)"},
                "column": {"type": "integer", "description": "Column number (0-based)"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path", "line", "column"],
        },
    },
    {
        "name": "lsp_definition",
        "description": "Get definition location for a symbol at the given position",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "line": {"type": "integer", "description": "Line number (0-based)"},
                "column": {"type": "integer", "description": "Column number (0-based)"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path", "line", "column"],
        },
    },
    {
        "name": "lsp_references",
        "description": "Get all references to a symbol at the given position",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "line": {"type": "integer", "description": "Line number (0-based)"},
                "column": {"type": "integer", "description": "Column number (0-based)"},
                "include_declaration": {
                    "type": "boolean",
                    "description": "Whether to include the declaration itself",
                    "default": True,
                },
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path", "line", "column"],
        },
    },
    {
        "name": "lsp_symbol_search",
        "description": "Search for symbols in the workspace",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
                "limit": {
                    "type": "integer",
                    "description": "Maximum number of results",
                    "default": 10,
                },
            },
            "required": ["query"],
        },
    },
    {
        "name": "lsp_rename",
        "description": "Rename a symbol at the given position",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "line": {"type": "integer", "description": "Line number (0-based)"},
                "column": {"type": "integer", "description": "Column number (0-based)"},
                "new_name": {
                    "type": "string",
                    "description": "New name for the symbol",
                },
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path", "line", "column", "new_name"],
        },
    },
    {
        "name": "lsp_diagnostics",
        "description": "Get diagnostics for a file (errors, warnings, etc.)",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "lsp_code_action",
        "description": "Get available code actions at the given position",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "line": {"type": "integer", "description": "Line number (0-based)"},
                "column": {"type": "integer", "description": "Column number (0-based)"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path", "line", "column"],
        },
    },
    {
        "name": "lsp_format",
        "description": "Format a file via LSP textDocument/formatting (write operation)",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "lsp_organize_imports",
        "description": "Apply source.organizeImports as a WorkspaceEdit (write operation)",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path"],
        },
    },
    {
        "name": "lsp_call_hierarchy",
        "description": "Get incoming/outgoing call hierarchy for a symbol (read-only)",
        "parameters": {
            "type": "object",
            "properties": {
                "file_path": {"type": "string", "description": "Path to the file"},
                "line": {"type": "integer", "description": "Line number (0-based)"},
                "column": {"type": "integer", "description": "Column number (0-based)"},
                "direction": {
                    "type": "string",
                    "description": "prepare, incoming, outgoing or both",
                    "default": "both",
                },
                "workspace": {
                    "type": "string",
                    "description": "Workspace directory",
                    "default": ".",
                },
            },
            "required": ["file_path", "line", "column"],
        },
    },
]
