"""Symbolic classifier: deterministic intent bypass for the executor LLM (P-21)."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, NamedTuple

from langchain_core.messages import HumanMessage

from app.core.config import get_settings
from app.core.llm.factory import get_llm
from app.core.observability.spans import emit_span, timed_span
from app.core.security import detect_injection, wrap_untrusted
from app.core.workflow.prompts import SYMBOLIC_CLASSIFIER_PROMPT
from app.core.workflow.symbolic_metrics import count_fallback, count_shortcut

logger = logging.getLogger(__name__)


class SymbolicPattern(NamedTuple):
    """One row of the deterministic-intent table (first match wins)."""

    pattern_id: str
    regex: re.Pattern[str]
    tool: str
    arg_map: dict[str, str]


# P-21: the only four deterministic intents. Patterns live here — never in
# if/elif chains in the pipeline or the agent loop.
SYMBOLIC_PATTERNS: tuple[SymbolicPattern, ...] = (
    SymbolicPattern(
        "rename",
        re.compile(
            r"^\s*rename\s+(?P<old>[\w.\-/]+)\s+(?:to|into)\s+(?P<new>[\w.\-/]+)",
            re.IGNORECASE,
        ),
        "lsp.rename",
        {"old_name": "old", "new_name": "new"},
    ),
    SymbolicPattern(
        "format",
        re.compile(
            r"^\s*format\s+(?P<file>[^\s]+\.(?:py|ts|tsx|js|jsx|rs|go|java|cpp|c|rb))\b",
            re.IGNORECASE,
        ),
        "lsp.format",
        {"file_path": "file"},
    ),
    SymbolicPattern(
        "organize_imports",
        re.compile(
            r"^\s*organize\s+imports?\s+(?:in\s+)?(?P<file>[^\s]+\.[\w]+)",
            re.IGNORECASE,
        ),
        "lsp.organize_imports",
        {"file_path": "file"},
    ),
    SymbolicPattern(
        "extract_variable",
        re.compile(
            r"^\s*extract\s+(?:variable|function)\s+(?P<name>[\w]+)"
            r"(?:\s+from\s+(?P<file>[^\s]+\.[\w]+))?",
            re.IGNORECASE,
        ),
        "lsp.extract_variable",
        {"name": "name", "file": "file"},
    ),
)

#: Whitelist derived from the table — never duplicate allowed tools in ifs.
ALLOWED_SYMBOLIC_TOOLS = frozenset(row.tool for row in SYMBOLIC_PATTERNS)


@dataclass(frozen=True)
class ShortcutResult:
    """A classified symbolic intent that is safe to execute directly."""

    tool: str
    args: dict[str, Any]
    output: str = ""
    needs_confirm: bool = False


def _tool_text(result: Any) -> str:
    """Normalize one tool result to text."""
    content = getattr(result, "content", result)
    if isinstance(content, str):
        return content
    try:
        return json.dumps(content, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(content)


def _emit_shortcut_span(
    tool: str,
    args: dict[str, Any],
    *,
    bypass: bool,
    session_id: str | None = None,
    **extra: Any,
) -> None:
    """Emit ``agent.symbolic_shortcut`` (never raises into the agent loop)."""
    attributes: dict[str, Any] = {
        "tool.name": tool,
        "tool.args": json.dumps(args, ensure_ascii=False, sort_keys=True),
        "bypass_executor": "true" if bypass else "false",
        **extra,
    }
    if session_id:
        attributes["session_id"] = session_id
    try:
        emit_span(
            span_type="agent.symbolic_shortcut",
            name="agent.symbolic_shortcut",
            attributes=attributes,
        )
    except Exception:  # pragma: no cover - observability is best-effort
        logger.warning("symbolic shortcut span failed", exc_info=True)


class SymbolicClassifier:
    """Regex-first intent classifier with an optional LLM-mini fallback (P-21)."""

    def classify(self, prompt: str) -> tuple[str | None, dict[str, Any] | None]:
        """Match one of the four deterministic patterns; no LLM, never raises."""
        text = str(prompt or "").strip()
        for row in SYMBOLIC_PATTERNS:
            match = row.regex.match(text)
            if not match:
                continue
            groups = match.groupdict()
            args = {
                arg: groups[group]
                for arg, group in row.arg_map.items()
                if groups.get(group)
            }
            return row.tool, args
        return None, None

    async def classify_async(
        self,
        prompt: str,
        *,
        llm: Any = None,
    ) -> tuple[str | None, dict[str, Any] | None]:
        """Regex fast path, then an LLM-mini fallback for non-regex matches."""
        settings = get_settings()
        if not settings.symbolic_shortcut_enabled:
            return None, None
        tool, args = self.classify(prompt)
        if tool is not None:
            return tool, args
        try:
            from app.core.workflow.tri_model import _parse_json, _response_text

            model = llm or get_llm(model=settings.symbolic_classifier_model)
            response = await model.ainvoke(
                [
                    HumanMessage(
                        content=SYMBOLIC_CLASSIFIER_PROMPT.format(
                            prompt=str(prompt)[:2000]
                        )
                    )
                ]
            )
            data = _parse_json(_response_text(response))
            candidate = str(data.get("tool") or "").strip()
            if candidate not in ALLOWED_SYMBOLIC_TOOLS:
                return None, None
            raw_args = data.get("args")
            if not isinstance(raw_args, dict):
                return None, None
            parsed = {
                str(key): str(value)
                for key, value in raw_args.items()
                if isinstance(key, str) and value is not None
            }
            return candidate, parsed
        except Exception as exc:
            logger.debug("symbolic LLM-mini fallback failed: %s", exc)
            return None, None


_classifier: SymbolicClassifier | None = None


def get_symbolic_classifier() -> SymbolicClassifier:
    """Cached entry point for the stateless classifier."""
    global _classifier
    if _classifier is None:
        _classifier = SymbolicClassifier()
    return _classifier


async def _resolve_rename_args(
    args: dict[str, Any], tools: Sequence[Any]
) -> tuple[dict[str, Any], bool]:
    """Turn ``old_name`` into a position and flag oversized renames."""
    resolved = dict(args)
    search = next(
        (t for t in tools if getattr(t, "name", None) == "lsp_symbol_search"), None
    )
    if search is None:
        return resolved, False
    try:
        raw = await search.ainvoke(
            {"query": str(args.get("old_name", "")), "limit": 1000}
        )
    except Exception as exc:
        logger.debug("symbolic rename symbol search failed: %s", exc)
        return resolved, False
    payload = raw if isinstance(raw, dict) else {}
    symbols = payload.get("symbols") or []
    files = {
        str((s.get("location") or {}).get("uri") or s.get("uri") or "")
        for s in symbols
        if isinstance(s, dict)
    }
    files.discard("")
    too_many = len(files) > int(get_settings().symbolic_rename_max_files)
    for symbol in symbols:
        if not isinstance(symbol, dict):
            continue
        if str(symbol.get("name", "")) != str(args.get("old_name", "")):
            continue
        location = symbol.get("location") or {}
        uri = str(location.get("uri") or "")
        start = (location.get("range") or {}).get("start") or {}
        if uri.startswith("file://"):
            from urllib.parse import unquote, urlparse

            resolved["file_path"] = unquote(urlparse(uri).path)
        elif uri:
            resolved["file_path"] = uri
        resolved["line"] = int(start.get("line", 0))
        resolved["column"] = int(start.get("character", 0))
        break
    return resolved, too_many


async def try_symbolic_shortcut(
    prompt: str,
    *,
    tools: Sequence[Any] | None = None,
    policy: Any = None,
    classifier: SymbolicClassifier | None = None,
    llm: Any = None,
    session_id: str | None = None,
    classification: tuple[str | None, dict[str, Any] | None] | None = None,
) -> ShortcutResult | None:
    """Classify and, when safe and available, execute the intent directly.

    Returns ``None`` for every non-symbolic or fallback case so callers simply
    continue with the regular executor LLM. A ``needs_confirm`` result means
    the LSP call is prepared but must pass the human permission gate first.
    Callers count eligible turns via :func:`symbolic_metrics.count_turn`.
    """
    settings = get_settings()
    if not settings.symbolic_shortcut_enabled:
        return None
    tool_list = list(tools or [])
    if classification is None:
        active = classifier or get_symbolic_classifier()
        tool, args = await active.classify_async(prompt, llm=llm)
    else:
        tool, args = classification
    if tool is None:
        return None
    args = dict(args or {})
    if tool in {"lsp.format", "lsp.organize_imports"} and "file" in args:
        # P-32: LLM-mini fallback may emit the old arg name; the LSP tools
        # take ``file_path``. Keep the execution seam consistent.
        args.setdefault("file_path", args.pop("file"))
    available = {getattr(t, "name", None) for t in tool_list}
    tool_name = tool.replace(".", "_")
    if tool_name not in available:
        count_fallback()
        _emit_shortcut_span(
            tool,
            args,
            bypass=False,
            session_id=session_id,
            **{"fallback.reason": "tool_unavailable"},
        )
        return None

    if policy is not None:
        try:
            decision = policy.check({"name": tool, "args": args})
        except Exception as exc:  # fail-closed
            decision = "deny"
            logger.debug("symbolic permission check failed: %s", exc)
        action = getattr(decision, "action", decision)
        if action != "allow":
            count_fallback()
            _emit_shortcut_span(
                tool,
                args,
                bypass=False,
                session_id=session_id,
                **{"fallback.reason": f"permission_{action}"},
            )
            return None

    needs_confirm = False
    if tool == "lsp.rename":
        args, needs_confirm = await _resolve_rename_args(args, tool_list)
        if needs_confirm:
            _emit_shortcut_span(
                tool,
                args,
                bypass=False,
                session_id=session_id,
                **{"confirm.required": "true"},
            )
            return ShortcutResult(tool=tool, args=args, output="", needs_confirm=True)

    target = next(t for t in tool_list if getattr(t, "name", None) == tool_name)
    with timed_span(
        span_type="tool.call",
        name=f"tool.call:{tool_name}",
        attributes={"tool.name": tool_name},
    ) as span:
        try:
            text = _tool_text(await target.ainvoke(args))
        except Exception as exc:
            count_fallback()
            span["status"] = "error"
            _emit_shortcut_span(
                tool,
                args,
                bypass=False,
                session_id=session_id,
                **{"fallback.reason": "tool_error"},
            )
            logger.debug("symbolic tool call failed: %s", exc)
            return None
        pattern = detect_injection(text)
        if pattern:
            span["security.incident"] = "true"
            text = f"[injection:{pattern}]\n{text}"

    count_shortcut()
    _emit_shortcut_span(tool, args, bypass=True, session_id=session_id)
    return ShortcutResult(
        tool=tool, args=args, output=wrap_untrusted(text), needs_confirm=False
    )
