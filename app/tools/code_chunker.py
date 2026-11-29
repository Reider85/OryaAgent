"""Tool: code_chunker — tree-sitter AST-aware chunks (P-03).

Splits a source file into semantic chunks (functions, classes and top-level
statements) for OriaHS indexing. Supported languages: Python, JavaScript,
TypeScript, Go and Rust. Each chunk carries ``path``, ``symbol_name``,
``symbol_type``, ``start_line`` and ``end_line`` metadata and maps to one
OriaHS document with ``external_ref = <path>::<symbol_name>`` (the piece
deferred by P-02). The tool degrades silently when disabled — the PROD
priority postulate forbids surfacing degradation as an error.
"""

from __future__ import annotations

import asyncio
import json
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Annotated, Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.cache import build_cache_key, from_cache_result, get_cache
from app.core.config import get_settings
from app.core.observability.spans import emit_span
from app.core.security import (
    check_injection,
    injection_warning,
    sanitize_untrusted,
    session_id_from_config,
)
from app.tools._validators import validate_path

CODE_CHUNKER_DISABLED_MESSAGE = "code chunking disabled"

LANGUAGE_BY_SUFFIX = {
    ".py": "python",
    ".js": "javascript",
    ".jsx": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".go": "go",
    ".rs": "rust",
}

SYMBOL_TYPES: dict[str, dict[str, str]] = {
    "python": {
        "class_definition": "class",
        "function_definition": "function",
    },
    "javascript": {
        "class_declaration": "class",
        "function_declaration": "function",
        "generator_function_declaration": "function",
        "method_definition": "method",
    },
    "typescript": {
        "class_declaration": "class",
        "interface_declaration": "interface",
        "type_alias_declaration": "type",
        "function_declaration": "function",
        "method_definition": "method",
    },
    "go": {
        "type_declaration": "type",
        "function_declaration": "function",
        "method_declaration": "method",
    },
    "rust": {
        "struct_item": "struct",
        "enum_item": "enum",
        "trait_item": "trait",
        "impl_item": "impl",
        "function_item": "function",
    },
}

_NAME_NODE_TYPES = ("identifier", "type_identifier", "field_identifier", "name")
_SKIP_STATEMENT_TYPES = frozenset({"package_clause"})


@dataclass(frozen=True)
class CodeChunk:
    """One AST-aware chunk of a source file (P-03)."""

    path: str
    language: str
    symbol_name: str
    symbol_type: str
    start_line: int
    end_line: int
    content: str

    @property
    def external_ref(self) -> str:
        """OriaHS document key: ``<path>::<symbol_name>`` (P-03)."""
        return f"{self.path}::{self.symbol_name}"


def _node_name(node: Any) -> str | None:
    for child in node.children:
        if child.type in _NAME_NODE_TYPES:
            text = child.text
            if isinstance(text, bytes):
                return text.decode("utf-8", errors="replace")
            return str(text)
    return None


def chunk_code(
    code: str, *, path: str = "<memory>", language: str | None = None
) -> list[CodeChunk]:
    """Split source text into AST-aware chunks for a supported language."""
    import tree_sitter_languages as tsl

    resolved = language or LANGUAGE_BY_SUFFIX.get(Path(path).suffix.lower())
    types = SYMBOL_TYPES.get(resolved or "")
    if not resolved or not types:
        return []

    raw = code.encode("utf-8")
    tree = tsl.get_parser(resolved).parse(raw)
    collected: list[tuple[int, int, str, str, str, str]] = []

    def visit(node: Any, parent_names: tuple[str, ...]) -> None:
        symbol_type = types.get(node.type)
        names = parent_names
        if symbol_type:
            name = _node_name(node) or node.type
            names = (*parent_names, name)
            collected.append(
                (
                    node.start_byte,
                    node.end_byte,
                    "::".join(names),
                    symbol_type,
                    node.start_point[0] + 1,
                    node.end_point[0] + 1,
                )
            )
        for child in node.children:
            visit(child, names)

    visit(tree.root_node, ())
    for child in tree.root_node.children:
        if (
            child.type in types
            or child.type in _SKIP_STATEMENT_TYPES
            or not child.text
            or not child.text.strip()
        ):
            continue
        name = _node_name(child) or f"<statement:{child.start_point[0] + 1}>"
        collected.append(
            (
                child.start_byte,
                child.end_byte,
                name,
                "statement",
                child.start_point[0] + 1,
                child.end_point[0] + 1,
            )
        )

    collected.sort(key=lambda item: (item[0], item[3], item[2]))
    counts = Counter(item[2] for item in collected)
    seen: Counter[str] = Counter()
    chunks: list[CodeChunk] = []
    for start, end, name, symbol_type, start_line, end_line in collected:
        seen[name] += 1
        unique_name = name if counts[name] == 1 else f"{name}~{start_line}"
        chunks.append(
            CodeChunk(
                path=path,
                language=resolved,
                symbol_name=unique_name,
                symbol_type=symbol_type,
                start_line=start_line,
                end_line=end_line,
                content=raw[start:end].decode("utf-8", errors="replace"),
            )
        )
    return chunks


def chunk_file(path: str | Path, *, language: str | None = None) -> list[CodeChunk]:
    """Read a file and split it into AST-aware chunks (sync; call in a thread)."""
    file_path = Path(path)
    content = file_path.read_text(encoding="utf-8", errors="replace")
    return chunk_code(content, path=str(file_path), language=language)


@tool
async def code_chunker(
    path: Annotated[
        str,
        "Path to a Python, JS/TS, Go or Rust source file to split into AST-aware chunks.",
    ],
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode; carries the tool_call_id for the from_cache marker.",
    ] = None,
) -> str | ToolMessage:
    """Split a source file into AST-aware code chunks for semantic indexing."""
    settings = get_settings()
    if not settings.code_chunker_enabled:
        emit_span(
            span_type="code.chunk",
            name="code.chunker",
            attributes={
                "code.chunker.path": path,
                "code.chunker.status": "degraded",
                "code.chunker.source": "kill_switch",
            },
            status="degraded",
        )
        return CODE_CHUNKER_DISABLED_MESSAGE

    resolved = validate_path(path)
    if not resolved.exists():
        raise ToolException(f"Path does not exist: {path}")
    if not resolved.is_file():
        raise ToolException(f"Not a file: {path}")

    cache_key = build_cache_key("code_chunker", {"path": str(resolved)}, str(resolved))
    cache = get_cache()
    cached = await cache.get(cache_key)
    if cached is not None:
        return from_cache_result(
            cached,
            name="code_chunker",
            tool_call_id=getattr(runtime, "tool_call_id", None),
        )

    try:
        chunks = await asyncio.to_thread(chunk_file, resolved)
    except OSError as exc:
        raise ToolException(f"Cannot chunk {path}: {exc}") from exc

    rendered = json.dumps(
        [asdict(chunk) for chunk in chunks], ensure_ascii=False, indent=2
    )
    injection = check_injection(rendered, source="code_chunker")
    has_injection = bool(injection and injection_warning in injection)
    if injection and has_injection:
        rendered += f"\n{injection}"

    result = sanitize_untrusted(
        rendered,
        source="code_chunker",
        session_id=session_id_from_config(getattr(runtime, "config", None)),
    )
    await cache.set(cache_key, result, ttl=settings.code_chunker_cache_ttl_s)
    emit_span(
        span_type="code.chunk",
        name=f"code.chunker:{resolved.name}",
        attributes={
            "code.chunker.path": str(resolved),
            "code.chunker.language": chunks[0].language if chunks else "",
            "code.chunker.count": len(chunks),
            "code.chunker.has_injection": has_injection,
        },
    )
    return result
