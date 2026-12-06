"""E2E (P-38): slash presets reach the system prompt through the SSE turn."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, SystemMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langgraph.checkpoint.memory import MemorySaver
from pydantic import Field

from app.api import sessions as api_sessions
from app.core.config import clear_settings_cache
from app.core.graph import build_graph
from app.core.llm.cost_router import ModelSelection


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"DATABASE_URL", "LOG_LEVEL"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


class _RecordingModel(BaseChatModel):
    """Answers without tools and records the system prompt it received."""

    prompts: list[list[Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "orya-slash-recorder"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.prompts.append(list(messages))
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="ok"))])

    def _stream(self, messages, stop=None, run_manager=None, **kwargs):
        result = self._generate(messages, stop=stop, run_manager=run_manager)
        yield result.generations[0]


@pytest.fixture
def slash_api(monkeypatch: pytest.MonkeyPatch):
    """Install scripted API seams; return captured graph kwargs + model."""
    state: dict[str, Any] = {"tool_choice": None, "tier": None}
    model = _RecordingModel()
    checkpointer = MemorySaver()

    async def _resolve_checkpointer():
        return checkpointer, True

    def _build(
        thread_id,
        _checkpointer,
        *,
        model=None,
        provider=None,
        policy=None,
        system_prompt_fn=None,
        tool_choice=None,
    ):
        state["tool_choice"] = tool_choice
        return build_graph(
            [],
            model_instance,
            _checkpointer,
            policy,
            system_prompt_fn=system_prompt_fn,
            tool_choice=tool_choice,
        )

    async def _noop(*args, **kwargs):
        return None

    async def _session(session_id, *args, **kwargs):
        return {"session_id": session_id, "status": "active"}

    async def _resolve_model(
        identity, requested_model, requested_provider, *, tier=None
    ):
        state["tier"] = tier
        return ModelSelection(model=None, tier=tier or "")

    monkeypatch.setattr(api_sessions, "resolve_checkpointer", _resolve_checkpointer)
    monkeypatch.setattr(api_sessions, "build_session_graph", _build)
    monkeypatch.setattr(api_sessions, "ensure_session", _noop)
    monkeypatch.setattr(api_sessions, "log_message", _noop)
    monkeypatch.setattr(api_sessions, "get_session", _session)
    monkeypatch.setattr(api_sessions, "resolve_turn_model", _resolve_model)
    monkeypatch.setattr(api_sessions, "record_hook_execution", _noop)

    model_instance = model
    return state, model


def _system_prompts(model: _RecordingModel) -> list[str]:
    return [
        message.content
        for prompt in model.prompts
        for message in prompt
        if isinstance(message, SystemMessage)
    ]


def test_review_command_injects_preset(client, slash_api) -> None:
    state, model = slash_api
    response = client.post(
        "/sessions/slash-1/messages",
        params={"stream": "true"},
        json={
            "content": "/review app/core/graph.py",
            "command": "/review app/core/graph.py",
        },
    )
    assert response.status_code == 200
    prompts = _system_prompts(model)
    assert any("## Slash command: /review" in text for text in prompts)
    assert any("app/core/graph.py" in text for text in prompts)
    assert state["tool_choice"] is None


def test_plan_command_uses_small_tier_and_first_hop_restriction(
    client, slash_api
) -> None:
    state, model = slash_api
    response = client.post(
        "/sessions/slash-2/messages",
        params={"stream": "true"},
        json={"content": "/plan refactor the router"},
    )
    assert response.status_code == 200
    assert state["tier"] == "small"
    assert state["tool_choice"] == "none"
    assert any("## Slash command: /plan" in text for text in _system_prompts(model))


def test_unknown_command_is_a_plain_turn(client, slash_api) -> None:
    state, model = slash_api
    response = client.post(
        "/sessions/slash-3/messages",
        params={"stream": "true"},
        json={"content": "/not-a-command"},
    )
    assert response.status_code == 200
    assert state["tool_choice"] is None
    assert not any("Slash command:" in text for text in _system_prompts(model))


def test_slash_commands_endpoint_lists_eight(client) -> None:
    response = client.get("/slash/commands")
    assert response.status_code == 200
    names = [item["name"] for item in response.json()]
    assert names == [
        "audit",
        "check",
        "compare",
        "component",
        "explain",
        "history",
        "plan",
        "review",
    ]
