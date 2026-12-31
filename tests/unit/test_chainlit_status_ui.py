"""Unit tests for the Claude/OpenCode-like Chainlit status and tool UI.

Covers the ``TurnStatus`` / ``ToolCallCard`` custom elements, the ``thinking``
SSE frame rendering, live progress updates, and the persistent permission
prompt that reopens a paused run after a reload (no Chainlit websocket).
"""

from __future__ import annotations

import json
import os
import tomllib
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.config import clear_settings_cache
from app.ui import chainlit_app as ui

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"DATABASE_URL", "LOG_LEVEL"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_UI_SETTINGS_PATH", str(tmp_path / "settings.json"))
    clear_settings_cache()
    yield
    clear_settings_cache()


class _SessionStore:
    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


class _FakeElement:
    def __init__(self, name: str = "", props: dict | None = None, **_: Any) -> None:
        self.name = name
        self.props = dict(props or {})
        self.content = json.dumps(self.props)
        self.updates = 0

    async def update(self) -> None:
        self.updates += 1

    async def remove(self) -> None:
        pass


class _FakeMessage:
    def __init__(self, content: str = "", actions: Any = None) -> None:
        self.content = content
        self.actions = actions or []
        self.elements: list[Any] = []
        self.tokens: list[str] = []
        self.sent = 0
        self.updated = 0
        self.removed_actions = 0

    async def stream_token(self, token: str) -> None:
        self.tokens.append(token)
        self.content += token

    async def send(self) -> None:
        self.sent += 1

    async def update(self) -> None:
        self.updated += 1

    async def remove_actions(self) -> None:
        self.removed_actions += 1


class _FakeCl:
    def __init__(self) -> None:
        self.user_session = _SessionStore()
        self.messages: list[_FakeMessage] = []

    def Message(self, content: str = "", **kwargs: Any) -> _FakeMessage:  # noqa: N802
        message = _FakeMessage(content, actions=kwargs.get("actions"))
        message.elements = kwargs.get("elements") or []
        self.messages.append(message)
        return message

    def CustomElement(self, **kwargs: Any) -> _FakeElement:  # noqa: N802
        return _FakeElement(**kwargs)

    def Action(self, **kwargs: Any) -> Any:  # noqa: N802
        return SimpleNamespace(**kwargs)

    def Step(self, **kwargs: Any) -> Any:  # noqa: N802
        raise AssertionError("cl.Step must not be reached in unit tests")


@pytest.fixture
def fake_cl(monkeypatch: pytest.MonkeyPatch) -> _FakeCl:
    fake = _FakeCl()
    monkeypatch.setattr(ui, "cl", fake)
    return fake


async def _lines(text: str) -> AsyncIterator[str]:
    for line in text.split("\n"):
        yield line


def _sse(*frames: tuple[str, Any]) -> str:
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    )


@pytest.fixture
def patch_client(monkeypatch: pytest.MonkeyPatch):
    def install(handler: Any) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        monkeypatch.setattr(
            ui,
            "make_client",
            lambda: httpx.AsyncClient(
                transport=httpx.MockTransport(recording), base_url="http://test"
            ),
        )
        return requests

    return install


# --- status bar & tool cards ---------------------------------------------------


async def test_turn_status_creates_and_updates_the_progress_element(
    fake_cl: _FakeCl,
) -> None:
    status = ui.TurnStatus(mode="build")
    await status.send()

    assert status.element.name == "TurnStatus"
    assert status.message.elements == [status.element]
    assert status.props["status"] == "running"
    assert status.props["mode"] == "build"

    await status.update(status="running", tool="bash", toolsDone=2)
    assert status.props["tool"] == "bash"
    assert status.props["toolsDone"] == 2
    assert status.element.updates == 1
    assert json.loads(status.element.content) == status.props

    await status.update(status="done")
    assert status.props["status"] == "done"
    assert status.props["elapsed"] >= 0


async def test_tool_card_builds_specialised_props(fake_cl: _FakeCl) -> None:
    card = ui.ToolCard({"tool": "bash", "args": {"command": "cargo build"}})
    assert card.props["tool"] == "bash"
    assert card.props["summary"] == "cargo build"
    assert card.props["status"] == "running"
    assert card.element.name == "ToolCallCard"

    await card.update(
        output="Build finished", status="ok", durationMs=1234, fromCache=False
    )
    assert card.props["status"] == "ok"
    assert card.props["durationMs"] == 1234
    assert card.props["output"] == "Build finished"

    write_card = ui.ToolCard(
        {"tool": "write", "args": {"path": "Cargo.toml", "content": "[workspace]"}}
    )
    assert write_card.props["summary"] == "Cargo.toml"

    await write_card.close()
    assert write_card.props["status"] == "ok"
    assert write_card.props["output"] == "(no output — run ended)"


def test_final_status_maps_stop_reasons_and_pauses() -> None:
    assert ui._final_status({"status": "ok"}, None, "") == "done"
    assert (
        ui._final_status({"status": "ok", "stop_reason": "doom_loop"}, None, "")
        == "stopped"
    )
    assert ui._final_status({"status": "interrupted"}, None, "") == "paused"
    pending = ui.PendingInterrupt(tool="write")
    assert (
        ui._final_status({"status": "interrupted"}, pending, "") == "waiting_permission"
    )
    assert ui._final_status({}, None, "boom") == "error"


# --- thinking / progress SSE frames --------------------------------------------


class _FakeThinkingStep:
    def __init__(self) -> None:
        self.tokens: list[str] = []

    async def stream_token(self, text: str) -> None:
        self.tokens.append(text)


async def test_render_events_streams_thinking_and_updates_status(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    thinking = _FakeThinkingStep()
    started: list[dict[str, Any]] = []
    ended: list[dict[str, Any]] = []

    async def fake_thinking_step() -> _FakeThinkingStep:
        return thinking

    async def fake_start(data: dict[str, Any]) -> _FakeStep:
        started.append(data)
        return _FakeStep(name=str(data["tool"]))

    async def fake_end(steps: dict[str, Any], data: dict[str, Any]) -> None:
        ended.append(data)
        steps.pop(str(data.get("run_id")), None)

    async def fake_plan(step: Any, data: dict[str, Any]) -> Any:
        return step or _FakeStep(name="plan")

    monkeypatch.setattr(ui, "_thinking_step", fake_thinking_step)
    monkeypatch.setattr(ui, "_start_step", fake_start)
    monkeypatch.setattr(ui, "_end_step", fake_end)
    monkeypatch.setattr(ui, "_plan_step", fake_plan)

    status = ui.TurnStatus()
    reply = _FakeMessage()
    text = _sse(
        ("thinking", {"content": "Think", "label": "partial"}),
        ("thinking", {"content": " harder", "label": "partial"}),
        ("token", {"content": "Answer", "label": "partial"}),
        ("tool_start", {"run_id": "r1", "tool": "bash", "args": {"command": "ls"}}),
        (
            "tool_end",
            {
                "run_id": "r1",
                "tool": "bash",
                "output": "ok",
                "status": "ok",
                "duration_ms": 42,
                "label": "final",
            },
        ),
        (
            "plan",
            {
                "entries": [
                    {"content": "a", "status": "completed"},
                    {"content": "b", "status": "pending"},
                ],
                "label": "final",
            },
        ),
        (
            "done",
            {
                "status": "ok",
                "reply": "Answer",
                "stop_reason": "doom_loop",
                "label": "final",
            },
        ),
    )

    done, pending, error = await ui._render_events(
        reply,
        {},
        _lines(text),
        status=status,  # type: ignore[arg-type]
    )

    assert done["status"] == "ok"
    assert pending is None
    assert error == ""
    assert thinking.tokens == ["Think", " harder"]
    assert reply.tokens == ["Answer"]  # reasoning never leaks into the answer
    assert started[0]["tool"] == "bash"
    assert ended[0]["duration_ms"] == 42
    assert status.props["status"] == "stopped"
    assert status.props["stopReason"] == "doom_loop"
    assert status.props["toolsDone"] == 1
    assert status.props["planDone"] == 1
    assert status.props["planTotal"] == 2


class _FakeStep:
    def __init__(self, name: str = "tool") -> None:
        self.name = name
        self.output: Any = None
        self.updated = 0

    async def update(self) -> None:
        self.updated += 1


async def test_render_events_interrupt_shows_waiting_permission(
    fake_cl: _FakeCl,
) -> None:
    status = ui.TurnStatus()
    text = _sse(
        ("tool_start", {"run_id": "r1", "tool": "write", "args": {"path": "x"}}),
        (
            "interrupt",
            {
                "tool": "write",
                "args": {"path": "x"},
                "reason": "strict",
                "label": "final",
            },
        ),
        ("done", {"status": "interrupted", "label": "final"}),
    )

    _, pending, _ = await ui._render_events(
        _FakeMessage(),
        {},
        _lines(text),
        status=status,  # type: ignore[arg-type]
    )

    assert pending is not None and pending.tool == "write"
    assert status.props["status"] == "waiting_permission"
    assert status.props["tool"] == "write"
    assert status.props["toolsDone"] == 0  # interrupted before tool_end


# --- persistent permission prompt ---------------------------------------------


async def test_show_pending_prompt_reuses_message_and_dismiss_clears_buttons(
    fake_cl: _FakeCl,
) -> None:
    pending = ui.PendingInterrupt(
        tool="write", args={"path": "Cargo.toml"}, reason="strict"
    )

    first = await ui._show_pending_prompt(pending)
    assert "waiting for permission" in first.content
    assert "Cargo.toml" in first.content
    assert {a.name for a in first.actions} == set(ui._RESUME_DECISIONS)
    assert first.sent == 1

    second = await ui._show_pending_prompt(pending)
    assert second is first
    assert second.removed_actions == 1
    assert second.updated == 1

    await ui._dismiss_pending_prompt("✅ Approved")
    assert second.actions == []
    assert second.content == "✅ Approved"
    assert fake_cl.user_session.get("permission_prompt_msg") is None


async def test_load_history_reopens_the_permission_prompt(
    fake_cl: _FakeCl, patch_client
) -> None:
    patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "session_id": "sess-1",
                "messages": [{"role": "user", "content": "continue"}],
                "pending_interrupt": {
                    "tool": "write",
                    "args": {"path": "Cargo.toml"},
                    "reason": "strict",
                },
            },
        )
    )
    client = ui.make_client()

    found = await ui._load_history(client, "sess-1")  # type: ignore[arg-type]
    await client.aclose()

    assert found is True
    prompt = fake_cl.messages[-1]
    assert "waiting for permission" in prompt.content
    assert {a.name for a in prompt.actions} == set(ui._RESUME_DECISIONS)


async def test_persistent_permission_callback_resumes_the_run(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    fake_cl.user_session.set(
        "pending_interrupt",
        {"tool": "write", "args": {"path": "x"}, "reason": "strict"},
    )
    await ui._show_pending_prompt(ui.PendingInterrupt(tool="write"))
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            content=_sse(
                ("token", {"content": "done"}),
                ("done", {"status": "ok", "reply": "done"}),
            ).encode(),
        )
    )

    await ui.on_permission_approve(  # type: ignore[arg-type]
        SimpleNamespace(name="orya_approve", payload={"value": "approve"})
    )

    assert len(requests) == 1
    assert requests[0].url.path == "/sessions/sess-1/resume"
    assert json.loads(requests[0].content)["decision"] == "allow"
    assert fake_cl.user_session.get("pending_interrupt") is None
    assert fake_cl.user_session.get("permission_prompt_msg") is None
    assert fake_cl.messages[-1].tokens == ["done"]


# --- assets & config -----------------------------------------------------------


def test_custom_assets_and_css_are_wired() -> None:
    config = tomllib.loads((ROOT / ".chainlit" / "config.toml").read_text("utf-8"))
    assert config["UI"]["custom_css"] == "/public/stylesheet.css"
    assert ui.cl_config.ui.custom_css == "/public/stylesheet.css"
    for relative in (
        "public/stylesheet.css",
        "public/elements/TurnStatus.jsx",
        "public/elements/ToolCallCard.jsx",
        "public/elements/CompletionReport.jsx",
        "public/elements/AutoApproveToggle.jsx",
    ):
        assert (ROOT / relative).is_file()
    css = (ROOT / "public/stylesheet.css").read_text(encoding="utf-8")
    assert ".orya-auto-approve" in css
    assert "position: fixed" in css
