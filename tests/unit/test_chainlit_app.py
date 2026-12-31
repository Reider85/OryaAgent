"""Unit tests for M-15/M-24 — app.ui.chainlit_app (SSE client, no graph).

Chainlit no longer touches the graph: these tests cover the HTTP half of
the UI — the SSE parser, the event → ``cl.Message``/``cl.Step`` renderer,
the settings overrides shipped with every request and the handlers driven
against an ``httpx.MockTransport`` (no server, no Chainlit websocket, no
Postgres). The runtime they call lives in ``app.core.agent`` and is
covered by ``test_agent_runtime.py``.
"""

from __future__ import annotations

import json
import os
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.config import clear_settings_cache
from app.ui import chainlit_app as ui

# --- sandbox -----------------------------------------------------------------


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """No inherited env, no repo .env, temp config + settings files."""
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
    """Stand-in for ``cl.user_session`` (a plain dict of values)."""

    def __init__(self) -> None:
        self.data: dict[str, Any] = {}

    def set(self, key: str, value: Any) -> None:
        self.data[key] = value

    def get(self, key: str, default: Any = None) -> Any:
        return self.data.get(key, default)


class _FakeElement:
    """Minimal stand-in for ``cl.CustomElement`` (in-place updates by id)."""

    def __init__(self, name: str = "", props: dict | None = None, **_: Any) -> None:
        self.name = name
        self.props = dict(props or {})
        self.content = json.dumps(self.props)
        self.id = str(id(self))
        self.updates = 0
        self.removed = 0

    async def update(self) -> None:
        self.updates += 1

    async def remove(self) -> None:
        self.removed += 1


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
        # Mirrors chainlit: drops the sent buttons client-side, keeps
        # ``self.actions`` (the caller replaces the list right after).
        self.removed_actions += 1


class _FakeCl:
    """Minimal Chainlit namespace: messages, session store, panels."""

    def __init__(self) -> None:
        self.user_session = _SessionStore()
        self.messages: list[_FakeMessage] = []
        self.panels: list[Any] = []

    def Message(self, content: str = "", **kwargs: Any) -> _FakeMessage:  # noqa: N802
        message = _FakeMessage(content, actions=kwargs.get("actions"))
        message.elements = kwargs.get("elements") or []
        self.messages.append(message)
        return message

    def CustomElement(self, **kwargs: Any) -> _FakeElement:  # noqa: N802
        return _FakeElement(**kwargs)

    def ChatSettings(self, inputs: Any = None, **_: Any) -> Any:  # noqa: N802
        panel = SimpleNamespace(inputs=inputs or [], elements=inputs or [])

        async def _send() -> None:
            self.panels.append(panel)

        panel.send = _send
        return panel

    def Action(self, **kwargs: Any) -> Any:  # noqa: N802
        return SimpleNamespace(**kwargs)

    def Step(self, **kwargs: Any) -> Any:  # noqa: N802
        raise AssertionError("cl.Step must not be reached in unit tests")


@pytest.fixture
def fake_cl(monkeypatch: pytest.MonkeyPatch) -> _FakeCl:
    fake = _FakeCl()
    monkeypatch.setattr(ui, "cl", fake)
    return fake


# --- SSE parser ---------------------------------------------------------------


async def _lines(text: str) -> AsyncIterator[str]:
    for line in text.split("\n"):
        yield line


async def _collect(text: str) -> list[tuple[str, Any]]:
    return [frame async for frame in ui.iter_sse(_lines(text))]


def _sse(*frames: tuple[str, Any]) -> str:
    return "".join(
        f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        for event, data in frames
    )


async def test_iter_sse_parses_frames_in_order() -> None:
    text = _sse(
        ("token", {"content": "Hel"}),
        ("token", {"content": "lo"}),
        ("done", {"status": "ok"}),
    )

    frames = await _collect(text)

    assert [kind for kind, _ in frames] == ["token", "token", "done"]
    assert frames[0][1] == {"content": "Hel"}
    assert frames[2][1] == {"status": "ok"}


async def test_iter_sse_handles_comments_multiline_and_no_space() -> None:
    text = (
        ": keep-alive\n"
        "\n"
        "event: token\n"
        'data:{"content": "a\\nb"}\n'
        "\n"
        "event: done\n"
        'data: {"status":\n'
        'data: "ok"}\n'
        "\n"
    )

    frames = await _collect(text)

    assert frames == [
        ("token", {"content": "a\nb"}),
        ("done", {"status": "ok"}),
    ]


async def test_iter_sse_defaults_to_message_and_keeps_raw_text() -> None:
    text = "data: plain text\n\n"

    assert await _collect(text) == [("message", "plain text")]


async def test_iter_sse_yields_the_last_frame_without_trailing_blank_line() -> None:
    text = 'event: done\ndata: {"status": "ok"}'

    assert await _collect(text) == [("done", {"status": "ok"})]


async def test_iter_sse_ignores_field_lines_without_a_colon() -> None:
    text = "garbage\nevent: done\ndata: {}\n\n"

    assert await _collect(text) == [("done", {})]


# --- settings payload ----------------------------------------------------------


def test_settings_payload_ships_panel_overrides() -> None:
    settings = ui.UISettings(
        model="gpt-4o",
        provider="openai",
        permission_mode="permissive",
        allow_list=["read /tmp/*", "write *.py"],
        working_dir="C:/projects/OryaAgent",
        auto_approve=True,
    )

    payload = ui.settings_payload(settings)

    # working_dir is deliberately excluded: the session row is the source
    # of truth, so a stale UI default cannot hijack the open project.
    assert payload == {
        "model": "gpt-4o",
        "provider": "openai",
        "permission_mode": "permissive",
        "allow_list": ["read /tmp/*", "write *.py"],
        "auto_approve": True,
    }


def test_settings_payload_defaults_provider_to_auto() -> None:
    payload = ui.settings_payload(ui.UISettings())

    assert payload["provider"] is None


def test_api_url_reads_the_config(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ui.api_url() == "http://127.0.0.1:8000"
    monkeypatch.setenv("ORYA_API_URL", "http://api.internal:9000/")
    clear_settings_cache()
    # trailing slash is stripped so paths join cleanly
    assert ui.api_url() == "http://api.internal:9000"


# --- rendering ------------------------------------------------------------------


class _FakeReply:
    def __init__(self) -> None:
        self.tokens: list[str] = []
        self.content = ""

    async def stream_token(self, content: str) -> None:
        self.tokens.append(content)
        self.content += content


class _FakeStep:
    def __init__(self, name: str = "tool") -> None:
        self.name = name
        self.type = "tool"
        self.input: Any = None
        self.output: Any = None
        self.updated = 0

    async def update(self) -> None:
        self.updated += 1


async def test_render_events_streams_tokens_and_manages_steps(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    created: list[_FakeStep] = []

    async def fake_start(data: dict[str, Any]) -> _FakeStep:
        step = _FakeStep(name=str(data.get("tool")))
        created.append(step)
        return step

    async def fake_end(steps: dict[str, Any], data: dict[str, Any]) -> None:
        step = steps.pop(str(data.get("run_id")), None)
        assert step is not None
        step.output = data.get("output")

    monkeypatch.setattr(ui, "_start_step", fake_start)
    monkeypatch.setattr(ui, "_end_step", fake_end)

    text = _sse(
        ("token", {"content": "Let me "}),
        ("tool_start", {"run_id": "r1", "tool": "bash", "args": {"command": "ls"}}),
        ("tool_end", {"run_id": "r1", "tool": "bash", "output": "ok"}),
        ("token", {"content": "check."}),
        ("done", {"status": "ok", "reply": "Let me check.", "tool_steps": []}),
    )
    reply = _FakeReply()
    steps: dict[str, Any] = {}

    done, pending, error = await ui._render_events(reply, steps, _lines(text))

    assert reply.tokens == ["Let me ", "check."]
    assert [s.name for s in created] == ["bash"]
    assert steps == {}
    assert done["status"] == "ok"
    assert pending is None
    assert error == ""


async def test_render_events_renders_plan_frames(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    outputs: list[str] = []
    holder: dict[str, Any] = {}

    async def fake_plan(step: Any, data: dict[str, Any]) -> Any:
        if step is None:
            step = _FakeStep(name="plan")
            holder["step"] = step
        step.output = "\n".join(str(e.get("content")) for e in data["entries"])
        outputs.append(str(step.output))
        return step

    monkeypatch.setattr(ui, "_plan_step", fake_plan)
    text = _sse(
        (
            "plan",
            {
                "entries": [
                    {"content": "step one", "status": "in_progress", "priority": "high"}
                ],
                "label": "final",
            },
        ),
        (
            "plan",
            {
                "entries": [
                    {"content": "step one", "status": "completed", "priority": "high"},
                    {"content": "step two", "status": "pending", "priority": "medium"},
                ],
                "label": "final",
            },
        ),
        ("done", {"status": "ok", "reply": "ok"}),
    )
    done, _, error = await ui._render_events(_FakeReply(), {}, _lines(text))
    assert done["status"] == "ok"
    assert error == ""
    assert outputs == [
        "step one",
        "step one\nstep two",
    ]
    assert holder["step"].updated == 0  # fake_plan tracks outputs, not .update()


async def test_tool_progress_renders_incremental_step_bar(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    step = _FakeStep(name="reindex_codebase")
    rendered: list[str] = []

    async def track_update() -> None:
        rendered.append(str(step.output))
        step.updated += 1

    step.update = track_update

    async def fake_start(data: dict[str, Any]) -> _FakeStep:
        return step

    monkeypatch.setattr(ui, "_start_step", fake_start)
    text = _sse(
        (
            "tool_start",
            {"run_id": "r1", "tool": "reindex_codebase", "args": {}},
        ),
        (
            "tool_progress",
            {
                "tool": "reindex_codebase",
                "message": "Indexed 5/10 files",
                "progress": 0.5,
                "partial": True,
                "label": "partial",
            },
        ),
        (
            "tool_progress",
            {
                "tool": "reindex_codebase",
                "message": "Done. Indexed 10/10 files",
                "progress": 1.0,
                "partial": False,
                "label": "final",
            },
        ),
        ("done", {"status": "ok", "reply": "ok"}),
    )
    steps: dict[str, Any] = {"r1": step}

    done, _, error = await ui._render_events(_FakeReply(), steps, _lines(text))

    assert done["status"] == "ok"
    assert error == ""
    assert rendered == [
        "[#####.....] 50% Indexed 5/10 files (partial)",
        "[##########] 100% Done. Indexed 10/10 files (final)",
    ]


async def test_progress_step_uses_p17_label_without_partial_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P-17: the explicit ``label`` alone drives the partial/final marker."""
    step = _FakeStep(name="reindex_codebase")

    async def fake_start(data: dict[str, Any]) -> _FakeStep:
        return step

    monkeypatch.setattr(ui, "_start_step", fake_start)
    await ui._progress_step(
        {"r1": step},
        {
            "tool": "reindex_codebase",
            "message": "Done",
            "progress": 1.0,
            "label": "final",
        },
    )
    assert step.output == "[##########] 100% Done (final)"


async def test_render_events_falls_back_to_done_reply() -> None:
    text = _sse(("done", {"status": "ok", "reply": "no tokens"}))
    reply = _FakeReply()

    done, _, error = await ui._render_events(reply, {}, _lines(text))

    assert reply.tokens == ["no tokens"]
    assert done["status"] == "ok"
    assert error == ""


async def test_render_events_captures_the_interrupt_frame() -> None:
    text = _sse(
        (
            "interrupt",
            {"tool": "bash", "args": {"command": "rm x"}, "reason": "strict"},
        ),
        ("done", {"status": "interrupted", "reply": "", "tool_steps": []}),
    )
    reply = _FakeReply()

    done, pending, error = await ui._render_events(reply, {}, _lines(text))

    assert done["status"] == "interrupted"
    assert pending is not None
    assert pending.tool == "bash"
    assert pending.args == {"command": "rm x"}
    assert pending.reason == "strict"
    assert error == ""


async def test_render_events_takes_pending_from_done_when_interrupt_is_missing() -> (
    None
):
    text = _sse(
        ("done", {"status": "interrupted", "reply": "", "pending_interrupt": None})
    )
    reply = _FakeReply()

    _, pending, error = await ui._render_events(reply, {}, _lines(text))

    # unreadable payload: the handler shows the hint instead of asking
    assert pending is None
    assert error == ""


async def test_render_events_reports_error_frames() -> None:
    text = _sse(("error", {"detail": "boom"}))
    reply = _FakeReply()

    done, _, error = await ui._render_events(reply, {}, _lines(text))

    assert done == {}
    assert error == "boom"


async def test_render_events_flags_a_missing_done() -> None:
    text = _sse(("token", {"content": "half"}))
    reply = _FakeReply()

    done, _, error = await ui._render_events(reply, {}, _lines(text))

    assert done == {}
    assert "without a done event" in error


async def test_end_step_marks_cache_hits() -> None:
    """M-21 AC: a ``tool_end`` with ``from_cache`` tags the step card."""
    step = _FakeStep(name="read")
    steps = {"r1": step}

    await ui._end_step(
        steps,
        {"run_id": "r1", "tool": "read", "output": "cached body", "from_cache": True},
    )

    assert steps == {}
    assert step.name == "read (cached)"
    assert step.output == "cached body"
    assert step.updated == 1


def test_pending_from_requires_a_tool_name() -> None:
    assert ui._pending_from({"tool": ""}) is None
    assert ui._pending_from(None) is None
    assert ui._pending_from("nope") is None
    pending = ui._pending_from({"tool": "edit", "args": {"path": "x"}})
    assert pending is not None and pending.tool == "edit"


# --- handlers over httpx.MockTransport ------------------------------------------


def _transport(handler: Any) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def _client_for(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=_transport(handler), base_url="http://test")


@pytest.fixture
def patch_client(monkeypatch: pytest.MonkeyPatch):
    """Replace the UI's client factory; feed a MockTransport handler."""

    def install(handler: Any) -> list[httpx.Request]:
        requests: list[httpx.Request] = []

        def recording(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return handler(request)

        def factory() -> httpx.AsyncClient:
            return httpx.AsyncClient(
                transport=_transport(recording), base_url="http://test"
            )

        monkeypatch.setattr(ui, "make_client", factory)
        return requests

    return install


def _patch_panels(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    calls: list[Any] = []

    async def sidebar() -> None:
        calls.append("sidebar")

    async def panel(settings: Any, **kwargs: Any) -> None:
        calls.append(("panel", settings, kwargs))

    monkeypatch.setattr(ui, "_show_sidebar", sidebar)
    monkeypatch.setattr(ui, "_show_settings_panel", panel)
    return calls


def test_handlers_registered() -> None:
    assert callable(ui.on_chat_start)
    assert callable(ui.on_message)
    assert callable(ui.on_settings_update)
    assert callable(ui.on_new_session)
    assert callable(ui.on_switch_session)
    assert callable(ui.on_open_project)
    assert callable(ui.on_open_project_nav)
    assert callable(ui.on_open_project_open)
    assert callable(ui.on_open_project_cancel)


async def test_on_chat_start_creates_session_via_api(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    calls = _patch_panels(monkeypatch)
    patch_client(
        lambda request: httpx.Response(
            200, json={"session_id": "sess-1", "status": "active"}
        )
    )

    await ui.on_chat_start()

    assert fake_cl.user_session.get("thread_id") == "sess-1"
    assert calls == ["sidebar", ("panel", ui.UISettings.default(), {})]
    # The pinned Auto Approve switch is sent once at chat start.
    assert len(fake_cl.messages) == 1
    assert fake_cl.messages[0].elements[0].name == "AutoApproveToggle"
    assert fake_cl.messages[0].elements[0].props == {"enabled": False}


async def test_on_chat_start_warns_when_the_database_is_down(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    _patch_panels(monkeypatch)
    patch_client(lambda request: httpx.Response(503, json={"detail": "down"}))

    await ui.on_chat_start()

    thread_id = fake_cl.user_session.get("thread_id")
    assert thread_id and len(thread_id.split("-")) == 5  # local uuid fallback
    assert "PostgreSQL is unavailable" in fake_cl.messages[0].content


async def test_on_chat_start_fails_closed_without_the_api(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_chat_start()

    assert fake_cl.user_session.get("thread_id") is None
    assert "FastAPI server unreachable" in fake_cl.messages[0].content
    assert "make dev" in fake_cl.messages[0].content


async def test_on_message_streams_a_turn_over_sse(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            content=_sse(
                ("token", {"content": "Hel"}),
                ("tool_start", {"run_id": "r1", "tool": "read", "args": {"path": "a"}}),
                (
                    "tool_end",
                    {
                        "run_id": "r1",
                        "tool": "read",
                        "output": "body",
                        "from_cache": True,
                    },
                ),
                ("token", {"content": "lo"}),
                (
                    "done",
                    {
                        "status": "ok",
                        "reply": "Hello",
                        "tool_steps": [],
                        "pending_interrupt": None,
                        "degraded": True,
                    },
                ),
            ).encode(),
        )
    )
    started: list[dict[str, Any]] = []
    ended: list[dict[str, Any]] = []

    async def fake_start(data: dict[str, Any]) -> _FakeStep:
        started.append(data)
        return _FakeStep(name=str(data.get("tool")))

    async def fake_end(steps: dict[str, Any], data: dict[str, Any]) -> None:
        steps.pop(str(data.get("run_id")), None)
        ended.append(data)

    monkeypatch.setattr(ui, "_start_step", fake_start)
    monkeypatch.setattr(ui, "_end_step", fake_end)

    await ui.on_message(ui.cl.Message(content="hello"))  # type: ignore[arg-type]

    assert len(requests) == 1
    request = requests[0]
    assert request.url.path == "/sessions/sess-1/messages"
    assert b"stream=true" in request.url.query
    body = json.loads(request.content)
    assert body["content"] == "hello"
    assert {"model", "permission_mode", "allow_list"} <= set(body)
    assert "working_dir" not in body  # session row owns the project

    assert started and started[0]["tool"] == "read"
    assert ended and ended[0]["from_cache"] is True
    # The degraded warning is sent *after* the stream, so it lands in the
    # session after the reply — assert on the message that got the tokens.
    final = next(m for m in fake_cl.messages if m.tokens)
    assert final.tokens == ["Hel", "lo"]
    assert final.sent == 1
    warning = next(m for m in fake_cl.messages if "degraded mode" in m.content)
    assert warning.sent == 1


async def test_on_message_asks_and_resumes_on_interrupt(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    interrupted = _sse(
        ("token", {"content": "Running "}),
        (
            "interrupt",
            {"tool": "bash", "args": {"command": "rm x"}, "reason": "strict"},
        ),
        (
            "done",
            {"status": "interrupted", "reply": "Running ", "pending_interrupt": None},
        ),
    )
    resumed = _sse(
        ("token", {"content": "done"}),
        ("done", {"status": "ok", "reply": "done", "pending_interrupt": None}),
    )
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            content=interrupted.encode()
            if request.url.path.endswith("/messages")
            else resumed.encode(),
        )
    )

    answers: list[str] = []

    async def fake_ask(pending, **kwargs):
        answers.append(pending.tool)
        return "approve"

    monkeypatch.setattr(ui, "ask_permission", fake_ask)
    monkeypatch.setattr(ui, "_start_step", _no_step)
    monkeypatch.setattr(ui, "_end_step", _no_step_end)

    await ui.on_message(ui.cl.Message(content="rm x"))  # type: ignore[arg-type]

    assert answers == ["bash"]
    assert len(requests) == 2
    resume = requests[1]
    assert resume.url.path == "/sessions/sess-1/resume"
    assert b"stream=true" in resume.url.query
    resume_body = json.loads(resume.content)
    assert resume_body["decision"] == "allow"
    assert "working_dir" not in resume_body
    # both passes rendered into the same reply
    final = fake_cl.messages[-1]
    assert final.tokens == ["Running ", "done"]


async def test_on_message_timeout_keeps_run_paused(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    interrupted = _sse(
        (
            "interrupt",
            {"tool": "bash", "args": {"command": "rm x"}, "reason": "strict"},
        ),
        (
            "done",
            {"status": "interrupted", "reply": "", "pending_interrupt": None},
        ),
    )
    requests = patch_client(
        lambda request: httpx.Response(200, content=interrupted.encode())
    )

    async def fake_ask(pending, **kwargs):
        return ui.TIMEOUT

    monkeypatch.setattr(ui, "ask_permission", fake_ask)
    monkeypatch.setattr(ui, "_start_step", _no_step)
    monkeypatch.setattr(ui, "_end_step", _no_step_end)

    await ui.on_message(ui.cl.Message(content="rm x"))  # type: ignore[arg-type]

    assert len(requests) == 1  # no /resume: a timeout must not send "deny"
    assert fake_cl.user_session.get("pending_interrupt")["tool"] == "bash"
    assert any("paused" in m.content.lower() for m in fake_cl.messages)


async def test_on_message_reopens_a_stored_permission_pause(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    fake_cl.user_session.set(
        "pending_interrupt",
        {"tool": "bash", "args": {"command": "rm x"}, "reason": "strict"},
    )
    resumed = _sse(
        ("token", {"content": "done"}),
        ("done", {"status": "ok", "reply": "done", "pending_interrupt": None}),
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200,
                json={
                    "session_id": "sess-1",
                    "messages": [],
                    "pending_interrupt": {
                        "tool": "bash",
                        "args": {"command": "rm x"},
                        "reason": "strict",
                    },
                },
            )
        return httpx.Response(200, content=resumed.encode())

    requests = patch_client(handler)

    async def fake_ask(pending, **kwargs):
        return "approve"

    monkeypatch.setattr(ui, "ask_permission", fake_ask)
    monkeypatch.setattr(ui, "_start_step", _no_step)
    monkeypatch.setattr(ui, "_end_step", _no_step_end)

    await ui.on_message(ui.cl.Message(content="continue"))  # type: ignore[arg-type]

    paths = [r.url.path for r in requests]
    assert "/sessions/sess-1/messages" not in paths
    assert paths[-1] == "/sessions/sess-1/resume"
    assert json.loads(requests[-1].content)["decision"] == "allow"
    assert fake_cl.user_session.get("pending_interrupt") is None


async def _no_step(data: dict[str, Any]) -> _FakeStep:
    return _FakeStep(name=str(data.get("tool")))


async def _no_step_end(steps: dict[str, Any], data: dict[str, Any]) -> None:
    steps.pop(str(data.get("run_id")), None)


async def test_on_message_shows_the_hint_when_the_payload_is_unreadable(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    patch_client(
        lambda request: httpx.Response(
            200,
            content=_sse(
                (
                    "done",
                    {"status": "interrupted", "reply": "", "pending_interrupt": None},
                )
            ).encode(),
        )
    )

    await ui.on_message(ui.cl.Message(content="go"))  # type: ignore[arg-type]

    assert any("permission gate" in m.content for m in fake_cl.messages)


async def test_on_message_reports_server_errors(fake_cl: _FakeCl, patch_client) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    patch_client(lambda request: httpx.Response(500, json={"detail": "boom"}))

    await ui.on_message(ui.cl.Message(content="go"))  # type: ignore[arg-type]

    assert fake_cl.messages[-1].content.startswith("Run failed: 500")


async def test_on_message_reports_an_unreachable_api(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_message(ui.cl.Message(content="go"))  # type: ignore[arg-type]

    assert "FastAPI server unreachable" in fake_cl.messages[-1].content


async def test_on_message_without_a_session_explains(
    fake_cl: _FakeCl, patch_client
) -> None:
    requests = patch_client(lambda request: httpx.Response(200, json={}))

    await ui.on_message(ui.cl.Message(content="go"))  # type: ignore[arg-type]

    assert requests == []
    assert "No active session" in fake_cl.messages[-1].content


async def test_on_message_ignores_blank_input(fake_cl: _FakeCl, patch_client) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(lambda request: httpx.Response(200, json={}))

    await ui.on_message(ui.cl.Message(content="   "))  # type: ignore[arg-type]

    assert requests == []
    # only the (empty) input message exists ? no reply was even created
    assert len(fake_cl.messages) == 1


# --- /learn slash-command (M-26) ----------------------------------------------


def test_learn_args_parses_name_and_quoted_description() -> None:
    assert ui._learn_args('/learn refactor_extract "Refactor: extract function"') == {
        "pattern_name": "refactor_extract",
        "description": "Refactor: extract function",
    }
    assert ui._learn_args("/learn") == {}
    assert ui._learn_args("/learn remember_rg") == {"pattern_name": "remember_rg"}
    # unbalanced quotes fall back to a plain split instead of raising
    assert ui._learn_args('/learn "oops') == {"pattern_name": '"oops'}


async def test_on_message_learn_captures_and_reports(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "status": "ok",
                "learned_id": "learn_001",
                "file": "LEARNED.md",
                "compacted": False,
                "line_count": 4,
            },
        )
    )

    await ui.on_message(
        ui.cl.Message(  # type: ignore[arg-type]
            content='/learn refactor_extract "Refactor: extract function"'
        )
    )

    assert len(requests) == 1  # a memory write, never a chat turn
    assert requests[0].url.path == "/sessions/sess-1/learn"
    assert json.loads(requests[0].content) == {
        "pattern_name": "refactor_extract",
        "description": "Refactor: extract function",
    }
    assert (
        fake_cl.messages[-1].content
        == "✅ Learned: `learn_001` → LEARNED.md (compacted: false)"
    )


async def test_on_message_learn_without_args_sends_an_empty_body(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "learned_id": "learn_001",
                "file": "LEARNED.md",
                "compacted": True,
                "line_count": 9,
            },
        )
    )

    await ui.on_message(ui.cl.Message(content="/learn"))  # type: ignore[arg-type]

    assert len(requests) == 1
    assert json.loads(requests[0].content) == {}
    assert "(compacted: true)" in fake_cl.messages[-1].content


async def test_on_message_learn_shows_the_400_detail(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            400, json={"detail": "No successful tool-call sequence to learn"}
        )
    )

    await ui.on_message(ui.cl.Message(content="/learn"))  # type: ignore[arg-type]

    assert len(requests) == 1
    assert fake_cl.messages[-1].content.startswith("/learn failed:")
    assert "No successful tool-call sequence to learn" in (fake_cl.messages[-1].content)


async def test_on_message_learn_reports_an_unreachable_api(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_message(ui.cl.Message(content="/learn"))  # type: ignore[arg-type]

    assert "FastAPI server unreachable" in fake_cl.messages[-1].content


async def test_on_message_learn_without_a_session_explains(
    fake_cl: _FakeCl, patch_client
) -> None:
    requests = patch_client(lambda request: httpx.Response(200, json={}))

    await ui.on_message(ui.cl.Message(content="/learn"))  # type: ignore[arg-type]

    assert requests == []
    assert "No active session" in fake_cl.messages[-1].content


# --- /memory slash-commands (M-27) ----------------------------------------------


def test_memory_action_classifies_every_spelling() -> None:
    assert ui._memory_action("/memory") == "cat"
    assert ui._memory_action("/memory cat") == "cat"
    assert ui._memory_action("/memory show") == "cat"
    assert ui._memory_action("/memory stats") == "stats"
    assert ui._memory_action("/memory compact") == "compact"
    assert ui._memory_action("/memory/stats") == "stats"
    assert ui._memory_action("/memory/compact") == "compact"
    assert ui._memory_action("/memory list") == "help"
    # not a memory command — the text still reaches the model
    assert ui._memory_action("/learn") is None
    assert ui._memory_action("what is /memory?") is None
    assert ui._memory_action("/memoryless chatter") is None


async def test_on_message_memory_stats_renders_the_table(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "files": [
                    {
                        "name": "LEARNED.md",
                        "size_bytes": 120,
                        "entries_count": 2,
                        "line_count": 5,
                        "token_count": 30,
                        "last_write_ts": "2026-10-26T10:00:00Z",
                        "max_bytes": 4096,
                        "over_limit": False,
                    }
                ],
                "total_size_bytes": 120,
                "line_counts": {"LEARNED.md": 5},
                "token_counts": {"LEARNED.md": 30},
                "last_compacted": None,
            },
        )
    )

    await ui.on_message(ui.cl.Message(content="/memory stats"))  # type: ignore[arg-type]

    assert len(requests) == 1  # a read, never a chat turn
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/sessions/sess-1/memory/stats"
    body = fake_cl.messages[-1].content
    assert "| `LEARNED.md` | 120 B | 2 | 5 | 30 |" in body
    assert "last compacted: never" in body


async def test_on_message_memory_compact_posts_and_reports(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "status": "ok",
                "results": [
                    {
                        "file": "LEARNED.md",
                        "changed": True,
                        "before_bytes": 5120,
                        "after_bytes": 3840,
                        "kept": 9,
                        "archived": 3,
                        "archive_path": "/tmp/archive/LEARNED_20261026.md",
                        "over_limit": False,
                    },
                    {
                        "file": "FACTS.md",
                        "changed": False,
                        "before_bytes": 200,
                        "after_bytes": 200,
                        "kept": 4,
                        "archived": 0,
                        "archive_path": None,
                        "over_limit": False,
                    },
                ],
                "total_archived": 3,
            },
        )
    )

    await ui.on_message(ui.cl.Message(content="/memory compact"))  # type: ignore[arg-type]

    assert len(requests) == 1
    assert requests[0].method == "POST"
    assert requests[0].url.path == "/sessions/sess-1/memory/compact"
    body = fake_cl.messages[-1].content
    assert "✅ Compacted 3 entries:" in body
    assert "`LEARNED.md`: 5120 → 3840 B (kept 9, archived 3)" in body
    assert "nothing to archive (4 kept)" in body


async def test_on_message_memory_cat_renders_the_markdown(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "files": {"LEARNED.md": "- [learned] id=learn_001"},
                "markdown": "# Long-term Memory\n\n## LEARNED.md\n- [learned]",
            },
        )
    )

    await ui.on_message(ui.cl.Message(content="/memory"))  # type: ignore[arg-type]

    assert requests[0].url.path == "/sessions/sess-1/memory"
    assert fake_cl.messages[-1].content.startswith("# Long-term Memory")


async def test_on_message_memory_unknown_subcommand_shows_the_usage(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(lambda request: httpx.Response(200, json={}))

    await ui.on_message(ui.cl.Message(content="/memory list"))  # type: ignore[arg-type]

    assert requests == [], "an unknown subcommand never reaches the API"
    assert fake_cl.messages[-1].content.startswith("Usage:")


async def test_on_message_memory_reports_an_unreachable_api(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_message(ui.cl.Message(content="/memory stats"))  # type: ignore[arg-type]

    assert "FastAPI server unreachable" in fake_cl.messages[-1].content


# --- settings / sidebar ----------------------------------------------------------


async def test_on_settings_update_persists_the_panel(
    fake_cl: _FakeCl, tmp_path: Path
) -> None:
    await ui.on_settings_update(
        {
            "Model": "gpt-4o",
            "Permission Mode": "permissive",
            "Allow List": "read /tmp/*\n\nwrite *.py",
            "Working directory": str(tmp_path / "project"),
        }
    )

    saved = json.loads((tmp_path / "settings.json").read_text(encoding="utf-8"))
    assert saved == {
        "model": "gpt-4o",
        "provider": None,
        "permission_mode": "permissive",
        "allow_list": ["read /tmp/*", "write *.py"],
        "working_dir": str(tmp_path / "project"),
        "auto_approve": False,
    }
    assert "apply from the next message" in fake_cl.messages[-1].content
    assert str(tmp_path / "project") in fake_cl.messages[-1].content


async def test_on_settings_update_blank_working_dir_clears_it(
    fake_cl: _FakeCl, tmp_path: Path
) -> None:
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(
        json.dumps({"working_dir": str(tmp_path)}), encoding="utf-8"
    )

    await ui.on_settings_update({"Working directory": "   "})

    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved["working_dir"] is None


async def test_show_settings_panel_uses_real_input_widgets(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Chainlit 2.x renders InputWidget instances only (dicts were dropped)."""
    from chainlit.input_widget import Select, Switch, TextInput

    monkeypatch.setattr(ui, "provider_choices", lambda: ["Auto", "glm", "openai"])
    monkeypatch.setattr(
        ui,
        "model_choices",
        lambda provider=None: (
            ["glm-4.5-flash"] if provider == "glm" else ["glm-4.5-flash", "gpt-4o"]
        ),
    )

    await ui._show_settings_panel(
        ui.UISettings(
            model="gpt-4o",
            provider="openai",
            working_dir="C:/projects/OryaAgent",
        )
    )

    panel = fake_cl.panels[-1]
    widgets = panel.inputs
    by_id = {widget.id: widget for widget in widgets}
    assert set(by_id) == {
        "Provider",
        "Model",
        "Permission Mode",
        "Auto Approve",
        "Agent Mode",
        "Allow List",
        "Working directory",
        "Slash Commands",
    }
    assert isinstance(by_id["Auto Approve"], Switch)
    assert by_id["Auto Approve"].initial is False
    assert isinstance(by_id["Provider"], Select)
    assert by_id["Provider"].values == ["Auto", "glm", "openai"]
    assert by_id["Provider"].initial == "openai"
    # the model combobox only lists the selected provider's models
    assert isinstance(by_id["Model"], Select)
    assert by_id["Model"].values == ["glm-4.5-flash", "gpt-4o"]
    assert by_id["Model"].initial == "gpt-4o"
    assert isinstance(by_id["Agent Mode"], Select)
    assert by_id["Agent Mode"].values == ["build", "plan", "architect"]
    assert by_id["Agent Mode"].initial == "build"
    assert "read-only" in by_id["Agent Mode"].label.lower()
    assert "read-only" in (by_id["Agent Mode"].description or "").lower()
    assert isinstance(by_id["Working directory"], TextInput)
    assert by_id["Working directory"].initial == "C:/projects/OryaAgent"


async def test_show_settings_panel_auto_provider_lists_all_models(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """«Auto» (provider=None) shows every tool-capable model, no pin."""
    monkeypatch.setattr(ui, "provider_choices", lambda: ["Auto", "openai"])
    monkeypatch.setattr(
        ui,
        "model_choices",
        lambda provider=None: ["glm-4.5-flash", "gpt-4o"],
    )

    await ui._show_settings_panel(ui.UISettings(provider=None, model=None))

    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    assert by_id["Provider"].initial == "Auto"
    assert by_id["Model"].values == ["glm-4.5-flash", "gpt-4o"]
    # no pinned model → nothing preselected (config default applies)
    assert by_id["Model"].initial is None


async def test_on_settings_update_provider_change_resends_panel(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Changing the provider re-sends the panel with the model re-filtered."""
    monkeypatch.setattr(ui, "provider_choices", lambda: ["Auto", "deepseek", "openai"])
    monkeypatch.setattr(
        ui,
        "model_choices",
        lambda provider=None: {
            None: ["glm-4.5-flash", "gpt-4o"],
            "deepseek": ["deepseek-chat", "deepseek-reasoner"],
            "openai": ["gpt-4o"],
        }[provider],
    )

    await ui.on_settings_update(
        {
            "Provider": "deepseek",
            "Model": "gpt-4o",  # stale: belongs to the previous provider
            "Permission Mode": "strict",
            "Allow List": "",
            "Working directory": "",
        }
    )

    saved = ui.load_settings()
    assert saved.provider == "deepseek"
    # the incompatible model was reset to the provider's first valid choice
    assert saved.model == "deepseek-chat"

    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    assert by_id["Provider"].initial == "deepseek"
    assert by_id["Model"].values == ["deepseek-chat", "deepseek-reasoner"]
    assert by_id["Model"].initial == "deepseek-chat"
    assert "model list was refreshed" in fake_cl.messages[-1].content


async def test_on_settings_update_provider_auto_clears_pin(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switching back to «Auto» unpins the provider and restores all models."""
    settings_file = Path(os.environ["ORYA_UI_SETTINGS_PATH"])
    settings_file.write_text(
        json.dumps({"model": "gpt-4o", "provider": "openai"}), encoding="utf-8"
    )
    monkeypatch.setattr(ui, "provider_choices", lambda: ["Auto", "openai"])
    monkeypatch.setattr(
        ui,
        "model_choices",
        lambda provider=None: ["gpt-4o"] if provider else ["glm-4.5-flash", "gpt-4o"],
    )

    await ui.on_settings_update(
        {"Provider": "Auto", "Model": "gpt-4o", "Permission Mode": "strict"}
    )

    saved = json.loads(settings_file.read_text(encoding="utf-8"))
    assert saved["provider"] is None
    assert saved["model"] == "gpt-4o"

    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    assert by_id["Provider"].initial == "Auto"
    assert by_id["Model"].values == ["glm-4.5-flash", "gpt-4o"]


# --- on_settings_edit: live dependent Model combobox ---------------------------


def _patch_registry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Three-provider registry: Auto lists everything, providers filter."""
    monkeypatch.setattr(
        ui, "provider_choices", lambda: ["Auto", "deepseek", "openai", "zai"]
    )
    monkeypatch.setattr(
        ui,
        "model_choices",
        lambda provider=None: {
            None: ["deepseek-chat", "gpt-4o", "glm-4.5-flash"],
            "deepseek": ["deepseek-chat", "deepseek-coder"],
            "openai": ["gpt-4o"],
            "zai": ["glm-4.5-flash"],
        }[provider],
    )


async def test_on_settings_edit_provider_change_resends_panel_without_saving(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider change in the open dialog re-filters the Model combobox.

    The refresh is transient: the user may still press Cancel, so the
    settings file must stay untouched.
    """
    _patch_registry(monkeypatch)
    await ui._show_settings_panel(ui.UISettings(provider="zai", model="glm-4.5-flash"))
    panels_before = len(fake_cl.panels)
    settings_file = Path(os.environ["ORYA_UI_SETTINGS_PATH"])

    await ui.on_settings_edit(
        {
            "Provider": "deepseek",
            "Model": "glm-4.5-flash",  # stale: still the zai model
            "Permission Mode": "strict",
            "Allow List": "",
            "Working directory": "",
        }
    )

    assert len(fake_cl.panels) == panels_before + 1
    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    assert by_id["Provider"].initial == "deepseek"
    assert by_id["Model"].values == ["deepseek-chat", "deepseek-coder"]
    # the stale model is not a choice any more → first valid one is pinned
    assert by_id["Model"].initial == "deepseek-chat"
    # nothing persisted before Confirm
    assert not settings_file.exists()


async def test_on_settings_edit_same_provider_keeps_dialog_untouched(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A keystroke in another field must not re-send (and reset) the panel."""
    _patch_registry(monkeypatch)
    await ui._show_settings_panel(
        ui.UISettings(provider="deepseek", model="deepseek-chat")
    )
    panels_before = len(fake_cl.panels)

    # Chainlit fires chat_settings_edit on every TextInput keystroke too.
    await ui.on_settings_edit(
        {
            "Provider": "deepseek",
            "Model": "deepseek-chat",
            "Permission Mode": "strict",
            "Allow List": "git st",
            "Working directory": "",
        }
    )

    assert len(fake_cl.panels) == panels_before


async def test_on_settings_edit_preserves_unsaved_fields(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The re-sent panel carries the user's unconfirmed edits, not the file."""
    _patch_registry(monkeypatch)
    await ui._show_settings_panel(ui.UISettings(provider="zai", model="glm-4.5-flash"))

    await ui.on_settings_edit(
        {
            "Provider": "openai",
            "Model": "glm-4.5-flash",
            "Permission Mode": "permissive",
            "Allow List": "git status\nread *.md",
            "Working directory": "C:/projects/OryaAgent",
        }
    )

    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    assert by_id["Model"].values == ["gpt-4o"]
    assert by_id["Permission Mode"].initial == "permissive"
    assert by_id["Allow List"].initial == "git status\nread *.md"
    assert by_id["Working directory"].initial == "C:/projects/OryaAgent"


async def test_on_settings_edit_auto_restores_full_model_list(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switching back to «Auto» in the dialog lists every tool-capable model."""
    _patch_registry(monkeypatch)
    await ui._show_settings_panel(
        ui.UISettings(provider="deepseek", model="deepseek-chat")
    )

    await ui.on_settings_edit(
        {
            "Provider": "Auto",
            "Model": "deepseek-chat",
            "Permission Mode": "strict",
            "Allow List": "",
            "Working directory": "",
        }
    )

    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    assert by_id["Provider"].initial == "Auto"
    assert by_id["Model"].values == ["deepseek-chat", "gpt-4o", "glm-4.5-flash"]
    # «Auto» keeps the picked model when it is still a valid alias
    assert by_id["Model"].initial == "deepseek-chat"


async def test_show_settings_panel_remembers_panel_provider(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The panel records the provider it was built with (edit-handler guard)."""
    _patch_registry(monkeypatch)

    await ui._show_settings_panel(ui.UISettings(provider="zai", model=None))

    assert fake_cl.user_session.get("panel_provider") == "zai"

    await ui._show_settings_panel(ui.UISettings(provider=None, model=None))

    assert fake_cl.user_session.get("panel_provider") is None


async def test_show_sidebar_lists_server_sessions(
    fake_cl: _FakeCl, patch_client
) -> None:
    patch_client(
        lambda request: httpx.Response(
            200,
            json={
                "items": [
                    {"session_id": "aaa-111", "title": None},
                    {"session_id": "bbb-222", "title": "My session"},
                ],
                "total": 2,
                "page": 1,
                "size": 10,
            },
        )
    )

    await ui._show_sidebar()

    message = fake_cl.messages[-1]
    labels = [action.label for action in message.actions]
    assert labels == ["New session", "Open project", "aaa-111", "My session"]
    assert message.actions[2].payload == {"thread_id": "aaa-111"}
    assert "Project: `(server cwd)`" in message.content


async def test_show_sidebar_survives_an_api_failure(
    fake_cl: _FakeCl, patch_client
) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui._show_sidebar()

    message = fake_cl.messages[-1]
    assert [action.label for action in message.actions] == [
        "New session",
        "Open project",
    ]


async def test_show_sidebar_reuses_its_message(fake_cl: _FakeCl, patch_client) -> None:
    """New session / switch session rewrite the sidebar in place (M-17)."""
    patch_client(
        lambda request: httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )
    )

    await ui._show_sidebar()
    await ui._show_sidebar()

    assert len(fake_cl.messages) == 1
    sidebar = fake_cl.user_session.get("sidebar_message")
    assert sidebar.sent == 1
    assert sidebar.updated == 1
    assert sidebar.removed_actions == 1  # the old button set is dropped


async def test_load_history_replays_user_and_assistant(fake_cl: _FakeCl) -> None:
    client = _client_for(
        lambda request: httpx.Response(
            200,
            json={
                "session_id": "sess-9",
                "messages": [
                    {"role": "user", "content": "hello"},
                    {"role": "system", "content": "permission allow: bash"},
                    {"role": "assistant", "content": "hi!"},
                ],
            },
        )
    )

    found = await ui._load_history(client, "sess-9")

    assert found is True
    # system/permission lines are not chat history
    assert [m.content for m in fake_cl.messages] == ["hello", "hi!"]


async def test_load_history_returns_false_for_unknown_session() -> None:
    client = _client_for(lambda request: httpx.Response(404, json={"detail": "nope"}))

    assert await ui._load_history(client, "missing") is False


# --- «Open project» folder browser ------------------------------------------------


def _browse_payload(
    path: str = "/proj", parent: str | None = "/home", names: tuple[str, ...] = ()
) -> dict[str, Any]:
    return {
        "path": path,
        "parent": parent,
        "dirs": [{"name": name, "path": f"{path}/{name}"} for name in names],
        "truncated": False,
    }


def test_browser_actions_include_dirs_up_open_and_cancel() -> None:
    data = _browse_payload(parent="/home", names=("src", "docs"))

    actions = ui._browser_actions(data)

    assert [(a.name, a.label) for a in actions] == [
        ("open_project_nav", "src"),
        ("open_project_nav", "docs"),
        ("open_project_nav", ".. (up)"),
        ("open_project_open", "Open this folder"),
        ("open_project_cancel", "Cancel"),
    ]
    assert actions[0].payload == {"path": "/proj/src"}
    assert actions[2].payload == {"path": "/home"}
    assert actions[3].payload == {"path": "/proj"}
    # icons distinguish folders from the three commands, tooltips carry
    # the full path (the button label is only the folder name)
    assert [a.icon for a in actions] == [
        "folder",
        "folder",
        "arrow-up",
        "folder-open",
        "x",
    ]
    assert actions[0].tooltip == "/proj/src"
    assert actions[2].tooltip == "/home"
    assert actions[3].tooltip == "Select /proj as this session's project"
    assert actions[4].tooltip == ""


def test_browser_actions_hide_up_at_a_root() -> None:
    actions = ui._browser_actions(_browse_payload(parent=None))

    assert [a.name for a in actions] == [
        "open_project_open",
        "open_project_cancel",
    ]


def test_browser_content_reports_path_and_truncation() -> None:
    data = _browse_payload(path="/proj")
    data["truncated"] = True

    content = ui._browser_content(data)

    assert content.startswith("📁 **Open project**")
    assert "`/proj`" in content
    assert "truncated" in content
    assert "no subfolders" in content  # empty listing


def test_browser_content_counts_folders() -> None:
    assert "2 folders" in ui._browser_content(_browse_payload(names=("app", "src")))
    assert "1 folder" in ui._browser_content(_browse_payload(names=("app",)))


def test_browser_content_says_folder_clicks_only_navigate() -> None:
    content = ui._browser_content(_browse_payload())

    assert "Folder buttons only **navigate**" in content
    assert "**Open this folder** to actually select it" in content
    assert "Opened project: none" in content


def test_browser_content_marks_the_currently_opened_folder(tmp_path: Path) -> None:
    ui.save_settings(ui.UISettings(working_dir=str(tmp_path)))

    content = ui._browser_content(_browse_payload(path=str(tmp_path)))

    assert f"✅ Opened project: `{tmp_path}`" in content
    other = ui._browser_content(_browse_payload(path=str(tmp_path / "other")))
    assert "(not this folder)" in other


async def test_open_project_button_starts_the_browser(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    requests = patch_client(
        lambda request: httpx.Response(200, json=_browse_payload(names=("app",)))
    )

    await ui.on_open_project(SimpleNamespace(payload={}))

    assert requests[0].url.path == "/workspace/browse"
    element = fake_cl.user_session.get("folder_picker_el")
    assert isinstance(element, _FakeElement)
    assert fake_cl.messages[-1].elements == [element]
    assert "app" in [d["name"] for d in element.props["dirs"]]


async def test_open_project_second_click_updates_the_same_message(
    fake_cl: _FakeCl, patch_client
) -> None:
    """The card lives in one element — repeated clicks never stack new ones."""
    patch_client(
        lambda request: httpx.Response(200, json=_browse_payload(names=("app",)))
    )

    await ui.on_open_project(SimpleNamespace(payload={}))
    await ui.on_open_project(SimpleNamespace(payload={}))
    await ui.on_open_project(SimpleNamespace(payload={}))

    assert len(fake_cl.messages) == 1
    element = fake_cl.user_session.get("folder_picker_el")
    assert element.updates == 2
    assert len(fake_cl.messages[0].elements) == 1


async def test_open_project_nav_updates_in_place(
    fake_cl: _FakeCl, patch_client
) -> None:
    first = ui.cl.Message(  # type: ignore[attr-defined]
        content="old", actions=[]
    )
    fake_cl.user_session.set("project_browser", first)
    requests = patch_client(
        lambda request: httpx.Response(200, json=_browse_payload(names=("lib",)))
    )

    await ui.on_open_project_nav(SimpleNamespace(payload={"path": "/proj/src"}))

    assert requests[0].url.params["path"] == "/proj/src"
    assert first.updated == 1
    assert first.removed_actions == 1  # old buttons dropped before the rewrite
    assert "lib" in [a.label for a in first.actions]


async def test_open_project_open_persists_and_saves_default(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    browser = ui.cl.Message(content="browser", actions=[])  # type: ignore[attr-defined]
    fake_cl.user_session.set("project_browser", browser)
    project = tmp_path / "opened"
    project.mkdir()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # _apply_project re-renders the sidebar
            return httpx.Response(
                200, json={"items": [], "total": 0, "page": 1, "size": 10}
            )
        assert request.url.path == "/sessions/sess-1"
        assert request.method == "PATCH"
        return httpx.Response(
            200, json={"session_id": "sess-1", "working_dir": str(project.resolve())}
        )

    requests = patch_client(handler)

    await ui.on_open_project_open(SimpleNamespace(payload={"path": str(project)}))

    assert json.loads(requests[0].content) == {"working_dir": str(project)}
    saved = ui.load_settings()
    assert saved.working_dir == str(project.resolve())
    assert "Project opened" in browser.content
    assert browser.updated == 1


async def test_open_project_open_400_keeps_the_old_default(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    browser = ui.cl.Message(content="browser", actions=[])  # type: ignore[attr-defined]
    fake_cl.user_session.set("project_browser", browser)

    patch_client(lambda request: httpx.Response(400, json={"detail": "does not exist"}))

    await ui.on_open_project_open(SimpleNamespace(payload={"path": "/gone"}))

    saved = ui.load_settings()
    assert saved.working_dir is None  # untouched
    assert "Cannot open" in browser.content


async def test_open_project_open_network_failure_keeps_the_old_default(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    """A project the API never saw must not be reported as opened."""
    fake_cl.user_session.set("thread_id", "sess-1")
    browser = ui.cl.Message(content="browser", actions=[])  # type: ignore[attr-defined]
    fake_cl.user_session.set("project_browser", browser)
    ui.save_settings(ui.UISettings(working_dir="/old/project"))
    project = tmp_path / "opened"
    project.mkdir()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_open_project_open(SimpleNamespace(payload={"path": str(project)}))

    assert ui.load_settings().working_dir == "/old/project"
    assert "**not opened**" in browser.content
    assert "Project opened" not in browser.content


async def test_open_project_open_unexpected_status_keeps_the_old_default(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    browser = ui.cl.Message(content="browser", actions=[])  # type: ignore[attr-defined]
    fake_cl.user_session.set("project_browser", browser)
    ui.save_settings(ui.UISettings(working_dir="/old/project"))
    project = tmp_path / "opened"
    project.mkdir()

    patch_client(lambda request: httpx.Response(503, text="unavailable"))

    await ui.on_open_project_open(SimpleNamespace(payload={"path": str(project)}))

    assert ui.load_settings().working_dir == "/old/project"
    assert "**not opened**" in browser.content


async def test_open_project_cancel_dismisses_the_browser(
    fake_cl: _FakeCl, patch_client
) -> None:
    browser = ui.cl.Message(content="browser", actions=[])  # type: ignore[attr-defined]
    fake_cl.user_session.set("project_browser", browser)
    patch_client(lambda request: httpx.Response(200, json={}))

    await ui.on_open_project_cancel(SimpleNamespace(payload={}))

    assert browser.content == "Open project cancelled."
    assert browser.actions == []
    assert browser.updated == 1
    assert browser.removed_actions == 1  # the folder buttons must vanish too


async def test_open_project_button_opens_the_jsx_folder_picker(
    fake_cl: _FakeCl, patch_client
) -> None:
    """The sidebar button now opens one reusable JSX card, not ghost buttons."""
    requests = patch_client(
        lambda request: httpx.Response(200, json=_browse_payload(names=("app",)))
    )

    await ui.on_open_project(SimpleNamespace(payload={}))

    assert requests[0].url.path == "/workspace/browse"
    element = fake_cl.user_session.get("folder_picker_el")
    assert isinstance(element, _FakeElement)
    assert element.name == "FolderPicker"
    assert element.props["path"] == "/proj"
    assert element.props["dirs"] == [{"name": "app", "path": "/proj/app"}]
    assert element.props["opened"] == ""
    assert fake_cl.messages[-1].elements == [element]


async def test_picker_nav_updates_the_same_element_in_place(
    fake_cl: _FakeCl, patch_client
) -> None:
    patch_client(
        lambda request: httpx.Response(
            200,
            json=_browse_payload(path=request.url.params.get("path", "/proj")),
        )
    )
    await ui.on_open_project(SimpleNamespace(payload={}))
    element = fake_cl.user_session.get("folder_picker_el")

    await ui.on_picker_nav(SimpleNamespace(payload={"path": "/proj/app"}))

    same = fake_cl.user_session.get("folder_picker_el")
    assert same is element
    assert same.updates == 1
    assert same.props["path"] == "/proj/app"
    assert same.content == json.dumps(same.props)


async def test_picker_open_selects_the_folder_and_folds_the_picker_away(
    fake_cl: _FakeCl,
    patch_client,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Selecting a project persists it and collapses the folder window."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    project = tmp_path / "chosen"
    project.mkdir()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/workspace/browse":
            return httpx.Response(
                200,
                json=_browse_payload(
                    path=str(project), parent=str(tmp_path), names=("app",)
                ),
            )
        if request.method == "PATCH":
            return httpx.Response(
                200,
                json={"session_id": "sess-1", "working_dir": str(project.resolve())},
            )
        if request.url.path == "/sessions/sess-1":
            return httpx.Response(
                200,
                json={
                    "session_id": "sess-1",
                    "working_dir": str(project.resolve()),
                    "messages": [],
                },
            )
        return httpx.Response(200, json={"items": [], "total": 0, "page": 1})

    requests = patch_client(handler)
    await ui.on_open_project(SimpleNamespace(payload={}))
    element = fake_cl.user_session.get("folder_picker_el")
    message = fake_cl.user_session.get("folder_picker_msg")

    await ui.on_picker_open(SimpleNamespace(payload={"path": str(project)}))

    patches = [r for r in requests if r.method == "PATCH"]
    assert json.loads(patches[0].content) == {"working_dir": str(project)}
    assert ui.load_settings().working_dir == str(project.resolve())
    assert fake_cl.user_session.get("panel_working_dir") == str(project.resolve())
    row = fake_cl.user_session.get("session_row")
    assert row["working_dir"] == str(project.resolve())
    # The card is gone and its message is now a one-line confirmation.
    assert element.removed == 1
    assert fake_cl.user_session.get("folder_picker_el") is None
    assert fake_cl.user_session.get("folder_picker_data") is None
    assert message.content == f"✅ Project opened: `{project.resolve()}`"
    assert message.elements == []
    assert [a.label for a in message.actions] == ["Change project"]


async def test_picker_open_failure_is_shown_inline_and_keeps_the_card(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    ui.save_settings(ui.UISettings(working_dir="/old/project"))
    project = tmp_path / "chosen"
    project.mkdir()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/workspace/browse":
            return httpx.Response(200, json=_browse_payload(path=str(project)))
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(handler)
    await ui.on_open_project(SimpleNamespace(payload={}))
    element = fake_cl.user_session.get("folder_picker_el")

    await ui.on_picker_open(SimpleNamespace(payload={"path": str(project)}))

    assert ui.load_settings().working_dir == "/old/project"
    assert element.removed == 0
    assert element.updates == 1
    assert "**not opened**" in element.props["error"]
    assert fake_cl.user_session.get("folder_picker_el") is element


async def test_picker_cancel_folds_the_card_into_a_message(
    fake_cl: _FakeCl, patch_client
) -> None:
    patch_client(lambda request: httpx.Response(200, json=_browse_payload()))
    await ui.on_open_project(SimpleNamespace(payload={}))
    element = fake_cl.user_session.get("folder_picker_el")
    message = fake_cl.user_session.get("folder_picker_msg")

    await ui.on_picker_cancel(SimpleNamespace(payload={}))

    assert element.removed == 1
    assert fake_cl.user_session.get("folder_picker_el") is None
    assert fake_cl.user_session.get("folder_picker_data") is None
    assert message.content == "Open project cancelled."
    assert message.elements == []
    assert message.actions == []


async def test_open_project_after_cancel_reuses_the_same_message(
    fake_cl: _FakeCl, patch_client
) -> None:
    """«Open project» after a fold re-attaches the card, never stacks a window."""
    patch_client(
        lambda request: httpx.Response(200, json=_browse_payload(names=("app",)))
    )
    await ui.on_open_project(SimpleNamespace(payload={}))
    await ui.on_picker_cancel(SimpleNamespace(payload={}))
    message = fake_cl.user_session.get("folder_picker_msg")

    await ui.on_open_project(SimpleNamespace(payload={}))

    assert len(fake_cl.messages) == 1
    element = fake_cl.user_session.get("folder_picker_el")
    assert isinstance(element, _FakeElement)
    assert message.content == ui._PICKER_HINT
    assert message.elements == [element]


async def test_sidebar_reports_the_authoritative_session_project(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    ui.save_settings(ui.UISettings(working_dir="/stale/project"))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions/sess-1":
            return httpx.Response(
                200,
                json={"session_id": "sess-1", "working_dir": "/authoritative/project"},
            )
        return httpx.Response(200, json={"items": [], "total": 0, "page": 1})

    patch_client(handler)

    await ui._show_sidebar()

    sidebar = fake_cl.user_session.get("sidebar_message")
    assert "`/authoritative/project`" in sidebar.content
    assert "/stale/project" not in sidebar.content


def test_folder_picker_jsx_contract() -> None:
    """The card browses on row click and selects via one explicit button."""
    source = (
        Path(__file__).resolve().parents[2] / "public/elements/FolderPicker.jsx"
    ).read_text(encoding="utf-8")

    assert "callAction({ name, payload })" in source
    assert "onClick={() => navigate(entry.path)}" in source
    assert "onClick={() => select(current)}" in source
    assert 'invoke("picker_open", { path })' in source
    assert 'invoke("picker_nav", { path })' in source
    assert 'invoke("picker_cancel", {})' in source
    assert "Open this folder" in source
    assert "ChevronRight" in source
    assert "ArrowRight" not in source
    assert "{props.error}" in source


async def test_open_command_starts_the_browser(fake_cl: _FakeCl, patch_client) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(200, json=_browse_payload(names=("app",)))
    )

    await ui.on_message(ui.cl.Message(content="/open"))  # type: ignore[arg-type]

    assert requests[0].url.path == "/workspace/browse"
    assert fake_cl.user_session.get("folder_picker_el") is not None


async def test_open_command_with_a_path_opens_directly(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    project = tmp_path / "direct"
    project.mkdir()

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":  # sidebar re-render after the open
            return httpx.Response(
                200, json={"items": [], "total": 0, "page": 1, "size": 10}
            )
        assert request.url.path == "/sessions/sess-1"
        return httpx.Response(200, json={"working_dir": str(project.resolve())})

    requests = patch_client(handler)

    await ui.on_message(
        ui.cl.Message(content=f"/open {project}")  # type: ignore[arg-type]
    )

    assert requests[0].method == "PATCH"
    assert ui.load_settings().working_dir == str(project.resolve())
    assert "Project opened" in fake_cl.messages[-1].content


async def test_open_command_reports_an_unreachable_api(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_message(ui.cl.Message(content="/open"))  # type: ignore[arg-type]

    assert "FastAPI server unreachable" in fake_cl.messages[-1].content


async def test_create_session_ships_the_saved_working_dir(
    monkeypatch: pytest.MonkeyPatch, patch_client, tmp_path: Path
) -> None:
    ui.save_settings(ui.UISettings(working_dir=str(tmp_path)))
    requests = patch_client(
        lambda request: httpx.Response(200, json={"session_id": "sess-9"})
    )

    thread_id, degraded = await ui._create_session(ui.make_client())  # type: ignore[arg-type]

    assert thread_id == "sess-9" and not degraded
    assert json.loads(requests[0].content) == {"working_dir": str(tmp_path)}


# --- «open project» survives the settings panel (stale-field guard) ------------


async def test_settings_confirm_with_untouched_field_keeps_opened_project(
    fake_cl: _FakeCl, tmp_path: Path
) -> None:
    """A Confirm carrying the last-rendered Working directory is not an edit.

    The panel was rendered while no project was open (baseline ``""``), then
    the folder browser opened one — a later Confirm with the stale empty
    field must not wipe it, or every new session seeded from the settings
    would fall back to the server cwd.
    """
    project = tmp_path / "opened"
    project.mkdir()
    fake_cl.user_session.set("panel_working_dir", "")  # panel rendered pre-open
    ui.save_settings(ui.UISettings(working_dir=str(project)))

    await ui.on_settings_update(
        {"Model": "glm-4.5-flash", "Permission Mode": "strict", "Working directory": ""}
    )

    assert ui.load_settings().working_dir == str(project)
    # the dialog is re-sent showing the value that was actually kept, while
    # the baseline stays at what the client showed (so the race stays fixed)
    by_id = {w.id: w for w in fake_cl.panels[-1].inputs}
    assert by_id["Working directory"].initial == str(project)
    assert fake_cl.user_session.get("panel_working_dir") == ""


async def test_settings_confirm_with_edited_field_applies_the_new_path(
    fake_cl: _FakeCl, tmp_path: Path
) -> None:
    """A Confirm whose Working directory differs from the render is an edit."""
    fake_cl.user_session.set("panel_working_dir", "")
    new_dir = tmp_path / "typed"
    new_dir.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(tmp_path / "old")))

    await ui.on_settings_update(
        {
            "Model": "glm-4.5-flash",
            "Permission Mode": "strict",
            "Working directory": str(new_dir),
        }
    )

    assert ui.load_settings().working_dir == str(new_dir)


async def test_settings_confirm_clears_when_field_was_rendered_with_the_value(
    fake_cl: _FakeCl, tmp_path: Path
) -> None:
    """Clearing a field that displayed the project is a real edit."""
    fake_cl.user_session.set("panel_working_dir", str(tmp_path))
    ui.save_settings(ui.UISettings(working_dir=str(tmp_path)))

    await ui.on_settings_update(
        {"Model": "glm-4.5-flash", "Permission Mode": "strict", "Working directory": ""}
    )

    assert ui.load_settings().working_dir is None


async def test_apply_project_resends_panel_and_sidebar(
    fake_cl: _FakeCl, patch_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Opening a project re-renders the settings panel and the sidebar.

    Otherwise the settings dialog keeps the pre-open Working directory
    (which would wipe the project on the next Confirm) and the sidebar
    keeps showing the old Project line.
    """
    _patch_registry(monkeypatch)
    project = tmp_path / "proj"
    project.mkdir()
    patch_client(
        lambda request: httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )
    )

    await ui._apply_project(str(project))

    # no thread_id in this test → resolved stays the literal path
    assert ui.load_settings().working_dir == str(project)
    assert fake_cl.user_session.get("panel_working_dir") == str(project)
    by_id = {w.id: w for w in fake_cl.panels[-1].inputs}
    assert by_id["Working directory"].initial == str(project)
    sidebar = fake_cl.user_session.get("sidebar_message")
    assert f"`{project}`" in sidebar.content


async def test_switch_session_adopts_the_sessions_project(
    fake_cl: _FakeCl, patch_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Switching adopts the session's project as the UI default.

    Every turn ships ``settings.working_dir`` as an override, so a stale
    default from another session would hijack this one — and a new session
    seeded from it would work in the wrong folder.
    """
    _patch_registry(monkeypatch)
    project = tmp_path / "session-project"
    project.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(tmp_path / "other")))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions/sess-2":
            return httpx.Response(
                200,
                json={
                    "session_id": "sess-2",
                    "working_dir": str(project),
                    "messages": [{"role": "user", "content": "hi"}],
                },
            )
        return httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )

    patch_client(handler)

    await ui.on_switch_session(SimpleNamespace(payload={"thread_id": "sess-2"}))

    assert ui.load_settings().working_dir == str(project)
    assert fake_cl.user_session.get("thread_id") == "sess-2"
    assert fake_cl.user_session.get("panel_working_dir") == str(project)
    sidebar = fake_cl.user_session.get("sidebar_message")
    assert f"`{project}`" in sidebar.content


# --- session row owns the project (no stale UI override, no open-project race) --


async def test_open_project_keeps_stale_form_baseline(
    fake_cl: _FakeCl, patch_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A server-initiated re-render must not re-baseline an open dialog.

    ``ChatSettings.send()`` updates an uncontrolled TextInput, so an already
    open dialog can keep showing the previous project. The baseline must
    keep pointing at that client-side value, otherwise the next Confirm
    looks like a deliberate edit and wipes the newly opened project.
    """
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(first)))
    fake_cl.user_session.set("panel_working_dir", str(first))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(
                200, json={"items": [], "total": 0, "page": 1, "size": 10}
            )
        return httpx.Response(
            200, json={"working_dir": json.loads(request.content)["working_dir"]}
        )

    requests = patch_client(handler)

    await ui._apply_project(str(second))

    assert ui.load_settings().working_dir == str(second)
    assert fake_cl.user_session.get("panel_working_dir") == str(first)  # preserved
    # the panel itself still shows the freshly opened project
    by_id = {w.id: w for w in fake_cl.panels[-1].inputs}
    assert by_id["Working directory"].initial == str(second)

    # stale Confirm carrying the pre-open value must not wipe the new project
    await ui.on_settings_update({"Working directory": str(first)})

    assert ui.load_settings().working_dir == str(second)
    patches = [r for r in requests if r.method == "PATCH"]
    assert json.loads(patches[-1].content) == {"working_dir": str(second)}


async def test_settings_confirm_changes_working_dir_patches_the_session(
    fake_cl: _FakeCl, patch_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An edited Working directory is applied via PATCH, not a turn override."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    new.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(old)))
    fake_cl.user_session.set("panel_working_dir", str(old))

    requests = patch_client(
        lambda request: httpx.Response(200, json={"working_dir": str(new)})
    )

    await ui.on_settings_update({"Working directory": str(new)})

    assert ui.load_settings().working_dir == str(new)
    assert json.loads(requests[0].content) == {"working_dir": str(new)}
    assert fake_cl.user_session.get("panel_working_dir") == str(new)


async def test_settings_confirm_clear_patches_null(
    fake_cl: _FakeCl, patch_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Clearing the field closes the session project (PATCH working_dir=null)."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    project = tmp_path / "project"
    project.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(project)))
    fake_cl.user_session.set("panel_working_dir", str(project))

    requests = patch_client(
        lambda request: httpx.Response(200, json={"working_dir": None})
    )

    await ui.on_settings_update({"Working directory": ""})

    assert ui.load_settings().working_dir is None
    assert json.loads(requests[0].content) == {"working_dir": None}


async def test_settings_confirm_bad_path_keeps_the_open_project(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    """HTTP 400 from PATCH rolls the local default back."""
    fake_cl.user_session.set("thread_id", "sess-1")
    project = tmp_path / "project"
    project.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(project)))
    fake_cl.user_session.set("panel_working_dir", str(project))

    patch_client(lambda request: httpx.Response(400, json={"detail": "does not exist"}))

    await ui.on_settings_update({"Working directory": str(tmp_path / "gone")})

    assert ui.load_settings().working_dir == str(project)
    assert any("Cannot open" in m.content for m in fake_cl.messages)


async def test_settings_confirm_network_failure_rolls_back_the_project(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    """A failed PATCH leaves the server's project unchanged in the UI too."""
    fake_cl.user_session.set("thread_id", "sess-1")
    old = tmp_path / "old"
    old.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(old)))
    fake_cl.user_session.set("panel_working_dir", str(old))
    new = tmp_path / "new"
    new.mkdir()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    assert await ui._persist_working_dir(str(new)) is False
    assert any("**not opened**" in m.content for m in fake_cl.messages)


async def test_settings_confirm_network_failure_keeps_the_saved_default(
    fake_cl: _FakeCl, patch_client, tmp_path: Path
) -> None:
    old = tmp_path / "old"
    old.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(old)))
    fake_cl.user_session.set("panel_working_dir", str(old))
    fake_cl.user_session.set("thread_id", "sess-1")
    new = tmp_path / "new"
    new.mkdir()

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    await ui.on_settings_update({"Working directory": str(new)})

    assert ui.load_settings().working_dir == str(old)


async def test_switch_to_session_without_project_clears_the_default(
    fake_cl: _FakeCl, patch_client, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A project-less session must not inherit the previous session's folder."""
    _patch_registry(monkeypatch)
    project = tmp_path / "previous"
    project.mkdir()
    ui.save_settings(ui.UISettings(working_dir=str(project)))
    fake_cl.user_session.set("panel_working_dir", str(project))

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions/sess-3":
            return httpx.Response(
                200,
                json={
                    "session_id": "sess-3",
                    "working_dir": None,
                    "messages": [],
                },
            )
        return httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )

    patch_client(handler)

    await ui.on_switch_session(SimpleNamespace(payload={"thread_id": "sess-3"}))

    assert ui.load_settings().working_dir is None
    assert fake_cl.user_session.get("panel_working_dir") == str(project)  # client view


# --- P-42: Chainlit Agent Mode switch ------------------------------------------


def _mode_handler(
    mode: str = "build",
    *,
    patch_status: int = 200,
    patch_error: bool = False,
) -> Any:
    """Mock API: GET/PATCH /sessions/{id} + empty session list."""

    state = {"agent_mode": mode}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions/sess-1":
            if request.method == "PATCH":
                if patch_error:
                    raise httpx.ConnectError("connection refused", request=request)
                body = json.loads(request.content)
                if patch_status != 200:
                    return httpx.Response(
                        patch_status, json={"detail": "mode rejected"}
                    )
                state.update(body)
            return httpx.Response(
                200, json={"session_id": "sess-1", "working_dir": None, **state}
            )
        return httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )

    return handler


def _mode_panel(fake_cl: _FakeCl) -> Any:
    """The Agent Mode Select of the last rendered settings panel."""
    by_id = {widget.id: widget for widget in fake_cl.panels[-1].inputs}
    return by_id["Agent Mode"]


async def test_session_agent_mode_reads_the_server_row(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200, json={"session_id": "sess-1", "agent_mode": "architect"}
        )
    )

    assert await ui._session_agent_mode() == "architect"
    assert requests[0].method == "GET"
    assert requests[0].url.path == "/sessions/sess-1"
    assert fake_cl.user_session.get("session_row")["agent_mode"] == "architect"


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(500, json={"detail": "down"}),
        httpx.Response(200, json={"session_id": "sess-1"}),
        httpx.Response(200, json={"agent_mode": "hack"}),
    ],
)
async def test_session_agent_mode_falls_back_to_build(
    fake_cl: _FakeCl, patch_client, response: httpx.Response
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    patch_client(lambda request: response)

    assert await ui._session_agent_mode() == "build"


async def test_session_agent_mode_falls_back_on_network_error(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")

    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused", request=request)

    patch_client(refuse)

    assert await ui._session_agent_mode() == "build"


async def test_settings_panel_initializes_agent_mode_from_server(
    fake_cl: _FakeCl, patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(_mode_handler("plan"))

    await ui._show_settings_panel(ui.UISettings())

    widget = _mode_panel(fake_cl)
    assert widget.values == ["build", "plan", "architect"]
    assert widget.initial == "plan"
    assert "read-only" in widget.label.lower()
    assert "read-only" in (widget.tooltip or "").lower()
    assert fake_cl.user_session.get("panel_agent_mode") == "plan"
    assert requests[0].url.path == "/sessions/sess-1"
    assert not Path(os.environ["ORYA_UI_SETTINGS_PATH"]).exists()


async def test_show_sidebar_reports_the_active_mode(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    patch_client(_mode_handler("plan"))

    await ui._show_sidebar()

    sidebar = fake_cl.user_session.get("sidebar_message")
    assert "Mode: plan (read-only)" in sidebar.content


async def test_show_sidebar_reports_build_without_read_only_note(
    fake_cl: _FakeCl, patch_client
) -> None:
    fake_cl.user_session.set("thread_id", "sess-1")
    patch_client(_mode_handler("build"))

    await ui._show_sidebar()

    sidebar = fake_cl.user_session.get("sidebar_message")
    assert "Mode: build" in sidebar.content
    assert "read-only" not in sidebar.content


async def test_settings_confirm_switches_agent_mode_with_one_patch(
    fake_cl: _FakeCl,
    patch_client,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Selecting plan sends exactly one PATCH, never touches settings.json."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    fake_cl.user_session.set("panel_agent_mode", "build")
    settings_file = Path(os.environ["ORYA_UI_SETTINGS_PATH"])
    ui.save_settings(ui.UISettings(permission_mode="strict"))
    before = settings_file.read_bytes()
    requests = patch_client(_mode_handler("build"))

    await ui.on_settings_update(
        {
            "Provider": "Auto",
            "Model": None,
            "Permission Mode": "strict",
            "Agent Mode": "plan",
            "Allow List": "",
            "Working directory": "",
        }
    )

    patches = [r for r in requests if r.method == "PATCH"]
    assert len(patches) == 1
    assert patches[0].url.path == "/sessions/sess-1"
    assert json.loads(patches[0].content) == {"agent_mode": "plan"}
    # no agent_mode in the global UI settings file — it was not rewritten
    assert settings_file.read_bytes() == before
    assert "agent_mode" not in json.loads(settings_file.read_text(encoding="utf-8"))
    assert _mode_panel(fake_cl).initial == "plan"
    assert fake_cl.user_session.get("panel_agent_mode") == "plan"
    sidebar = fake_cl.user_session.get("sidebar_message")
    assert "Mode: plan (read-only)" in sidebar.content

    # a subsequent turn does not carry agent_mode in its payload
    await ui.on_message(ui.cl.Message(content="go"))  # type: ignore[arg-type]
    turn = [r for r in requests if r.url.path == "/sessions/sess-1/messages"][-1]
    assert "agent_mode" not in json.loads(turn.content)


async def test_settings_confirm_untouched_mode_does_not_patch(
    fake_cl: _FakeCl, patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    fake_cl.user_session.set("panel_agent_mode", "plan")
    requests = patch_client(_mode_handler("plan"))
    await ui._show_settings_panel(ui.UISettings(), agent_mode="plan")

    await ui.on_settings_update(
        {"Model": "gpt-4o", "Permission Mode": "strict", "Agent Mode": "plan"}
    )

    assert [r for r in requests if r.method == "PATCH"] == []
    assert _mode_panel(fake_cl).initial == "plan"


async def test_settings_confirm_stale_mode_does_not_overwrite_server(
    fake_cl: _FakeCl, patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An untouched Confirm keeps a mode changed on the server behind its back."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    fake_cl.user_session.set("panel_agent_mode", "build")
    requests = patch_client(_mode_handler("architect"))

    await ui.on_settings_update({"Agent Mode": "build"})

    assert [r for r in requests if r.method == "PATCH"] == []
    assert _mode_panel(fake_cl).initial == "architect"
    # baseline stays at the client's view so an open dialog stays guarded
    assert fake_cl.user_session.get("panel_agent_mode") == "build"


@pytest.mark.parametrize("patch_error", [False, True])
async def test_settings_confirm_patch_failure_rolls_back_the_mode(
    fake_cl: _FakeCl,
    patch_client,
    monkeypatch: pytest.MonkeyPatch,
    patch_error: bool,
) -> None:
    """500 / network error → message, previous mode restored, chat still works."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    fake_cl.user_session.set("panel_agent_mode", "build")
    settings_file = Path(os.environ["ORYA_UI_SETTINGS_PATH"])
    requests = patch_client(
        _mode_handler("build", patch_status=500, patch_error=patch_error)
    )

    await ui.on_settings_update({"Agent Mode": "plan"})

    assert len([r for r in requests if r.method == "PATCH"]) == 1
    assert any("Agent Mode **not switched**" in m.content for m in fake_cl.messages)
    assert _mode_panel(fake_cl).initial == "build"
    assert fake_cl.user_session.get("panel_agent_mode") == "build"
    assert "Mode: build" in fake_cl.user_session.get("sidebar_message").content
    assert not settings_file.exists()

    # the chat is still usable after a failed mode switch
    await ui.on_message(ui.cl.Message(content="hello"))  # type: ignore[arg-type]
    assert any(r.url.path == "/sessions/sess-1/messages" for r in requests)


async def test_on_settings_edit_keeps_mode_baseline_with_transient_selection(
    fake_cl: _FakeCl, patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A provider edit does not confirm an unconfirmed Agent Mode choice."""
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("thread_id", "sess-1")
    await ui._show_settings_panel(ui.UISettings(provider="zai", model="glm-4.5-flash"))
    requests = patch_client(_mode_handler("build"))

    await ui.on_settings_edit(
        {
            "Provider": "openai",
            "Model": "glm-4.5-flash",
            "Permission Mode": "strict",
            "Agent Mode": "plan",
            "Allow List": "",
            "Working directory": "",
        }
    )

    assert _mode_panel(fake_cl).initial == "plan"  # transient
    assert fake_cl.user_session.get("panel_agent_mode") == "build"  # authoritative
    assert [r for r in requests if r.method == "PATCH"] == []

    # Confirming the edited mode is what actually patches the session
    await ui.on_settings_update({"Provider": "openai", "Agent Mode": "plan"})
    patches = [r for r in requests if r.method == "PATCH"]
    assert len(patches) == 1
    assert json.loads(patches[0].content) == {"agent_mode": "plan"}


async def test_on_new_session_refreshes_the_mode_panel(
    fake_cl: _FakeCl, patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_registry(monkeypatch)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions/sess-new":
            return httpx.Response(
                200, json={"session_id": "sess-new", "agent_mode": "build"}
            )
        if request.method == "POST":
            return httpx.Response(200, json={"session_id": "sess-new"})
        return httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )

    patch_client(handler)

    await ui.on_new_session(SimpleNamespace(payload={"thread_id": None}))

    assert _mode_panel(fake_cl).initial == "build"
    assert fake_cl.user_session.get("panel_agent_mode") == "build"
    assert "Mode: build" in fake_cl.user_session.get("sidebar_message").content


async def test_on_switch_session_refreshes_the_mode_panel(
    fake_cl: _FakeCl, patch_client, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_registry(monkeypatch)
    fake_cl.user_session.set("panel_agent_mode", "build")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/sessions/sess-2":
            return httpx.Response(
                200,
                json={
                    "session_id": "sess-2",
                    "agent_mode": "architect",
                    "working_dir": None,
                    "messages": [],
                },
            )
        return httpx.Response(
            200, json={"items": [], "total": 0, "page": 1, "size": 10}
        )

    patch_client(handler)

    await ui.on_switch_session(SimpleNamespace(payload={"thread_id": "sess-2"}))

    assert _mode_panel(fake_cl).initial == "architect"
    assert fake_cl.user_session.get("panel_agent_mode") == "architect"
    sidebar = fake_cl.user_session.get("sidebar_message")
    assert "Mode: architect (read-only)" in sidebar.content


async def test_plan_preset_never_switches_the_agent_mode(
    fake_cl: _FakeCl, patch_client
) -> None:
    """P-38 /plan is a one-shot command, not a mode toggle (P-42)."""
    fake_cl.user_session.set("thread_id", "sess-1")
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            content=_sse(("done", {"status": "ok", "reply": "plan"})).encode(),
        )
    )

    await ui.on_message(ui.cl.Message(content="/plan refactor auth"))  # type: ignore[arg-type]

    assert len(requests) == 1
    assert requests[0].url.path == "/sessions/sess-1/messages"
    body = json.loads(requests[0].content)
    assert body["command"] == "/plan refactor auth"
    assert "agent_mode" not in body


# --- Auto Approve --------------------------------------------------------------


async def test_auto_approve_toggle_callback_persists_and_updates_pinned_switch(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    sidebar_calls: list[int] = []

    async def fake_sidebar() -> None:
        sidebar_calls.append(1)

    monkeypatch.setattr(ui, "_show_sidebar", fake_sidebar)
    toggle = ui.AutoApproveToggle(enabled=False)
    await toggle.send()

    await ui.on_auto_approve_toggle(
        ui.cl.Action(name="auto_approve_toggle", payload={"value": True})
    )

    assert ui.load_settings().auto_approve is True
    assert toggle.props["enabled"] is True
    assert toggle.element.updates == 1
    assert sidebar_calls == [1]
    assert "Auto Approve **ON**" in fake_cl.messages[-1].content

    await ui.on_auto_approve_toggle(
        ui.cl.Action(name="auto_approve_toggle", payload={"value": False})
    )
    assert ui.load_settings().auto_approve is False
    assert toggle.props["enabled"] is False
    assert toggle.element.updates == 2


async def test_settings_update_auto_approve_switch_and_stale_guard(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch
) -> None:
    from chainlit.input_widget import Switch

    async def fake_sidebar() -> None:
        pass

    monkeypatch.setattr(ui, "_show_sidebar", fake_sidebar)
    await ui._show_settings_panel(ui.UISettings(auto_approve=False))
    toggle = ui.AutoApproveToggle(enabled=False)
    await toggle.send()

    # Pinned flag turned ON while the settings dialog was still showing OFF.
    ui.save_settings(ui.UISettings(auto_approve=True))
    await ui._sync_auto_approve_toggle(True)
    await ui.on_settings_update({"Auto Approve": False})

    # Stale untouched Switch must not undo the pinned toggle.
    assert ui.load_settings().auto_approve is True
    assert toggle.props["enabled"] is True
    # The baseline still tracks what the open dialog displays (OFF).
    assert fake_cl.user_session.get("panel_auto_approve") is False

    # With the dialog showing ON, an explicit OFF really turns it off.
    await ui._show_settings_panel(ui.UISettings(auto_approve=True))
    switch = next(w for w in fake_cl.panels[-1].inputs if isinstance(w, Switch))
    assert switch.initial is True
    await ui.on_settings_update({"Auto Approve": False})
    assert ui.load_settings().auto_approve is False
    assert toggle.props["enabled"] is False


async def test_on_message_auto_approves_interrupt_without_prompt(
    fake_cl: _FakeCl, monkeypatch: pytest.MonkeyPatch, patch_client
) -> None:
    """Auto Approve resumes an interrupt directly, without asking the user."""
    ui.save_settings(ui.UISettings(auto_approve=True))
    fake_cl.user_session.set("thread_id", "sess-1")
    interrupted = _sse(
        (
            "interrupt",
            {"tool": "bash", "args": {"command": "rm x"}, "reason": "strict"},
        ),
        ("done", {"status": "interrupted", "reply": "", "pending_interrupt": None}),
    )
    resumed = _sse(
        ("token", {"content": "done"}),
        ("done", {"status": "ok", "reply": "done", "pending_interrupt": None}),
    )
    requests = patch_client(
        lambda request: httpx.Response(
            200,
            content=interrupted.encode()
            if request.url.path.endswith("/messages")
            else resumed.encode(),
        )
    )

    async def fail_ask(*args: Any, **kwargs: Any) -> str:
        raise AssertionError("ask_permission must not be called")

    monkeypatch.setattr(ui, "ask_permission", fail_ask)
    monkeypatch.setattr(ui, "_start_step", _no_step)
    monkeypatch.setattr(ui, "_end_step", _no_step_end)

    await ui.on_message(ui.cl.Message(content="rm x"))  # type: ignore[arg-type]

    assert len(requests) == 2
    first_body = json.loads(requests[0].content)
    second_body = json.loads(requests[1].content)
    assert first_body["auto_approve"] is True
    assert second_body["decision"] == "allow"
    assert second_body["auto_approve"] is True
