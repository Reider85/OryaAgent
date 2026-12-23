"""Unit tests for P-34 generic subagents (SubagentRunner / task).

Covers acceptance criteria 2-4: depth-1 report + DFC snapshot isolation,
4 parallel subagents with the 5th waiting on the semaphore, budget degrade
without an exception in the UI, and depth-2 ``ToolException("depth limit")``.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage
from langchain_core.tools import ToolException
from langgraph.prebuilt import ToolRuntime

from app.core.config import clear_settings_cache
from app.core.cost_tracker import MemoryCostStore, set_cost_store
from app.core.dfc import dfc as dfc_module
from app.core.dfc import ensure_dfc
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.permissions import PermissionConfig, PermissionPolicy
from app.core.subagents import (
    MAX_SUBAGENT_DEPTH,
    SUBAGENT_DEFAULT_TOOLS,
    SubagentRunner,
    current_subagent_depth,
    reset_subagent_semaphores,
    subagent_depth_scope,
)
from app.core.tools import get_tools
from app.tools.task import task


def _runtime(session_id: str = "parent") -> ToolRuntime:
    return ToolRuntime(
        state={},
        context=None,
        config={"configurable": {"thread_id": session_id}},
        stream_writer=lambda _: None,
        tool_call_id="task-test",
        store=None,
    )


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    monkeypatch.setattr(dfc_module, "_dfc_instance", None)
    set_cost_store(None)
    clear_span_buffer()
    reset_subagent_semaphores()
    yield
    monkeypatch.setattr(dfc_module, "_dfc_instance", None)
    set_cost_store(None)
    clear_settings_cache()
    reset_subagent_semaphores()


def test_default_subagent_tools_exclude_mutating_tools():
    assert {
        "write",
        "edit",
        "bash",
        "pkg",
        "git",
        "delete",
    } & SUBAGENT_DEFAULT_TOOLS == set()
    assert "task" in SUBAGENT_DEFAULT_TOOLS
    assert MAX_SUBAGENT_DEPTH == 2
    assert "task" in [t.name for t in get_tools()]


async def test_depth1_report_and_snapshot_isolation():
    parent = ensure_dfc()
    parent.set_todos(
        "parent",
        [{"id": "1", "content": "original", "status": "pending", "priority": "high"}],
    )
    child_mutation = [
        {
            "id": "child",
            "content": "mutated in subagent",
            "status": "completed",
            "priority": "high",
        }
    ]
    model = FakeMessagesListChatModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "todo_write",
                        "args": {"todo_list": child_mutation},
                        "id": "child-call",
                    }
                ],
            ),
            AIMessage(content="Subagent found the answer."),
        ]
    )
    runner = SubagentRunner(
        dfc=parent,
        depth=1,
        model=model,
        policy=PermissionPolicy("permissive", config=PermissionConfig.default()),
        session_id="parent",
    )
    report = await runner.run("Investigate the issue")

    assert "Subagent found the answer." in report
    # The child's todo_write hit the isolated snapshot, never the parent DFC.
    assert parent.get_todos("parent")[0]["content"] == "original"
    assert len(parent.get_todos("parent")) == 1
    spans = [s for s in get_span_buffer() if s.span_type == "subagent.run"]
    assert len(spans) == 1
    assert spans[0].attributes["subagent.depth"] == 1
    assert spans[0].attributes["subagent.status"] == "completed"


async def test_four_parallel_subagents_fifth_waits(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_SUBAGENT_MAX_PARALLEL", "4")
    clear_settings_cache()
    active = 0
    peak = 0

    class _CountingModel(FakeMessagesListChatModel):
        async def ainvoke(self, messages: Any, **kwargs: Any):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            try:
                await asyncio.sleep(0.03)
                return AIMessage(content="done")
            finally:
                active -= 1

    def _make_runner() -> SubagentRunner:
        return SubagentRunner(
            depth=1,
            model=_CountingModel(responses=[AIMessage(content="done")]),
            policy=PermissionPolicy("permissive", config=PermissionConfig.default()),
            session_id="par",
        )

    reports = await asyncio.gather(*(_make_runner().run(f"task {i}") for i in range(6)))
    assert len(reports) == 6
    assert peak == 4


async def test_budget_degrade_before_launch_without_exception():
    calls = 0

    class _CountingModel(FakeMessagesListChatModel):
        async def ainvoke(self, messages: Any, **kwargs: Any):
            nonlocal calls
            calls += 1
            return AIMessage(content="should not run")

    runner = SubagentRunner(
        depth=1,
        model=_CountingModel(responses=[AIMessage(content="should not run")]),
        max_cost_usd=0.01,
        cost_estimator=lambda _: 0.5,
    )
    report = await runner.run("expensive task")
    assert "degraded before launch" in report
    assert calls == 0
    spans = [s for s in get_span_buffer() if s.span_type == "subagent.run"]
    assert spans[0].attributes["subagent.status"] == "budget_degraded"
    assert spans[0].attributes["subagent.degraded"] == "true"
    assert spans[0].attributes["cost.over_budget"] == "true"


async def test_budget_degrade_on_exhausted_daily_limit():
    store = MemoryCostStore()
    await store.set_limit("session:parent", 1.0)
    await store.add_spend("session:parent", 1.0)
    set_cost_store(store)

    from app.core.cost_tracker import with_cost_identity

    with with_cost_identity("session:parent"):
        report = await task.ainvoke(
            {
                "description": "research",
                "runtime": _runtime("parent"),
            }
        )
    assert "degraded before launch" in report


async def test_depth2_task_raises_depth_limit():
    assert current_subagent_depth() == 0
    with pytest.raises(ToolException, match="depth limit"):
        with subagent_depth_scope(1):
            await task.ainvoke({"description": "nested", "runtime": _runtime()})
