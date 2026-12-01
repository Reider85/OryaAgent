"""Unit tests for P-16 — speculative pre-fetcher (read-ahead from LLM stream)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import ToolMessage

import app.core.prefetch as prefetch_module
from app.core.agent import stream_graph_events
from app.core.cache import MemoryCache, build_cache_key, get_cache, set_cache
from app.core.config import clear_settings_cache
from app.core.observability.spans import clear_span_buffer
from app.core.prefetch import (
    SpeculativePrefetcher,
    get_prefetch_stats,
    get_prefetcher,
    reset_prefetch_stats,
    set_prefetcher,
)
from app.tools.read import read


class _Chunk:
    def __init__(self, chunks: list[dict[str, Any]]) -> None:
        self.tool_call_chunks = chunks


class _FakeGraph:
    def __init__(self, events: list[dict[str, Any]]) -> None:
        self.events = events
        self.calls: list[tuple[Any, Any, str]] = []

    async def astream_events(self, payload: Any, config: Any, version: str):
        self.calls.append((payload, config, version))
        for event in self.events:
            yield event


class _FakeRead:
    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.gate = gate

    async def ainvoke(self, args: dict[str, Any]) -> str:
        self.calls.append(args)
        if self.gate is not None:
            await self.gate.wait()
        return "cached content"


def _path_args(path: str | Path) -> str:
    return json.dumps({"path": str(path)})


def _tool_event(
    name: str,
    args: Any,
    *,
    index: int = 0,
    call_id: str = "call_1",
) -> dict[str, Any]:
    return {
        "event": "on_chat_model_stream",
        "data": {
            "chunk": _Chunk(
                [{"index": index, "id": call_id, "name": name, "args": args}]
            )
        },
        "run_id": "run_1",
    }


def _end_event(args: dict[str, Any], output: Any) -> dict[str, Any]:
    return {
        "event": "on_tool_end",
        "name": "read",
        "data": {"input": args, "output": output},
        "run_id": "run_1",
    }


async def _drain(prefetcher: SpeculativePrefetcher) -> None:
    pending = list(prefetcher._pending)
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CACHE_BACKEND", "memory")
    clear_settings_cache()
    set_cache(MemoryCache())
    set_prefetcher(None)
    reset_prefetch_stats()
    clear_span_buffer()
    yield
    set_prefetcher(None)
    set_cache(None)
    reset_prefetch_stats()
    clear_settings_cache()


async def test_disabled_stream_is_untouched(monkeypatch):
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    graph = _FakeGraph([_tool_event("read", '{"path": "a.txt"}'), {"event": "token"}])

    events = [
        event async for event in get_prefetcher().stream_with_prefetch(graph, {}, {})
    ]

    assert len(events) == 2
    assert graph.calls == [({}, {}, "v2")]
    assert fake_read.calls == []
    assert get_prefetch_stats() == {
        "hits": 0,
        "misses": 0,
        "skips": {},
        "edit_reuses": 0,
    }


async def test_partial_read_chunk_schedules_detached_prefetch(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    gate = asyncio.Event()
    fake_read = _FakeRead(gate)
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    target = tmp_path / "a.txt"
    target.write_text("hello", encoding="utf-8")
    prefetcher = get_prefetcher()
    payload = _path_args(target)
    prefix = '{"path": "'
    events = [
        _tool_event("read", prefix, index=0),
        _tool_event(None, payload[len(prefix) :], index=0),
        {"event": "token"},
    ]
    graph = _FakeGraph(events)

    seen = []
    async for event in prefetcher.stream_with_prefetch(graph, {}, {}):
        seen.append(event)

    assert len(seen) == 3
    gate.set()
    await _drain(prefetcher)
    assert fake_read.calls == [{"path": str(target)}]


async def test_cache_hit_counted_when_read_served_from_prefetch(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    target = tmp_path / "a.txt"
    target.write_text("hello", encoding="utf-8")
    prefetcher = get_prefetcher()
    graph = _FakeGraph(
        [
            _tool_event("read", _path_args(target)),
            _end_event(
                {"path": str(target)},
                ToolMessage(
                    content="cached content",
                    tool_call_id="call_1",
                    metadata={"from_cache": True},
                ),
            ),
        ]
    )

    async for _ in prefetcher.stream_with_prefetch(graph, {}, {}):
        pass
    await _drain(prefetcher)

    stats = get_prefetch_stats()
    assert stats["hits"] == 1
    assert stats["misses"] == 0
    assert stats["skips"] == {}


async def test_scheduled_but_unused_prefetch_counts_miss(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    target = tmp_path / "a.txt"
    target.write_text("hello", encoding="utf-8")
    prefetcher = get_prefetcher()
    graph = _FakeGraph([_tool_event("read", _path_args(target))])

    async for _ in prefetcher.stream_with_prefetch(graph, {}, {}):
        pass
    await _drain(prefetcher)

    assert get_prefetch_stats()["misses"] == 1
    assert get_prefetch_stats()["hits"] == 0


async def test_overload_skips_without_blocking(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    gate = asyncio.Event()
    fake_read = _FakeRead(gate)
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    first = tmp_path / "a.txt"
    second = tmp_path / "b.txt"
    prefetcher = SpeculativePrefetcher(max_concurrent=1)
    monkeypatch.setattr("app.core.agent.get_prefetcher", lambda: prefetcher)
    graph = _FakeGraph(
        [
            _tool_event("read", _path_args(first), index=0),
            _tool_event("read", _path_args(second), index=1),
        ]
    )

    from app.core.agent import _stream_normalized

    async for _ in _stream_normalized(graph, {}, {}):
        pass

    await asyncio.sleep(0)
    assert fake_read.calls == [{"path": str(first)}]
    assert get_prefetch_stats()["skips"].get("overload") == 1
    gate.set()
    await _drain(prefetcher)


async def test_edit_after_read_reuses_prefetched_path(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    target = tmp_path / "a.txt"
    target.write_text("hello", encoding="utf-8")
    prefetcher = get_prefetcher()
    graph = _FakeGraph(
        [
            _tool_event("read", _path_args(target), index=0),
            _tool_event("edit", _path_args(target), index=1),
        ]
    )

    async for _ in prefetcher.stream_with_prefetch(graph, {}, {}):
        pass
    await _drain(prefetcher)

    assert fake_read.calls == [{"path": str(target)}]
    assert get_prefetch_stats()["edit_reuses"] == 1


async def test_unknown_tool_is_never_prefetched(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    target = tmp_path / "a.txt"
    graph = _FakeGraph(
        [
            _tool_event("write", _path_args(target), index=0),
            _tool_event("bash", '{"command": "echo hi"}', index=1),
        ]
    )

    async for _ in get_prefetcher().stream_with_prefetch(graph, {}, {}):
        pass

    assert fake_read.calls == []
    assert get_prefetch_stats() == {
        "hits": 0,
        "misses": 0,
        "skips": {},
        "edit_reuses": 0,
    }


async def test_invalid_path_degrades_silently(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    outside = Path(tmp_path.anchor) / "definitely-outside-orya.txt"
    prefetcher = get_prefetcher()
    graph = _FakeGraph([_tool_event("read", _path_args(outside))])

    async for _ in prefetcher.stream_with_prefetch(graph, {}, {}):
        pass
    await _drain(prefetcher)

    assert fake_read.calls == []
    assert get_prefetch_stats()["skips"].get("read_error") == 1


async def test_real_prefetch_warms_the_tool_cache(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    target = tmp_path / "a.txt"
    target.write_text("warm me", encoding="utf-8")
    prefetcher = get_prefetcher()
    graph = _FakeGraph([_tool_event("read", _path_args(target))])

    async for _ in prefetcher.stream_with_prefetch(graph, {}, {}):
        pass
    await _drain(prefetcher)

    key = build_cache_key(
        "read",
        {"path": str(target), "start_line": 1, "end_line": 2000},
        target.stat().st_mtime_ns,
    )
    assert await get_cache().get(key) is not None
    result = await read.ainvoke({"path": str(target)})
    assert "warm me" in result


async def test_agent_stream_wires_prefetch(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_PREFETCH_ENABLED", "true")
    clear_settings_cache()
    fake_read = _FakeRead()
    monkeypatch.setattr(prefetch_module, "read", fake_read)
    target = tmp_path / "a.txt"
    target.write_text("hello", encoding="utf-8")
    graph = _FakeGraph(
        [
            _tool_event("read", _path_args(target)),
            {
                "event": "on_chat_model_stream",
                "data": {"chunk": type("C", (), {"content": "ok"})()},
            },
        ]
    )

    events = [event async for event in stream_graph_events(graph, "do it", {})]

    assert ("token", {"content": "ok"}) in events
    await _drain(get_prefetcher())
    assert fake_read.calls == [{"path": str(target)}]


def test_singleton_honors_concurrency_setting(monkeypatch):
    monkeypatch.setenv("ORYA_PREFETCH_MAX_CONCURRENT", "2")
    clear_settings_cache()
    set_prefetcher(None)

    assert get_prefetcher().max_concurrent == 2
    assert get_prefetcher() is get_prefetcher()
