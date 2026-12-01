"""Tool: memory_search — hybrid L1/L2 memory retrieval (P-18).

Contract: ``memory_search(query, types=None, top_k=5) -> str``.

L1 is the local SQLite FTS5 index (lexical); L2 is OriaHS/Qdrant reached
through the ``oriahs-mcp`` ``hybrid_search`` tool (semantic). Results are
normalized to one shape, merged with configurable weights (lexical 0.4 /
semantic 0.6 by default), deduplicated by ``memory_id`` and filtered so a
session only ever sees its own project plus ``__global__`` items.

The L2 leg is optional: an unavailable MCP facade, a missing collection or a
down backend degrade to L1-only results instead of an error.
"""

from __future__ import annotations

import ast
import json
import logging
from typing import Annotated, Any

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.config import get_settings
from app.core.memory.project import current_project, is_visible_project
from app.core.memory.sqlitestore import get_sqlite_store
from app.core.observability.spans import timed_span
from app.core.security import (
    check_injection,
    injection_warning,
    sanitize_untrusted,
    session_id_from_config,
)
from app.mcp.client import get_mcp_client

logger = logging.getLogger(__name__)


def _as_dict(value: Any) -> dict[str, Any]:
    """Parse the SQLiteStore metadata representation without eval."""
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = ast.literal_eval(value)
        except (ValueError, SyntaxError):
            return {}
        if isinstance(parsed, dict):
            return parsed
    return {}


def _score(value: Any) -> float:
    """Clamp a backend score into ``[0, 1]``."""
    try:
        return min(1.0, max(0.0, float(value)))
    except (TypeError, ValueError):
        return 0.0


def _l1_items(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize FTS5 rows (bm25 rank is negative — smaller is better)."""
    items: list[dict[str, Any]] = []
    for row in rows:
        metadata = _as_dict(row.get("metadata"))
        try:
            rank = float(row.get("relevance_score", 0.0))
        except (TypeError, ValueError):
            rank = 0.0
        items.append(
            {
                "memory_id": str(row.get("id") or ""),
                "text": str(row.get("content") or ""),
                "type": metadata.get("type") or metadata.get("kind") or "fact",
                "project": metadata.get("project"),
                "source": metadata.get("source") or "l1",
                "created_at": row.get("created_at"),
                "confidence": metadata.get("confidence", 1.0),
                "score": 1.0 / (1.0 + abs(rank)),
                "layer": "l1",
            }
        )
    return items


def _mcp_hits(raw: list[Any]) -> list[dict[str, Any]]:
    """Unwrap the MCP text-content envelope into result dictionaries."""
    hits: list[dict[str, Any]] = []
    for chunk in raw:
        if isinstance(chunk, dict) and "score" in chunk:
            hits.append(chunk)
            continue
        text = chunk.get("text") if isinstance(chunk, dict) else chunk
        if not isinstance(text, str):
            continue
        try:
            parsed = json.loads(text)
        except (json.JSONDecodeError, TypeError):
            continue
        if isinstance(parsed, list):
            hits.extend(item for item in parsed if isinstance(item, dict))
        elif isinstance(parsed, dict):
            hits.append(parsed)
    return hits


def _l2_items(hits: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Normalize OriaHS search hits into the shared memory shape."""
    items: list[dict[str, Any]] = []
    for hit in hits:
        items.append(
            {
                "memory_id": str(
                    hit.get("memory_id") or hit.get("doc_id") or hit.get("id") or ""
                ),
                "text": str(hit.get("content") or hit.get("snippet") or ""),
                "type": hit.get("type") or "fact",
                "project": hit.get("project"),
                "source": hit.get("source") or "l2",
                "created_at": hit.get("created_at"),
                "confidence": hit.get("confidence", 1.0),
                "score": _score(hit.get("score")),
                "layer": "l2",
            }
        )
    return items


def _merge(
    items: list[dict[str, Any]], *, lexical_weight: float, semantic_weight: float
) -> list[dict[str, Any]]:
    """Weighted fusion with dedup by memory_id (highest score wins)."""
    total = lexical_weight + semantic_weight or 1.0
    merged: dict[str, dict[str, Any]] = {}
    for item in items:
        key = item["memory_id"] or f"content:{hash(item['text'])}"
        existing = merged.get(key)
        if existing is None:
            candidate = dict(item)
            candidate["_layers"] = {item["layer"]}
            candidate["_layer_scores"] = {item["layer"]: item["score"]}
            candidate["_best_text_score"] = item["score"]
            merged[key] = candidate
        else:
            existing["_layers"].add(item["layer"])
            layer = item["layer"]
            existing["_layer_scores"][layer] = max(
                existing["_layer_scores"].get(layer, 0.0), item["score"]
            )
            if item["score"] > existing["_best_text_score"]:
                existing["text"] = item["text"]
                existing["_best_text_score"] = item["score"]
    for item in merged.values():
        layers = item.pop("_layers")
        item.pop("_best_text_score", None)
        layer_scores = item.pop("_layer_scores")
        item["layers"] = "+".join(sorted(layers))
        item["score"] = (
            sum(
                weight * layer_scores[layer]
                for layer, weight in (
                    ("l1", lexical_weight),
                    ("l2", semantic_weight),
                )
                if layer in layer_scores
            )
            / total
        )
    return sorted(merged.values(), key=lambda item: item["score"], reverse=True)


def _format(items: list[dict[str, Any]]) -> str:
    """Render retrieved memories for LLM consumption."""
    if not items:
        return "No memories found."
    lines = []
    for index, item in enumerate(items, 1):
        layers = item.get("layers", item["layer"])
        text = item["text"].replace("\n", " ")
        snippet = text[:500] + ("..." if len(text) > 500 else "")
        lines.append(
            f"{index}. [{item['type']}] score {item['score']:.3f} "
            f"({layers}, project={item['project']}, id={item['memory_id']})\n"
            f"   {snippet}"
        )
    return "\n".join(lines)


@tool
async def memory_search(
    query: Annotated[
        str, "Question about past decisions, learned facts or similar problems"
    ],
    types: Annotated[
        list[str] | None,
        "Optional memory kinds to restrict results to (e.g. decision, fact)",
    ] = None,
    top_k: Annotated[int, "Maximum number of results to return (default: 5)"] = 5,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by ToolNode; carries the thread id for L1 isolation",
    ] = None,
) -> str:
    """Search past decisions and learned memories (hybrid lexical + semantic)."""
    settings = get_settings()
    attrs: dict[str, Any] = {
        "memory.query": query[:100],
        "memory.top_k": top_k,
        "memory.types": ",".join(types) if types else "",
        "memory.project": current_project(),
        "memory.degraded": "false",
    }
    with timed_span(
        span_type="memory.read", name="memory.read", attributes=attrs
    ) as attrs:
        if not query.strip():
            raise ToolException("Query cannot be empty")
        effective_top_k = min(max(1, top_k or 5), settings.memory_search_top_k_max)
        attrs["memory.top_k"] = effective_top_k
        project = attrs["memory.project"]
        session_id = session_id_from_config(getattr(runtime, "config", None)) or project

        allowed_types = set(types) if types else None
        items: list[dict[str, Any]] = []

        try:
            store = await get_sqlite_store()
            rows = await store.search_memories(
                session_id, query, limit=effective_top_k * 2
            )
            l1 = [
                item
                for item in _l1_items(rows)
                if (allowed_types is None or item["type"] in allowed_types)
                and is_visible_project(
                    item["project"],
                    current=project,
                    global_project=settings.memory_search_global_project,
                )
            ]
            items.extend(l1)
            attrs["memory.layer.l1_count"] = len(l1)
        except Exception as exc:
            attrs["memory.degraded"] = "true"
            attrs["memory.layer.l1_count"] = 0
            logger.warning("L1 memory search failed: %s", exc)

        l2_count = 0
        if settings.memory_search_enabled:
            try:
                raw = await get_mcp_client().call_tool(
                    "hybrid_search",
                    {
                        "query": query,
                        "top_k": effective_top_k,
                        "collection": settings.memory_search_collection,
                        "project": project,
                        "filters": {"project": project},
                        "rerank": False,
                    },
                )
                l2 = [
                    item
                    for item in _l2_items(_mcp_hits(raw))
                    if (allowed_types is None or item["type"] in allowed_types)
                    and is_visible_project(
                        item["project"],
                        current=project,
                        global_project=settings.memory_search_global_project,
                    )
                ]
                items.extend(l2)
                l2_count = len(l2)
            except Exception as exc:
                attrs["memory.degraded"] = "true"
                attrs["memory.l2_error"] = str(exc)[:200]
                logger.warning("L2 memory search degraded to L1: %s", exc)
        else:
            attrs["memory.degraded"] = "true"
        attrs["memory.layer.l2_count"] = l2_count

        merged = _merge(
            items,
            lexical_weight=settings.memory_search_lexical_weight,
            semantic_weight=settings.memory_search_semantic_weight,
        )[:effective_top_k]
        attrs["memory.results_count"] = len(merged)
        attrs["memory.status"] = "ok"

        formatted = _format(merged)
        pattern = check_injection(
            formatted,
            source="tool.memory_search",
            session_id=session_id,
        )
        attrs["security.incident"] = "true" if pattern else "false"
        if pattern:
            formatted += f"\n{injection_warning(pattern)}"
        return sanitize_untrusted(
            formatted, source="memory_search", session_id=session_id
        )
