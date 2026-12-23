"""Unit tests for P-34 todo_write / todo_read and plan streaming.

Covers acceptance criterion 1: ``todo_write`` with 5 items -> plan visible in
the next turn's system prompt and streamed as ``plan`` frames for the UI.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import ToolException
from langgraph.prebuilt import ToolRuntime

from app.core.agent import _stream_normalized
from app.core.config import clear_settings_cache
from app.core.dfc import dfc as dfc_module
from app.core.dfc import ensure_dfc
from app.core.graph import build_graph, default_run_config
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.permissions import PermissionConfig, PermissionPolicy
from app.core.prompt import build_system_prompt
from app.core.tools import get_tools
from app.tools.todo import todo_read, todo_write


def _runtime(session_id: str) -> ToolRuntime:
    return ToolRuntime(
        state={},
        context=None,
        config={"configurable": {"thread_id": session_id}},
        stream_writer=lambda _: None,
        tool_call_id="todo-test",
        store=None,
    )


def _items(count: int = 5) -> list[dict[str, str]]:
    return [
        {
            "id": str(i),
            "content": f"step {i}",
            "status": "pending" if i > 1 else "in_progress",
            "priority": "high" if i == 1 else "medium",
        }
        for i in range(1, count + 1)
    ]


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Any):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    monkeypatch.setattr(dfc_module, "_dfc_instance", None)
    clear_span_buffer()
    yield
    monkeypatch.setattr(dfc_module, "_dfc_instance", None)
    clear_settings_cache()


async def test_todo_write_and_read_are_session_scoped():
    payload = await todo_write.ainvoke(
        {"todo_list": _items(5), "runtime": _runtime("session-a")}
    )
    data = json.loads(payload)
    assert data["count"] == 5
    assert [item["id"] for item in data["entries"]] == ["1", "2", "3", "4", "5"]

    assert len(ensure_dfc().get_todos("session-a")) == 5
    assert ensure_dfc().get_todos("session-b") == []

    read_back = json.loads(await todo_read.ainvoke({"runtime": _runtime("session-a")}))
    assert read_back["entries"] == data["entries"]


async def test_todo_write_validates_status_priority_and_cap(
    monkeypatch: pytest.MonkeyPatch,
):
    with pytest.raises(ToolException, match="invalid status"):
        await todo_write.ainvoke(
            {
                "todo_list": [{"id": "1", "content": "x", "status": "bogus"}],
                "runtime": _runtime("s"),
            }
        )
    with pytest.raises(ToolException, match="duplicate todo id"):
        await todo_write.ainvoke(
            {
                "todo_list": [
                    {"id": "1", "content": "x"},
                    {"id": "1", "content": "y"},
                ],
                "runtime": _runtime("s"),
            }
        )
    monkeypatch.setenv("ORYA_TODO_MAX_ITEMS", "2")
    clear_settings_cache()
    with pytest.raises(ToolException, match="maximum is 2"):
        await todo_write.ainvoke({"todo_list": _items(3), "runtime": _runtime("s")})
    assert [s.span_type for s in get_span_buffer()].count("tool.todo_write") == 3


async def test_todo_write_permission_allows():
    policy = PermissionPolicy("strict", config=PermissionConfig.default())
    assert policy.check({"name": "todo_write", "args": {}}).action == "allow"
    assert policy.check({"name": "todo_read", "args": {}}).action == "allow"


async def test_five_todos_visible_in_next_prompt_and_plan_event():
    config = default_run_config("plan-session")
    prompts: list[str] = []

    class _RecordingModel(FakeMessagesListChatModel):
        def bind_tools(self, tools: Any, **kwargs: Any):
            return self

        async def ainvoke(self, messages: Any, **kwargs: Any):
            prompts.append(messages[0].content)
            return await super().ainvoke(messages, **kwargs)

    model = _RecordingModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "todo_write",
                        "args": {"todo_list": _items(5)},
                        "id": "call-plan",
                    }
                ],
            ),
            AIMessage(content="plan recorded"),
        ]
    )
    graph = build_graph(
        get_tools(),
        model,
        None,
        PermissionPolicy("permissive"),
        system_prompt_fn=build_system_prompt,
    )

    events = [
        event
        async for event in _stream_normalized(
            graph, {"messages": [HumanMessage("make a 5-step plan")]}, config
        )
    ]
    plan_frames = [data for kind, data in events if kind == "plan"]
    assert len(plan_frames) == 1
    assert len(plan_frames[0]["entries"]) == 5
    assert plan_frames[0]["source"] == "todo_write"
    assert plan_frames[0]["entries"][0]["status"] == "in_progress"

    # The second model call (next step / turn) sees all five items in its
    # dynamic plan section, after the cacheable prefix.
    assert len(prompts) >= 2
    assert "# Current Plan" in prompts[-1]
    assert prompts[-1].index("# Untrusted Content Policy") < prompts[-1].index(
        "# Current Plan"
    )
    for i in range(1, 6):
        assert f"step {i}" in prompts[-1]

    todos = ensure_dfc().get_todos("plan-session")
    assert len(todos) == 5
    prompt = build_system_prompt({"messages": [], "todo": todos}, [])[0].content
    assert "# Current Plan" in prompt
    for i in range(1, 6):
        assert f"step {i}" in prompt
