"""E2E (P-40): mode-gate enforcement through the real graph and sessions API."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver
from pydantic import Field

import app.api.sessions as api_sessions
from app.core import agent
from app.core.agent_modes import current_agent_mode
from app.core.config import clear_settings_cache
from app.core.llm.cost_router import ModelSelection
from app.core.observability.spans import clear_span_buffer, get_span_buffer
from app.core.subagents import SubagentRunner


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"DATABASE_URL", "LOG_LEVEL"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    clear_span_buffer()
    api_sessions._session_policies.clear()
    yield
    clear_settings_cache()
    clear_span_buffer()
    api_sessions._session_policies.clear()


@tool
def write(path: str, content: str) -> str:
    """Write content to a file (test double for the real write tool)."""
    target = Path(path)
    target.write_text(content, encoding="utf-8")
    return f"wrote {target}"


class _ScriptedModel(BaseChatModel):
    """Records bound tools/prompts, replays scripted AIMessages."""

    responses: list[AIMessage] = Field(default_factory=list)
    prompts: list[list[Any]] = Field(default_factory=list)
    bound_tools: list[list[str]] = Field(default_factory=list)
    tool_choices: list[Any] = Field(default_factory=list)
    index: int = 0

    @property
    def _llm_type(self) -> str:
        return "orya-mode-fake"

    def bind_tools(self, tools: Any, **kwargs: Any) -> _ScriptedModel:
        self.bound_tools.append([getattr(t, "name", "") for t in tools])
        self.tool_choices.append(kwargs.get("tool_choice"))
        return self

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.prompts.append(list(messages))
        response = self.responses[min(self.index, len(self.responses) - 1)]
        self.index += 1
        return ChatResult(generations=[ChatGeneration(message=response)])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        result = self._generate(messages, stop=stop, run_manager=run_manager)
        message = result.generations[0].message
        if message.tool_calls:
            call = message.tool_calls[0]
            yield ChatGenerationChunk(
                message=AIMessageChunk(
                    content="",
                    tool_call_chunks=[
                        {
                            "name": call["name"],
                            "args": json.dumps(call["args"]),
                            "id": call["id"],
                            "index": 0,
                            "type": "tool_call_chunk",
                        }
                    ],
                )
            )
        else:
            yield ChatGenerationChunk(message=AIMessageChunk(content=message.content))


def _write_call(path: Path) -> AIMessage:
    return AIMessage(
        content="",
        tool_calls=[
            {"name": "write", "args": {"path": str(path), "content": "x"}, "id": "w1"}
        ],
    )


@pytest.fixture
def mode_api(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """API seams: shared MemorySaver, session row with settable agent_mode."""
    state: dict[str, Any] = {
        "checkpointer": MemorySaver(),
        "session_row": {
            "session_id": "mode-1",
            "status": "active",
            "agent_mode": "build",
        },
        "extra_tools": [],
        "model": None,
        "built": [],
    }

    async def _resolve():
        return state["checkpointer"], True

    async def _noop(*args, **kwargs):
        return None

    async def _session(session_id, *args, **kwargs):
        return dict(state["session_row"], session_id=session_id)

    async def _set_mode(session_id, agent_mode, *args, **kwargs):
        state["session_row"]["agent_mode"] = agent_mode
        return dict(state["session_row"], session_id=session_id)

    async def _set_dir(session_id, working_dir, *args, **kwargs):
        state["session_row"]["working_dir"] = working_dir
        return dict(state["session_row"], session_id=session_id)

    async def _resolve_model(
        identity, requested_model, requested_provider, *, tier=None
    ):
        return ModelSelection(model=None, tier=tier or "")

    async def _migration(*args, **kwargs):
        return SimpleNamespace(model=None, provider=None, migration_id="")

    def _build(thread_id, checkpointer, **kwargs):
        state["built"].append(dict(kwargs))
        kwargs["model"] = state["model"]
        kwargs["extra_tools"] = list(state["extra_tools"])
        return agent.build_session_graph(thread_id, checkpointer, **kwargs)

    monkeypatch.setattr(api_sessions, "resolve_checkpointer", _resolve)
    monkeypatch.setattr(api_sessions, "build_session_graph", _build)
    monkeypatch.setattr(api_sessions, "ensure_session", _noop)
    monkeypatch.setattr(api_sessions, "log_message", _noop)
    monkeypatch.setattr(api_sessions, "get_session", _session)
    monkeypatch.setattr(api_sessions, "set_session_agent_mode", _set_mode)
    monkeypatch.setattr(api_sessions, "set_session_working_dir", _set_dir)
    monkeypatch.setattr(api_sessions, "resolve_turn_model", _resolve_model)
    monkeypatch.setattr(api_sessions, "resolve_migration", _migration)
    return state


def _system_prompts(model: _ScriptedModel) -> list[str]:
    return [
        message.content
        for prompt in model.prompts
        for message in prompt
        if isinstance(message, SystemMessage)
    ]


def _mode_denials() -> list[Any]:
    return [
        s
        for s in get_span_buffer()
        if s.span_type == "agent.permission"
        and s.attributes.get("permission.mode_reason") == "true"
        and s.status == "deny"
    ]


def test_plan_hides_and_denies_write(client, mode_api, tmp_path: Path) -> None:
    target = tmp_path / "nope.txt"
    model = _ScriptedModel(
        responses=[
            _write_call(target),
            AIMessage(content="I cannot write files in plan mode."),
        ]
    )
    mode_api["model"] = model
    mode_api["session_row"]["agent_mode"] = "plan"

    response = client.post(
        "/sessions/mode-plan/messages",
        json={"content": "write a file", "permission_mode": "permissive"},
    )

    assert response.status_code == 200
    assert model.bound_tools
    assert "write" not in model.bound_tools[0]
    assert "read" in model.bound_tools[0]
    assert any("# Agent Mode: Plan" in text for text in _system_prompts(model))
    payload = response.json()
    assert payload["status"] == "ok"
    assert _mode_denials()
    assert (
        "agent mode plan is read-only"
        in _mode_denials()[0].attributes["permission.reason"]
    )
    assert "I cannot write files in plan mode." in payload["reply"]
    assert not target.exists()
    assert current_agent_mode() == "build"


def test_plan_filters_extra_tools_and_preserves_gate(
    client, mode_api, tmp_path: Path
) -> None:
    target = tmp_path / "extra.txt"
    model = _ScriptedModel(
        responses=[_write_call(target), AIMessage(content="Refused.")]
    )
    mode_api["model"] = model
    mode_api["session_row"]["agent_mode"] = "plan"
    mode_api["extra_tools"] = [write]

    response = client.post(
        "/sessions/mode-extra/messages",
        json={"content": "write via extra tool", "permission_mode": "auto"},
    )

    assert response.status_code == 200
    assert "write" not in model.bound_tools[0]
    assert not target.exists()
    assert _mode_denials()
    assert (
        "agent mode plan is read-only"
        in _mode_denials()[0].attributes["permission.reason"]
    )


def test_pending_write_resume_in_plan_denies(client, mode_api, tmp_path: Path) -> None:
    target = tmp_path / "pending.txt"
    model = _ScriptedModel(
        responses=[
            _write_call(target),
            _write_call(target),
            AIMessage(content="Refused in plan mode."),
        ]
    )
    mode_api["model"] = model
    mode_api["session_row"]["agent_mode"] = "build"

    first = client.post(
        "/sessions/mode-resume/messages",
        json={"content": "write a file", "permission_mode": "strict"},
    )
    assert first.status_code == 200
    assert first.json()["status"] == "interrupted"
    assert first.json()["pending_interrupt"]["tool"] == "write"
    assert not target.exists()

    # P-41: the switch is persisted through PATCH between /messages and /resume.
    switched = client.patch("/sessions/mode-resume", json={"agent_mode": "plan"})
    assert switched.status_code == 200
    assert switched.json()["agent_mode"] == "plan"
    assert any(s.span_type == "mode.switch" for s in get_span_buffer())

    resumed = client.post(
        "/sessions/mode-resume/resume",
        json={"decision": "allow", "permission_mode": "strict"},
    )
    assert resumed.status_code == 200
    assert resumed.json()["status"] == "ok"
    assert resumed.json()["agent_mode"] == "plan"
    loop_spans = [s for s in get_span_buffer() if s.span_type == "agent.loop"]
    assert loop_spans and loop_spans[-1].attributes["agent.mode"] == "plan"
    assert _mode_denials()
    assert (
        "agent mode plan is read-only"
        in _mode_denials()[0].attributes["permission.reason"]
    )
    assert not target.exists()


async def test_task_in_plan_subagent_cannot_write(
    client, mode_api, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("ORYA_SUBAGENT_ALLOWED_TOOLS", "write")
    clear_settings_cache()
    target = tmp_path / "subagent.txt"
    parent = _ScriptedModel(
        responses=[
            AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "task",
                        "args": {"description": f"write {target}"},
                        "id": "t1",
                    }
                ],
            ),
            AIMessage(content="Plan complete."),
        ]
    )
    child = _ScriptedModel(
        responses=[_write_call(target), AIMessage(content="Cannot write in plan.")]
    )
    mode_api["model"] = parent
    mode_api["session_row"]["agent_mode"] = "plan"
    monkeypatch.setattr(SubagentRunner, "_selected_model", lambda self: child)

    response = client.post(
        "/sessions/mode-sub/messages",
        params={"stream": "true"},
        json={"content": "delegate a write"},
    )
    assert response.status_code == 200
    assert "event: done" in response.text
    assert child.bound_tools
    assert "write" not in child.bound_tools[0]
    assert not target.exists()
    assert current_agent_mode() == "build"


def test_plan_slash_preset_does_not_change_session_mode(client, mode_api) -> None:
    model = _ScriptedModel(responses=[AIMessage(content="A step-by-step plan.")])
    mode_api["model"] = model
    mode_api["session_row"]["agent_mode"] = "build"

    response = client.post(
        "/sessions/mode-slash/messages",
        json={"content": "/plan refactor the router"},
    )
    assert response.status_code == 200
    assert mode_api["session_row"]["agent_mode"] == "build"
    assert mode_api["built"][-1]["tool_choice"] == "none"
    assert any("## Slash command: /plan" in text for text in _system_prompts(model))
    assert not any("# Agent Mode: Plan" in text for text in _system_prompts(model))
