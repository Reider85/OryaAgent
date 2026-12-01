"""P-18: memory_search hybrid retrieval, privacy and span tests (unit)."""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from langchain_core.tools import ToolException

import app.tools.memory as memory_module
from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.tools.memory import memory_search


class _FakeStore:
    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.rows = rows
        self.calls: list[dict[str, Any]] = []

    async def search_memories(
        self, session_id: str, query: str, limit: int = 10, offset: int = 0
    ) -> list[dict[str, Any]]:
        self.calls.append(
            {"session_id": session_id, "query": query, "limit": limit, "offset": offset}
        )
        return self.rows


class _FakeMCP:
    def __init__(self, hits: list[dict[str, Any]] | None = None, error=False) -> None:
        self.hits = hits or []
        self.error = error
        self.calls: list[dict[str, Any]] = []

    async def call_tool(
        self, tool_name: str, arguments: dict[str, Any]
    ) -> list[dict[str, Any]]:
        self.calls.append({"name": tool_name, "arguments": arguments})
        if self.error:
            raise RuntimeError("mcp down")
        return [{"type": "text", "text": json.dumps(self.hits)}]


def _row(
    memory_id: str,
    content: str,
    *,
    rank: float = -0.2,
    project: str | None = None,
    kind: str = "fact",
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"type": kind}
    if project is not None:
        metadata["project"] = project
    return {
        "id": memory_id,
        "session_id": "session-1",
        "content": content,
        "metadata": str(metadata),
        "created_at": "2026-12-01T00:00:00Z",
        "relevance_score": rank,
    }


def _hit(
    memory_id: str,
    content: str,
    *,
    score: float = 0.9,
    project: str | None = None,
    kind: str = "decision",
) -> dict[str, Any]:
    hit: dict[str, Any] = {
        "memory_id": memory_id,
        "content": content,
        "score": score,
        "type": kind,
    }
    if project is not None:
        hit["project"] = project
    return hit


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    clear_span_buffer()
    yield
    clear_settings_cache()
    clear_span_buffer()


def _install(monkeypatch, rows, mcp):
    async def fake_store():
        return _FakeStore(rows)

    monkeypatch.setattr(memory_module, "get_sqlite_store", fake_store)
    monkeypatch.setattr(memory_module, "get_mcp_client", lambda: mcp)
    return mcp


def _read_span():
    spans = [s for s in get_span_buffer() if s.span_type == "memory.read"]
    assert spans, "memory.read span must be emitted"
    return spans[-1]


async def test_weighted_merge_dedups_by_memory_id(monkeypatch):
    mcp = _install(
        monkeypatch,
        [_row("m1", "lexical fact", rank=-0.2)],
        _FakeMCP(
            [
                _hit("m1", "same memory semantic", score=0.9),
                _hit("m2", "semantic only", score=0.8),
            ]
        ),
    )

    result = await memory_search.ainvoke({"query": "past decision"})

    assert "same memory semantic" in result
    assert "semantic only" in result
    assert result.index("same memory semantic") < result.index("semantic only")
    assert "l1+l2" in result
    span = _read_span()
    assert span.attributes["memory.results_count"] == 2
    assert span.attributes["memory.layer.l1_count"] == 1
    assert span.attributes["memory.layer.l2_count"] == 2
    assert mcp.calls[0]["name"] == "hybrid_search"
    assert mcp.calls[0]["arguments"]["collection"] == "agent_memory"


async def test_types_and_project_isolation(monkeypatch):
    mcp = _install(
        monkeypatch,
        [
            _row("own", "own fact", kind="fact"),
            _row("foreign", "foreign fact", project="other-project", kind="fact"),
            _row("global", "global decision", project="__global__", kind="decision"),
        ],
        _FakeMCP(
            [
                _hit("l2-foreign", "foreign decision", project="other-project"),
                _hit("l2-own", "own decision"),
            ]
        ),
    )

    result = await memory_search.ainvoke({"query": "decisions", "types": ["decision"]})

    assert "global decision" in result
    assert "own decision" in result
    assert "foreign fact" not in result
    assert "foreign decision" not in result
    assert "own fact" not in result
    assert _read_span().attributes["memory.types"] == "decision"
    assert mcp.calls[0]["arguments"]["project"]


async def test_l2_failure_degrades_to_l1(monkeypatch):
    _install(monkeypatch, [_row("m1", "lexical survives")], _FakeMCP(error=True))

    result = await memory_search.ainvoke({"query": "past"})

    assert "lexical survives" in result
    span = _read_span()
    assert span.attributes["memory.degraded"] == "true"
    assert span.attributes["memory.layer.l1_count"] == 1
    assert "mcp down" in span.attributes["memory.l2_error"]


async def test_top_k_is_clamped(monkeypatch, tmp_path):
    mcp = _install(
        monkeypatch, [], _FakeMCP([_hit(f"m{i}", f"hit {i}") for i in range(40)])
    )

    result = await memory_search.ainvoke({"query": "many", "top_k": 999})

    span = _read_span()
    assert span.attributes["memory.top_k"] == 20
    assert span.attributes["memory.results_count"] == 20
    assert mcp.calls[0]["arguments"]["top_k"] == 20
    assert result


async def test_empty_query_emits_error_span(monkeypatch):
    _install(monkeypatch, [], _FakeMCP())

    with pytest.raises(ToolException):
        await memory_search.ainvoke({"query": "   "})

    assert _read_span().status == "error"


async def test_kill_switch_degrades_without_mcp_call(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_MEMORY_SEARCH_ENABLED", "false")
    clear_settings_cache()
    mcp = _install(monkeypatch, [_row("m1", "l1 only")], _FakeMCP())

    result = await memory_search.ainvoke({"query": "past"})

    assert "l1 only" in result
    assert mcp.calls == []
    assert _read_span().attributes["memory.degraded"] == "true"
