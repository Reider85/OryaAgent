"""P-24: concurrent tester, partial diffs and early abort (unit)."""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import FrozenInstanceError
from types import SimpleNamespace
from typing import Any

import pytest

from app.api.metrics import _render_tri_model_metrics
from app.core.config import get_settings
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.workflow.metrics import get_tri_model_stats, reset_tri_model_stats
from app.core.workflow.partial_diff_parser import (
    PartialDiff,
    parse_partial_diff,
    partial_checkable_criteria,
)
from app.core.workflow.tri_model import TriModelPipeline

PLAN_JSON = json.dumps(
    {
        "steps": ["add health endpoint"],
        "criteria": ["endpoint exists at /health", "tests pass"],
        "prefetch_hints": [],
        "tier": "large",
    }
)
EARLY_FAIL_JSON = json.dumps(
    {
        "verdict": "fail",
        "message": "health endpoint is missing",
        "confidence": 0.95,
        "failed_criteria": ["endpoint exists at /health"],
    }
)
PASS_JSON = json.dumps({"verdict": "pass", "message": "ok", "confidence": 0.9})


@pytest.fixture(autouse=True)
def _reset() -> None:
    clear_span_buffer()
    reset_tri_model_stats()
    yield
    clear_span_buffer()
    reset_tri_model_stats()


class FakeModel:
    """Scripted tester/planner exposing the real ainvoke seam."""

    def __init__(self, responses: list[str]) -> None:
        self.responses = responses
        self.messages: list[list[Any]] = []

    async def ainvoke(self, messages: list[Any]) -> Any:
        self.messages.append(messages)
        index = min(len(self.messages) - 1, len(self.responses) - 1)
        return SimpleNamespace(
            content=self.responses[index],
            usage_metadata={"input_tokens": 10, "output_tokens": 20},
            tool_calls=[],
        )

    def bind_tools(self, tools: list[Any]) -> FakeModel:
        return self


class FakeStreamModel:
    """Executor emitting v2 events with a slow, multi-chunk token stream."""

    def __init__(self, chunks: list[str], *, delay: float = 0.05) -> None:
        self.chunks = chunks
        self.delay = delay
        self.emitted = 0
        self.ainvoke_calls = 0
        self.stream_calls = 0
        self.early_at = 0.0
        self.stopped_at = 0.0
        self.final = SimpleNamespace(
            content="".join(chunks),
            usage_metadata={"input_tokens": 10, "output_tokens": 20},
            tool_calls=[],
        )

    async def ainvoke(self, messages: list[Any]) -> Any:
        self.ainvoke_calls += 1
        return self.final

    async def astream_events(self, messages: list[Any], *, version: str, **_: Any):
        assert version == "v2"
        self.stream_calls += 1
        try:
            for chunk in self.chunks:
                await asyncio.sleep(self.delay)
                self.emitted += 1
                yield {
                    "event": "on_chat_model_stream",
                    "data": {
                        "chunk": SimpleNamespace(
                            content=chunk, tool_calls=[], tool_call_chunks=[]
                        )
                    },
                }
            yield {"event": "on_chat_model_end", "data": {"output": self.final}}
        finally:
            self.stopped_at = time.monotonic()


class _EarlyFailTester(FakeModel):
    def __init__(self) -> None:
        super().__init__([EARLY_FAIL_JSON])
        self.early_at = 0.0

    async def ainvoke(self, messages: list[Any]) -> Any:
        result = await super().ainvoke(messages)
        self.early_at = time.monotonic()
        return result


def _pipeline(executor: Any, tester: Any, *, max_replans: int = 0) -> TriModelPipeline:
    return TriModelPipeline(
        planner=FakeModel([PLAN_JSON]),
        executor=executor,
        tester=tester,
        max_replans=max_replans,
    )


def _valid_chunks() -> list[str]:
    return [
        "```python\n",
        "from fastapi import FastAPI\n",
        "app = FastAPI()\n",
        "@app.get('/health')\n",
        "def health(): return {'ok': True}\n",
        "```\n",
        "done\n",
    ]


def test_parse_partial_diff_detects_open_and_closed_blocks() -> None:
    open_diff = parse_partial_diff("```python\nx = 1\n")
    closed_diff = parse_partial_diff("```python\nx = 1\n```")
    assert open_diff is not None and not open_diff.closed and open_diff.valid
    assert closed_diff is not None and closed_diff.closed and closed_diff.valid
    next_diff = parse_partial_diff("```python\nx = 2\n```")
    assert next_diff is not None and next_diff.sha256 != closed_diff.sha256
    with pytest.raises(FrozenInstanceError):
        open_diff.text = "mutated"


def test_parse_partial_diff_aborts_on_malformed_closed_block() -> None:
    diff = parse_partial_diff("```python\ndef broken(:\n```")
    assert diff is not None and diff.malformed and not diff.early_checkable


def test_parse_partial_diff_accepts_unified_diff_blocks() -> None:
    diff = parse_partial_diff(
        "```diff\n--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n+def health(): pass\n```"
    )
    assert diff is not None and diff.closed and diff.valid
    assert "def health(): pass" in diff.code


def test_partial_checkable_criteria_filters_final_only_checks() -> None:
    assert partial_checkable_criteria(["endpoint exists at /health", "tests pass"]) == [
        "endpoint exists at /health"
    ]


async def test_concurrent_start_and_early_abort(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "concurrent_tester_enabled", True)
    executor = FakeStreamModel(_valid_chunks())
    tester = _EarlyFailTester()
    pipeline = _pipeline(executor, tester)

    result = await pipeline.execute_turn({"session_id": "s1"}, [], "add health")

    assert result.verdict.verdict == "fail"
    assert result.verdict.is_early_fail
    assert executor.stream_calls == 1
    assert executor.emitted < len(executor.chunks)
    assert executor.stopped_at - tester.early_at <= 0.1
    records = get_span_buffer()
    kinds = {record.span_type for record in records}
    assert {"agent.test.concurrent", "agent.test.early_abort"} <= kinds
    concurrent = next(r for r in records if r.span_type == "agent.test.concurrent")
    assert concurrent.attributes["concurrent"] is True
    early = next(r for r in records if r.span_type == "agent.test.early_abort")
    assert early.attributes["verdict"] == "fail"
    stats = get_tri_model_stats()
    assert stats["concurrent_tests"] == 1
    assert stats["early_aborts"] == 1
    assert "orya_tri_model_early_abort_total 1" in "\n".join(
        _render_tri_model_metrics()
    )


async def test_malformed_partial_diff_restarts_with_final_diff(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "concurrent_tester_enabled", True)
    executor = FakeStreamModel(["```python\ndef broken(:\n```\n", "done\n"])
    tester = FakeModel([PASS_JSON])
    pipeline = _pipeline(executor, tester)

    result = await pipeline.execute_turn({"session_id": "s1"}, [], "add health")

    assert result.verdict.verdict == "pass"
    assert len(tester.messages) == 1
    assert get_tri_model_stats()["partial_restarts"] == 1
    assert get_tri_model_stats()["early_aborts"] == 0
    aborted = [
        r
        for r in get_span_buffer()
        if r.span_type == "agent.test.concurrent" and r.attributes.get("aborted")
    ]
    assert len(aborted) == 1


async def test_flag_off_keeps_sequential_executor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "concurrent_tester_enabled", False)
    executor = FakeStreamModel(_valid_chunks())
    tester = FakeModel([PASS_JSON])
    pipeline = _pipeline(executor, tester)

    await pipeline.execute_turn({"session_id": "s1"}, [], "add health")

    assert executor.ainvoke_calls == 1
    assert executor.stream_calls == 0
    assert "agent.test.concurrent" not in {r.span_type for r in get_span_buffer()}
    assert get_tri_model_stats()["concurrent_tests"] == 0


async def test_astream_turn_forwards_v2_events(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "concurrent_tester_enabled", True)
    executor = FakeStreamModel(_valid_chunks(), delay=0.0)
    pipeline = _pipeline(executor, FakeModel([EARLY_FAIL_JSON]))

    events = [
        event
        async for event in pipeline.astream_turn(
            {
                "task": "add health",
                "session_id": "s2",
                "tokens": {},
                "cost_usd": 0.0,
                "models": {},
                "replan_count": 0,
            }
        )
    ]

    assert any(e.get("event", "").startswith("on_chain_") for e in events)
    assert any(e.get("event") == "on_turn_end" for e in events)
    assert executor.stream_calls == 1


def test_zero_valued_metric_is_always_exposed() -> None:
    text = "\n".join(_render_tri_model_metrics())
    assert "orya_tri_model_early_abort_total 0" in text
    assert "# TYPE orya_tri_model_early_abort_total counter" in text


def test_partial_diff_type_is_exported() -> None:
    assert PartialDiff.__name__ == "PartialDiff"
