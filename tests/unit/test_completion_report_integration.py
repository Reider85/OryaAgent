"""Integration tests for the completion report + remaining stop fixes."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.tools import ToolException, tool
from langgraph.checkpoint.memory import InMemorySaver

from app.core import agent
from app.core.config import clear_settings_cache
from app.core.context import trim_messages
from app.core.graph import (
    RECOVER_MESSAGE_MARKER,
    build_graph,
    default_run_config,
)
from app.core.permissions import Decision
from app.core.prompt import build_stable_prefix, completion_block
from app.core.turn_report import capture_snapshot
from app.ui import chainlit_app as ui


class _FakeState:
    def __init__(self, values: dict[str, Any], next: tuple = ()) -> None:
        self.values = values
        self.next = next
        self.tasks: tuple = ()


class _FakeGraph:
    def __init__(
        self,
        values: dict[str, Any],
        events: list[dict[str, Any]] | None = None,
    ) -> None:
        self._state = _FakeState(values)
        self._events = events or []

    async def astream_events(self, input, config=None, *, version=None):
        for event in self._events:
            yield event

    async def aget_state(self, config):
        return self._state


def _ev(name: str, **data: Any) -> dict[str, Any]:
    return {"event": name, "run_id": "r1", "data": data}


async def test_agent_done_carries_report_and_appends_markdown(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "old.txt").write_text("base", encoding="utf-8")
    snapshot = capture_snapshot(tmp_path)
    (tmp_path / "old.txt").write_text("changed", encoding="utf-8")
    (tmp_path / "new.txt").write_text("created", encoding="utf-8")

    values = {
        "messages": [
            HumanMessage(content="do it"),
            AIMessage(
                content="",
                tool_calls=[{"name": "write", "args": {"path": "new.txt"}, "id": "c1"}],
            ),
            AIMessage(content="Готово."),
        ],
        "turn_snapshot": snapshot,
        "stop_reason": "",
        "todo": [],
    }
    graph = _FakeGraph(
        values,
        [_ev("on_chat_model_stream", chunk=AIMessageChunk(content="Готово."))],
    )

    events = [event async for event in agent.stream_turn(graph, "do it", {})]
    done = events[-1][1]

    assert done["status"] == "ok"
    assert done["report"]["status"] == "completed"
    paths = {f["path"]: f["operation"] for f in done["report"]["files"]}
    assert paths == {"new.txt": "created", "old.txt": "modified"}
    assert "## Отчёт о выполнении" in done["reply"]
    assert "`new.txt` — создан" in done["reply"]
    assert done["reply"].startswith("Готово.")

    result = await agent.run_turn(graph, "do it", {})
    assert result.report is not None
    assert result.report["status"] == "completed"


async def test_final_answer_text_skips_recover_message() -> None:
    graph = _FakeGraph(
        {
            "messages": [
                HumanMessage(content="task"),
                AIMessage(content="настоящий ответ"),
                AIMessage(
                    content="recover self-talk",
                    additional_kwargs={RECOVER_MESSAGE_MARKER: True},
                ),
            ]
        }
    )
    assert await agent.final_answer_text(graph, {}) == "настоящий ответ"


def test_trim_messages_pins_active_task_when_budget_is_tiny() -> None:
    old = [HumanMessage(content=f"old turn {i} " + "x" * 2000) for i in range(3)]
    task = HumanMessage(content="TASK: must survive trimming " + "y" * 200)
    tail = [
        AIMessage(content="working " + "z" * 4000),
        AIMessage(content="more " + "w" * 4000),
    ]

    trimmed = trim_messages([*old, task, *tail], max_tokens=400)

    assert any(
        isinstance(message, HumanMessage) and str(message.content).startswith("TASK:")
        for message in trimmed
    )


@tool
def boom(text: str) -> str:
    """Always fails."""
    raise ToolException("kaboom")


class _ScriptedModel:
    def __init__(self, *responses: AIMessage) -> None:
        self._responses = list(responses)
        self.prompts: list[list[Any]] = []

    async def ainvoke(self, messages: Any, **kwargs: Any) -> AIMessage:
        self.prompts.append(list(messages))
        if not self._responses:
            raise AssertionError("model called more often than scripted")
        return self._responses.pop(0)


class _AllowPolicy:
    def check(self, tool_call: Any) -> Decision:
        return Decision(action="allow", reason="mock")

    def record_session_allow(self, tool_name: str) -> None:
        pass


async def test_recover_text_only_does_not_silently_end_turn(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ORYA_RECOVERY_MAX_ROUNDS", "2")
    clear_settings_cache()
    model = _ScriptedModel(
        AIMessage(
            content="",
            tool_calls=[{"name": "boom", "args": {"text": "x"}, "id": "c1"}],
        ),
        AIMessage(content="recover: I give up"),  # text-only recover answer
        AIMessage(content="final: blocked by failure, not finished"),
    )
    graph = build_graph([boom], model, InMemorySaver(), _AllowPolicy())

    result = await graph.ainvoke(
        {"messages": [HumanMessage("do the task")]}, default_run_config("t-stall")
    )

    assert result["stop_reason"] == "recovery_stalled"
    assert result["messages"][-1].content == "final: blocked by failure, not finished"
    recover_messages = [
        m
        for m in result["messages"]
        if isinstance(m, AIMessage) and m.additional_kwargs.get(RECOVER_MESSAGE_MARKER)
    ]
    assert recover_messages and recover_messages[0].content == "recover: I give up"


def test_completion_block_is_stable_prompt_prefix() -> None:
    block = completion_block()
    assert "Completion Protocol" in block
    assert "which files" in block
    assert "verify" in block.lower()
    prefix = build_stable_prefix([])
    assert block in prefix


async def test_chainlit_renders_completion_report_card(fake_cl_factory) -> None:
    fake = fake_cl_factory()

    class _FakeReply:
        def __init__(self) -> None:
            self.tokens: list[str] = []
            self.content = ""

        async def stream_token(self, token: str) -> None:
            self.tokens.append(token)
            self.content += token

    reply = _FakeReply()
    report = {
        "status": "completed",
        "status_label": "✅ Задача выполнена",
        "summary": "Сделан шаг",
        "files": [{"path": "a.txt", "operation": "created", "tool": "write"}],
        "checks": [{"command": "pytest", "exit_code": 0, "ok": True}],
        "remaining": [],
        "stop_reason": "",
        "actions": 1,
        "markdown": "## Отчёт о выполнении",
    }
    payload = json.dumps(
        {"status": "ok", "reply": "Сделан шаг", "report": report},
        ensure_ascii=False,
    )
    text = f"event: done\ndata: {payload}\n\n"

    async def lines():
        for line in text.split("\n"):
            yield line

    done, _, _ = await ui._render_events(reply, {}, lines())

    assert done["report"]["status"] == "completed"
    cards = [
        msg
        for msg in fake.messages
        if msg.elements and getattr(msg.elements[0], "name", "") == "CompletionReport"
    ]
    assert len(cards) == 1
    props = cards[0].elements[0].props
    assert props["status"] == "completed"
    assert props["files"][0]["path"] == "a.txt"
    assert props["checks"][0]["ok"] is True


@pytest.fixture
def fake_cl_factory(monkeypatch: pytest.MonkeyPatch):
    from tests.unit.test_chainlit_status_ui import _FakeCl

    def make() -> Any:
        fake = _FakeCl()
        monkeypatch.setattr(ui, "cl", fake)
        return fake

    return make
