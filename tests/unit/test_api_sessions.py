"""Unit tests for M-20 — FastAPI /sessions endpoints (mocked pool + fake graph).

No infra: the CRUD handlers run against a FakePool (SQL contract), the
message/resume handlers against a fake graph emitting canned
``astream_events`` (the real ``run_turn``/``run_resume`` from
:mod:`app.core.agent` execute on top of it).
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langgraph.checkpoint.memory import MemorySaver

import app.api.sessions as api_sessions
import app.db.session_log as session_log
from app.core.config import clear_settings_cache
from app.core.experiments import Assignment, Variant

_SESSION_ROW = {
    "session_id": "s-1",
    "title": "M-20 test",
    "provider": "anthropic",
    "model": "claude-sonnet-3.5",
    "status": "active",
    "agent_mode": "build",
    "working_dir": None,
    "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    "last_activity_at": datetime(2026, 1, 1, tzinfo=UTC),
    "metadata": {},
}

_MESSAGE_ROWS = [
    {
        "id": 1,
        "seq": 1,
        "role": "user",
        "content": "hello",
        "tool_calls": None,
        "tool_call_id": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    },
    {
        "id": 2,
        "seq": 2,
        "role": "assistant",
        "content": "hi!",
        "tool_calls": None,
        "tool_call_id": None,
        "created_at": datetime(2026, 1, 1, tzinfo=UTC),
    },
]


class FakePool:
    """asyncpg.Pool stand-in routing responses by SQL shape."""

    def __init__(self) -> None:
        self.executed: list[tuple[str, str, tuple]] = []
        self.session_row: dict | None = dict(_SESSION_ROW)
        self.message_rows: list[dict] = list(_MESSAGE_ROWS)
        self.total = 1
        self.fail = False

    def _check(self) -> None:
        if self.fail:
            raise OSError("connection refused")

    async def execute(self, query: str, *args: Any) -> str:
        self._check()
        self.executed.append(("execute", query, args))
        return "INSERT 0 1"

    async def fetchrow(self, query: str, *args: Any) -> dict | None:
        self._check()
        self.executed.append(("fetchrow", query, args))
        if "INSERT INTO sessions" in query and "RETURNING" in query:
            row = dict(self.session_row or _SESSION_ROW)
            row["session_id"] = args[0]
            if "agent_mode" in query:
                row["agent_mode"] = args[6]
            return row
        if "SELECT * FROM sessions" in query:
            return self.session_row
        if "UPDATE sessions" in query:
            if self.session_row is None:
                return None
            row = dict(self.session_row)
            if "agent_mode" in query:
                row["agent_mode"] = args[1]
                self.session_row["agent_mode"] = args[1]
            elif "working_dir" in query:
                row["working_dir"] = args[1]
                self.session_row["working_dir"] = args[1]
            else:
                row["status"] = args[1]
                self.session_row["status"] = args[1]
            return row
        if "INSERT INTO messages" in query:
            return {"id": 42}
        return None

    async def fetch(self, query: str, *args: Any) -> list[dict]:
        self._check()
        self.executed.append(("fetch", query, args))
        if "FROM messages" in query:
            return list(self.message_rows)
        if "FROM sessions" in query:
            return [self.session_row] if self.session_row else []
        return []

    async def fetchval(self, query: str, *args: Any) -> int:
        self._check()
        self.executed.append(("fetchval", query, args))
        return self.total


def _ev(
    name: str,
    *,
    run_id: str = "run-1",
    tool: str | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    event: dict[str, Any] = {"event": name, "run_id": run_id, "data": data or {}}
    if tool is not None:
        event["name"] = tool
    return event


class _FakeState:
    def __init__(
        self,
        next: tuple = (),
        values: dict[str, Any] | None = None,
        tasks: tuple = (),
    ) -> None:
        self.next = next
        self.values = values if values is not None else {"messages": []}
        self.tasks = tasks


class FakeGraph:
    """Canned astream_events + aget_state for the message/resume handlers.

    ``states`` is a sequence consumed per ``aget_state`` call (last entry
    repeats) so a resume flow can model "paused → resumed → finished".
    """

    def __init__(self, events: list[dict], states: list[_FakeState]) -> None:
        self._events = events
        self._states = states
        self._calls = 0

    async def astream_events(self, input, config=None, *, version=None):
        for event in self._events:
            yield event

    async def aget_state(self, config):
        state = self._states[min(self._calls, len(self._states) - 1)]
        self._calls += 1
        return state


def _ok_state() -> _FakeState:
    return _FakeState(next=())


def _interrupted_state(
    tool: str = "bash", args: dict | None = None, reason: str = "strict mode"
) -> _FakeState:
    return _FakeState(
        next=("human",),
        tasks=(
            SimpleNamespace(
                interrupts=(
                    SimpleNamespace(
                        value={"tool": tool, "args": args or {}, "reason": reason}
                    ),
                )
            ),
        ),
    )


def _tool_turn_events() -> list[dict]:
    return [
        _ev(
            "on_chat_model_stream",
            data={"chunk": AIMessageChunk(content="Let me check. ")},
        ),
        _ev(
            "on_tool_start",
            tool="read",
            data={"input": {"path": "app/main.py"}},
        ),
        _ev(
            "on_tool_end",
            tool="read",
            data={"output": "file contents"},
        ),
        _ev(
            "on_chat_model_stream",
            data={"chunk": AIMessageChunk(content="Done.")},
        ),
    ]


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config; clear the per-session policy cache."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"DATABASE_URL", "LOG_LEVEL"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_SESSIONS_DIR", str(tmp_path / "sessions"))
    clear_settings_cache()
    api_sessions._session_policies.clear()
    from app.core.observability.span_metrics import clear_span_metrics
    from app.core.observability.spans import clear_span_buffer

    clear_span_buffer()
    clear_span_metrics()
    yield
    api_sessions._session_policies.clear()
    clear_span_buffer()
    clear_span_metrics()
    clear_settings_cache()


@pytest.fixture
def fake_pool(monkeypatch: pytest.MonkeyPatch) -> FakePool:
    pool = FakePool()

    async def _get_pool():
        return pool

    monkeypatch.setattr(session_log, "get_asyncpg_pool", _get_pool)
    return pool


@pytest.fixture
def fake_graph(monkeypatch: pytest.MonkeyPatch):
    """Install a fake graph runtime: ok-turn by default.

    Returns a holder whose ``events``/``state`` can be replaced per test
    before the HTTP call; ``built`` records every ``build_session_graph``
    call (thread, model, policy) for the M-24 override assertions.
    """
    holder = SimpleNamespace(
        events=_tool_turn_events(),
        states=[_ok_state()],
        built=[],
    )

    async def _resolve():
        return MemorySaver(), True

    def _build(
        thread_id, checkpointer, *, model=None, provider=None, policy=None, **kwargs
    ):
        holder.built.append(
            {
                "thread_id": thread_id,
                "model": model,
                "provider": provider,
                "policy": policy,
                "agent_mode": kwargs.get("agent_mode"),
            }
        )
        return FakeGraph(holder.events, holder.states)

    monkeypatch.setattr(api_sessions, "resolve_checkpointer", _resolve)
    monkeypatch.setattr(api_sessions, "build_session_graph", _build)
    return holder


def _sse_frames(text: str) -> list[tuple[str, Any]]:
    """Parse an SSE body into ``(event, data)`` frames."""
    frames: list[tuple[str, Any]] = []
    event, data = "message", []
    for line in text.split("\n"):
        line = line.rstrip("\r")
        if line == "":
            if data:
                frames.append((event, json.loads("\n".join(data))))
            event, data = "message", []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[6:].strip()
        elif line.startswith("data:"):
            data.append(line[5:].lstrip())
    if data:
        frames.append((event, json.loads("\n".join(data))))
    return frames


# --- router registration ---------------------------------------------------


def test_sessions_router_registered(client: TestClient) -> None:
    paths = client.get("/openapi.json").json()["paths"]
    assert "/sessions" in paths
    assert {"post", "get"} <= set(paths["/sessions"])
    assert "/sessions/{session_id}" in paths
    assert "post" in paths["/sessions/{session_id}/messages"]
    assert "post" in paths["/sessions/{session_id}/resume"]
    assert "delete" in paths["/sessions/{session_id}"]


# --- POST /sessions --------------------------------------------------------


def test_create_session_generates_id(client: TestClient, fake_pool: FakePool) -> None:
    response = client.post("/sessions", json={"title": "M-20 test"})
    assert response.status_code == 200
    data = response.json()
    # server-side uuid4 (BACKLOG5: не хардкодить thread_id — генерировать)
    assert len(data["session_id"].split("-")) == 5
    assert data["status"] == "active"
    assert "created_at" in data

    inserts = [q for kind, q, _ in fake_pool.executed if "INSERT INTO sessions" in q]
    assert inserts, "expected an INSERT INTO sessions"
    assert "RETURNING *" in inserts[0]


def test_create_session_without_body(client: TestClient, fake_pool: FakePool) -> None:
    response = client.post("/sessions")
    assert response.status_code == 200
    assert response.json()["session_id"]


def test_create_session_db_down_503(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.fail = True
    response = client.post("/sessions", json={})
    assert response.status_code == 503
    assert response.json()["detail"] == "database unavailable"


# --- GET /sessions ---------------------------------------------------------


def test_list_sessions_pagination(client: TestClient, fake_pool: FakePool) -> None:
    response = client.get("/sessions?page=2&size=5")
    assert response.status_code == 200
    data = response.json()
    assert data["page"] == 2
    assert data["size"] == 5
    assert data["total"] == 1
    assert [item["session_id"] for item in data["items"]] == ["s-1"]

    select = next(q for kind, q, _ in fake_pool.executed if "FROM sessions" in q)
    assert "ORDER BY last_activity_at DESC" in select
    assert "LIMIT $1 OFFSET $2" in select
    limit_call = next(
        args for kind, _, args in fake_pool.executed if kind == "fetch" and "LIMIT" in _
    )
    assert limit_call == (5, 5)


def test_list_sessions_caps_size(client: TestClient, fake_pool: FakePool) -> None:
    response = client.get("/sessions?size=500")
    assert response.status_code == 422  # le=100


def test_list_sessions_db_down_503(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.fail = True
    assert client.get("/sessions").status_code == 503


# --- GET /sessions/{id} ----------------------------------------------------


def test_get_session_404(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.session_row = None
    response = client.get("/sessions/nope")
    assert response.status_code == 404
    assert "nope" in response.json()["detail"]


def test_pending_interrupt_helper_roundtrip() -> None:
    from app.api.sessions import (
        _PENDING_INTERRUPT_MARKER,
        _pending_interrupt_from_messages,
    )

    payload = {"tool": "bash", "args": {"command": "ls"}, "reason": "strict"}
    messages = [
        {"role": "user", "content": "hi"},
        {"role": "system", "content": _PENDING_INTERRUPT_MARKER + json.dumps(payload)},
    ]
    assert _pending_interrupt_from_messages(messages) == payload
    # A permission decision log resolves the pause.
    messages.append({"role": "system", "content": "permission allow: bash"})
    assert _pending_interrupt_from_messages(messages) is None


def test_get_session_returns_metadata_and_messages(
    client: TestClient, fake_pool: FakePool
) -> None:
    response = client.get("/sessions/s-1")
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"] == "s-1"
    assert data["title"] == "M-20 test"
    assert [m["seq"] for m in data["messages"]] == [1, 2]
    assert data["messages"][0]["role"] == "user"
    assert data["messages"][1]["content"] == "hi!"

    msg_query = next(q for kind, q, _ in fake_pool.executed if "FROM messages" in q)
    assert "ORDER BY seq" in msg_query


def test_get_session_db_down_503(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.fail = True
    assert client.get("/sessions/s-1").status_code == 503


# --- POST /sessions/{id}/messages ------------------------------------------


def test_post_message_ok_accumulates_turn(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    response = client.post("/sessions/s-1/messages", json={"content": "read main"})
    assert response.status_code == 200
    data = response.json()
    assert data["session_id"] == "s-1"
    assert data["status"] == "ok"
    assert data["reply"] == "Let me check. Done."
    assert data["pending_interrupt"] is None
    assert data["degraded"] is True
    assert len(data["tool_steps"]) == 1
    step = data["tool_steps"][0]
    assert step["tool"] == "read"
    assert step["args"] == {"path": "app/main.py"}
    assert step["output"] == "file contents"

    logged = [
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q
    ]
    assert [("s-1", "user", "read main", None, None)] == [
        (a[0], a[1], a[2], a[3], a[4]) for a in logged[:1]
    ]
    roles = [a[1] for a in logged]
    assert "user" in roles and "assistant" in roles


def test_post_message_schedules_shadow_without_changing_reply(
    client: TestClient, fake_pool: FakePool, fake_graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    scheduled: dict[str, Any] = {}
    primary_events: list[tuple[str, dict[str, Any]]] = []

    async def fake_assignment(request, row):
        return Assignment(
            experiment_id="checkout",
            variant=Variant(name="a"),
            sticky_key_hash="deadbeef",
        )

    def fake_schedule(**kwargs: Any) -> str:
        scheduled.update(kwargs)
        return "turn-api"

    def fake_record(turn_id: str, **kwargs: Any) -> None:
        primary_events.append((turn_id, kwargs))

    monkeypatch.setattr(api_sessions, "_assignment_for_turn", fake_assignment)
    monkeypatch.setattr(api_sessions, "schedule_shadow", fake_schedule)
    monkeypatch.setattr(api_sessions, "record_primary_event", fake_record)

    response = client.post("/sessions/s-1/messages", json={"content": "read main"})
    assert response.status_code == 200
    assert response.json()["reply"] == "Let me check. Done."
    assert scheduled["user_input"] == "read main"
    assert scheduled["assignment"].variant_name == "a"
    assert len(primary_events) == 1
    assert primary_events[0][0] == "turn-api"
    assert primary_events[0][1]["status"] == "ok"


def test_post_message_stream_schedules_shadow(
    client: TestClient, fake_pool: FakePool, fake_graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary_events: list[tuple[str, dict[str, Any]]] = []

    def fake_schedule(**kwargs: Any) -> str:
        return "turn-stream"

    def fake_record(turn_id: str, **kwargs: Any) -> None:
        primary_events.append((turn_id, kwargs))

    monkeypatch.setattr(api_sessions, "schedule_shadow", fake_schedule)
    monkeypatch.setattr(api_sessions, "record_primary_event", fake_record)

    response = client.post(
        "/sessions/s-1/messages?stream=true", json={"content": "read main"}
    )
    frames = _sse_frames(response.text)
    assert frames[-1][0] == "done"
    assert len(primary_events) == 1
    assert primary_events[0][0] == "turn-stream"
    assert primary_events[0][1]["status"] == "ok"


def test_post_message_interrupted_returns_pending(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.events = [
        _ev("on_chat_model_stream", data={"chunk": AIMessageChunk(content="Running ")})
    ]
    fake_graph.states = [
        _interrupted_state(tool="bash", args={"command": "rm x"}, reason="strict mode")
    ]

    response = client.post("/sessions/s-1/messages", json={"content": "rm x"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "interrupted"
    assert data["reply"] == "Running "
    assert data["pending_interrupt"] == {
        "tool": "bash",
        "args": {"command": "rm x"},
        "reason": "strict mode",
    }

    logged_roles = [
        args[1]
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q
    ]
    assert logged_roles == ["user"]  # no assistant log on pause


def test_post_message_fallback_reply_from_checkpoint(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.events = []  # model did not stream tokens
    fake_graph.states = [
        _FakeState(
            next=(), values={"messages": [AIMessage(content="checkpoint answer")]}
        )
    ]

    response = client.post("/sessions/s-1/messages", json={"content": "hi"})
    assert response.status_code == 200
    assert response.json()["reply"] == "checkpoint answer"
    assert response.json()["tool_steps"] == []


def test_post_message_empty_content_422(
    client: TestClient, fake_pool: FakePool
) -> None:
    assert (
        client.post("/sessions/s-1/messages", json={"content": ""}).status_code == 422
    )
    assert client.post("/sessions/s-1/messages", json={}).status_code == 422


def test_post_message_auto_creates_session_row(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    response = client.post("/sessions/fresh-id/messages", json={"content": "hi"})
    assert response.status_code == 200
    ensure_queries = [
        q for kind, q, _ in fake_pool.executed if "INSERT INTO sessions" in q
    ]
    assert ensure_queries, "expected lenient ensure_session insert"
    assert "ON CONFLICT (session_id) DO NOTHING" in ensure_queries[0]


def test_post_message_db_down_503(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_pool.fail = True
    response = client.post("/sessions/s-1/messages", json={"content": "hi"})
    assert response.status_code == 503


# --- POST /sessions/{id}/resume --------------------------------------------


def test_resume_allow_maps_to_approve(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.states = [
        _interrupted_state(tool="bash"),
        _interrupted_state(tool="bash"),
        _ok_state(),
    ]
    fake_graph.events = [
        _ev(
            "on_chat_model_stream",
            data={"chunk": AIMessageChunk(content="Command ran.")},
        )
    ]

    response = client.post("/sessions/s-1/resume", json={"decision": "allow"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["reply"] == "Command ran."

    system_logs = [
        args[2]
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q and args[1] == "system"
    ]
    assert system_logs and system_logs[0].startswith("permission allow: bash")


@pytest.mark.parametrize("decision", ["allow", "deny", "always"])
def test_resume_accepts_all_decisions(
    client: TestClient, fake_pool: FakePool, fake_graph, decision: str
) -> None:
    fake_graph.states = [_interrupted_state()]
    response = client.post("/sessions/s-1/resume", json={"decision": decision})
    assert response.status_code == 200


def test_resume_invalid_decision_422(client: TestClient, fake_pool: FakePool) -> None:
    response = client.post("/sessions/s-1/resume", json={"decision": "maybe"})
    assert response.status_code == 422


def test_resume_unknown_session_404(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.session_row = None
    response = client.post("/sessions/nope/resume", json={"decision": "allow"})
    assert response.status_code == 404


def test_resume_no_pending_409(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.states = [_ok_state()]  # nothing paused
    response = client.post("/sessions/s-1/resume", json={"decision": "allow"})
    assert response.status_code == 409
    assert "no pending interrupt" in response.json()["detail"]


def test_resume_interrupted_again_reports_new_pending(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.states = [_interrupted_state(tool="edit", args={"path": "x.py"})]
    fake_graph.events = []  # resume immediately hits the next ask
    response = client.post("/sessions/s-1/resume", json={"decision": "always"})
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "interrupted"
    assert data["pending_interrupt"]["tool"] == "edit"


# --- DELETE /sessions/{id} -------------------------------------------------


def test_delete_session_soft_deletes(client: TestClient, fake_pool: FakePool) -> None:
    response = client.delete("/sessions/s-1")
    assert response.status_code == 200
    assert response.json() == {"session_id": "s-1", "status": "closed"}

    update = next(
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q
    )
    assert update == ("s-1", "closed")


def test_delete_session_404(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.session_row = None
    assert client.delete("/sessions/nope").status_code == 404


def test_delete_session_db_down_503(client: TestClient, fake_pool: FakePool) -> None:
    fake_pool.fail = True
    assert client.delete("/sessions/s-1").status_code == 503


def test_delete_clears_cached_policy(client: TestClient, fake_pool: FakePool) -> None:
    api_sessions._policy_for("s-1")
    assert "s-1" in api_sessions._session_policies
    client.delete("/sessions/s-1")
    assert "s-1" not in api_sessions._session_policies


# --- SSE streaming (?stream=true, M-24) --------------------------------------


def test_post_message_stream_returns_event_frames(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={"content": "read main"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["cache-control"] == "no-cache"
    assert response.headers["x-accel-buffering"] == "no"

    frames = _sse_frames(response.text)
    assert [kind for kind, _ in frames] == [
        "token",
        "tool_start",
        "tool_end",
        "token",
        "done",
    ]
    assert frames[0][1] == {"content": "Let me check. ", "label": "partial"}
    assert frames[2][1]["tool"] == "read"
    assert frames[2][1]["from_cache"] is False

    done = frames[-1][1]
    assert done["status"] == "ok"
    assert done["reply"] == "Let me check. Done."
    assert done["tool_steps"][0]["output"] == "file contents"
    assert done["degraded"] is True
    assert done["pending_interrupt"] is None
    assert done["session_id"] == "s-1"

    # the assistant reply is still logged (M-14) in stream mode
    roles = [
        args[1]
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q
    ]
    assert "user" in roles and "assistant" in roles


def test_post_message_stream_forwards_reindex_progress(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    """P-05: progress frames reach the SSE client between tool_start/end."""
    fake_graph.events = [
        _ev("on_tool_start", tool="reindex_codebase", data={"input": {}}),
        _ev(
            "on_custom_event",
            tool="tool_progress",
            data={
                "kind": "tool_progress",
                "tool": "reindex_codebase",
                "message": "Indexed 1/2 files",
                "progress": 0.5,
                "partial": True,
            },
        ),
        _ev(
            "on_tool_end",
            tool="reindex_codebase",
            data={"output": "Reindex complete"},
        ),
    ]

    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={"content": "reindex"},
    )

    assert response.status_code == 200
    frames = _sse_frames(response.text)
    assert [kind for kind, _ in frames] == [
        "tool_start",
        "tool_progress",
        "tool_end",
        "done",
    ]
    progress = frames[1][1]
    assert progress["tool"] == "reindex_codebase"
    assert progress["progress"] == 0.5
    assert progress["partial"] is True
    assert progress["label"] == "partial"
    assert frames[-1][1]["label"] == "final"
    assert frames[-1][1]["tool_steps"][0]["tool"] == "reindex_codebase"


def test_post_message_stream_labels_partial_and_final(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    """P-17: every SSE payload carries an explicit partial/final label."""
    fake_graph.events = [
        _ev(
            "on_chat_model_stream", data={"chunk": AIMessageChunk(content="Indexing ")}
        ),
        _ev("on_tool_start", tool="reindex_codebase", data={"input": {}}),
        _ev(
            "on_custom_event",
            tool="tool_progress",
            data={
                "kind": "tool_progress",
                "tool": "reindex_codebase",
                "message": "Indexed 1/2 files",
                "progress": 0.5,
                "partial": True,
            },
        ),
        _ev(
            "on_custom_event",
            tool="tool_progress",
            data={
                "kind": "tool_progress",
                "tool": "reindex_codebase",
                "message": "Done",
                "progress": 1.0,
                "partial": False,
            },
        ),
        _ev(
            "on_tool_end", tool="reindex_codebase", data={"output": "Reindex complete"}
        ),
    ]

    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true", "partial_results": "true"},
        json={"content": "reindex"},
    )

    assert response.status_code == 200
    frames = _sse_frames(response.text)
    assert [data["label"] for _, data in frames] == [
        "partial",
        "partial",
        "partial",
        "final",
        "final",
        "final",
    ]
    assert frames[-1][1]["partial_results"] is True


def test_post_message_stream_final_only_mode(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    """P-17: ``partial_results=false`` drops intermediate frames, keeps the reply."""
    fake_graph.events = [
        _ev("on_chat_model_stream", data={"chunk": AIMessageChunk(content="Working ")}),
        _ev("on_tool_start", tool="reindex_codebase", data={"input": {}}),
        _ev(
            "on_custom_event",
            tool="tool_progress",
            data={
                "kind": "tool_progress",
                "tool": "reindex_codebase",
                "message": "Indexed 1/2 files",
                "progress": 0.5,
                "partial": True,
            },
        ),
        _ev(
            "on_custom_event",
            tool="tool_progress",
            data={
                "kind": "tool_progress",
                "tool": "reindex_codebase",
                "message": "Done",
                "progress": 1.0,
                "partial": False,
            },
        ),
        _ev(
            "on_tool_end", tool="reindex_codebase", data={"output": "Reindex complete"}
        ),
    ]

    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true", "partial_results": "false"},
        json={"content": "reindex"},
    )

    assert response.status_code == 200
    frames = _sse_frames(response.text)
    assert [kind for kind, _ in frames] == ["tool_progress", "tool_end", "done"]
    assert all(data["label"] == "final" for _, data in frames)
    assert frames[0][1]["partial"] is False
    assert frames[-1][1]["reply"] == "Working "
    assert frames[-1][1]["partial_results"] is False


def test_post_message_stream_emits_interrupt_and_done(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.events = [
        _ev("on_chat_model_stream", data={"chunk": AIMessageChunk(content="Running ")})
    ]
    fake_graph.states = [
        _interrupted_state(tool="bash", args={"command": "rm x"}, reason="strict mode")
    ]

    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={"content": "rm x"},
    )

    assert response.status_code == 200
    frames = _sse_frames(response.text)
    kinds = [kind for kind, _ in frames]
    assert kinds == ["token", "interrupt", "done"]

    interrupt = next(data for kind, data in frames if kind == "interrupt")
    assert interrupt == {
        "tool": "bash",
        "args": {"command": "rm x"},
        "reason": "strict mode",
        "label": "final",
    }
    assert all(frame[1].get("label") in ("partial", "final") for frame in frames)
    done = frames[-1][1]
    assert done["status"] == "interrupted"
    assert done["reply"] == "Running "
    assert done["pending_interrupt"]["tool"] == "bash"

    # no assistant log on pause (same rule as the JSON path)
    roles = [
        args[1]
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q
    ]
    assert roles == ["user", "system"]
    pending_logs = [
        args[2]
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q and args[1] == "system"
    ]
    assert pending_logs and pending_logs[0].startswith("__orya_pending_interrupt__:")


def test_post_message_stream_soft_fails_when_the_db_is_down(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    """Stream mode keeps the UI semantics: degrade, don't abort (M-24)."""
    fake_pool.fail = True

    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={"content": "hi"},
    )

    assert response.status_code == 200
    frames = _sse_frames(response.text)
    assert frames[-1][0] == "done"
    assert frames[-1][1]["status"] == "ok"
    assert frames[-1][1]["degraded"] is True


def test_post_message_stream_marks_cache_hits(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    """M-21 follow-up: ``from_cache`` reaches the ``tool_end`` frame."""
    fake_graph.events = [
        _ev(
            "on_tool_start",
            tool="read",
            data={"input": {"path": "app/main.py"}},
        ),
        _ev(
            "on_tool_end",
            tool="read",
            data={
                "output": ToolMessage(
                    content="cached body",
                    tool_call_id="t1",
                    metadata={"from_cache": True},
                )
            },
        ),
    ]

    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={"content": "read main"},
    )

    frames = _sse_frames(response.text)
    tool_end = next(data for kind, data in frames if kind == "tool_end")
    assert tool_end["from_cache"] is True
    assert frames[-1][1]["tool_steps"][0]["from_cache"] is True


def test_post_message_json_reports_from_cache(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.events = [
        _ev(
            "on_tool_end",
            tool="read",
            data={
                "output": ToolMessage(
                    content="cached body",
                    tool_call_id="t1",
                    metadata={"from_cache": True},
                )
            },
        ),
    ]

    response = client.post("/sessions/s-1/messages", json={"content": "read main"})

    assert response.status_code == 200
    assert response.json()["tool_steps"][0]["from_cache"] is True


def test_post_message_stream_passes_settings_overrides(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={
            "content": "hi",
            "provider": "openai",
            "model": "gpt-4o",
            "permission_mode": "permissive",
            "allow_list": ["read /tmp/*"],
        },
    )

    assert response.status_code == 200
    built = fake_graph.built[-1]
    assert built["model"] == "gpt-4o"
    assert built["provider"] == "openai"
    policy = built["policy"]
    assert policy.mode == "permissive"
    assert any(r.pattern == "read /tmp/*" for r in policy.config.allow_rules)


def test_post_message_json_passes_settings_overrides(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    response = client.post(
        "/sessions/s-1/messages",
        json={"content": "hi", "model": "claude-haiku"},
    )

    assert response.status_code == 200
    assert fake_graph.built[-1]["model"] == "claude-haiku"
    # provider omitted → «Auto» (None) travels through unchanged
    assert fake_graph.built[-1]["provider"] is None


def test_policy_cache_reuses_and_carries_the_session_allowlist(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    """M-13 session allowlist survives a settings change (M-24 cache)."""
    body = {"content": "a", "permission_mode": "strict", "allow_list": []}
    client.post("/sessions/s-1/messages", json=body)
    first = fake_graph.built[-1]["policy"]
    first.record_session_allow("bash")

    # same settings key -> the same policy instance (allowlist intact)
    client.post("/sessions/s-1/messages", json=body)
    assert fake_graph.built[-1]["policy"] is first

    # changed settings -> rebuilt, but the session allowlist carries over
    client.post(
        "/sessions/s-1/messages",
        json={
            "content": "b",
            "permission_mode": "strict",
            "allow_list": ["read /tmp/*"],
        },
    )
    second = fake_graph.built[-1]["policy"]
    assert second is not first
    assert second.session_allowed_tools() == {"bash"}
    assert second.mode == "strict"


def test_resume_stream_returns_event_frames(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.states = [
        _interrupted_state(tool="bash"),
        _interrupted_state(tool="bash"),
        _ok_state(),
    ]
    fake_graph.events = [
        _ev(
            "on_chat_model_stream",
            data={"chunk": AIMessageChunk(content="Command ran.")},
        )
    ]

    response = client.post(
        "/sessions/s-1/resume",
        params={"stream": "true"},
        json={"decision": "always", "permission_mode": "permissive"},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = _sse_frames(response.text)
    assert [kind for kind, _ in frames] == ["token", "done"]
    assert frames[-1][1]["status"] == "ok"
    assert frames[-1][1]["reply"] == "Command ran."

    # the permission decision is still logged (soft-fail in stream mode)
    system_logs = [
        args[2]
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO messages" in q and args[1] == "system"
    ]
    assert system_logs and system_logs[0].startswith("permission always: bash")

    # and the resume ran under the requested mode
    assert fake_graph.built[-1]["policy"].mode == "permissive"


def test_resume_stream_without_pending_is_409(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.states = [_ok_state()]

    response = client.post(
        "/sessions/s-1/resume",
        params={"stream": "true"},
        json={"decision": "allow"},
    )

    assert response.status_code == 409


# --- graph-build failures (config errors must not surface as 500) -----------


def test_graph_build_value_error_maps_to_400(
    client: TestClient, fake_pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A missing API key is a fixable config error — 400 with the reason."""

    def _explode(*args, **kwargs):
        raise ValueError("No API key found for provider 'anthropic'.")

    monkeypatch.setattr(api_sessions, "build_session_graph", _explode)

    response = client.post("/sessions/s-1/messages", json={"content": "hi"})

    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail.startswith("configuration error:")
    assert "No API key found for provider 'anthropic'" in detail


def test_graph_build_unexpected_error_maps_to_502(
    client: TestClient, fake_pool: FakePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _explode(*args, **kwargs):
        raise RuntimeError("graph assembly exploded")

    monkeypatch.setattr(api_sessions, "build_session_graph", _explode)

    response = client.post("/sessions/s-1/messages", json={"content": "hi"})

    assert response.status_code == 502
    assert "graph build failed" in response.json()["detail"]


def test_resume_graph_build_value_error_maps_to_400(
    client: TestClient, fake_pool: FakePool, fake_graph, monkeypatch
) -> None:
    fake_graph.states = [_interrupted_state()]

    def _explode(*args, **kwargs):
        raise ValueError("Model alias 'nope' is not registered.")

    monkeypatch.setattr(api_sessions, "build_session_graph", _explode)

    response = client.post("/sessions/s-1/resume", json={"decision": "allow"})

    assert response.status_code == 400
    assert "configuration error" in response.json()["detail"]


# --- working_dir («open project») --------------------------------------------


def test_post_message_working_dir_opens_and_persists(
    client: TestClient, fake_pool: FakePool, fake_graph, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    project.mkdir()

    response = client.post(
        "/sessions/s-1/messages",
        json={"content": "hi", "working_dir": str(project)},
    )

    assert response.status_code == 200
    updates = [
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q and "working_dir" in q
    ]
    assert updates, "expected the workspace to be persisted on the session"
    assert updates[0] == ("s-1", str(project.resolve()))


def test_post_message_missing_working_dir_is_400(
    client: TestClient, fake_pool: FakePool, fake_graph, tmp_path: Path
) -> None:
    response = client.post(
        "/sessions/s-1/messages",
        json={"content": "hi", "working_dir": str(tmp_path / "does-not-exist")},
    )

    assert response.status_code == 400
    assert "does not exist" in response.json()["detail"]


def test_post_message_streaming_missing_working_dir_is_400(
    client: TestClient, fake_pool: FakePool, fake_graph, tmp_path: Path
) -> None:
    """The workspace is validated before the SSE stream starts."""
    response = client.post(
        "/sessions/s-1/messages",
        params={"stream": "true"},
        json={"content": "hi", "working_dir": str(tmp_path / "gone")},
    )

    assert response.status_code == 400


def test_post_message_uses_the_stored_workspace(
    client: TestClient, fake_pool: FakePool, fake_graph, tmp_path: Path
) -> None:
    """A turn without a working_dir override reuses the session's project."""
    project = tmp_path / "stored-project"
    project.mkdir()
    fake_pool.session_row["working_dir"] = str(project)

    response = client.post("/sessions/s-1/messages", json={"content": "hi"})

    assert response.status_code == 200
    # no override -> nothing to persist, the stored value is kept
    updates = [
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q and "working_dir" in q
    ]
    assert updates == []


def test_post_message_workspace_is_scoped_to_the_turn(
    client: TestClient,
    fake_pool: FakePool,
    fake_graph,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The ContextVar is bound while the run executes and cleared after."""
    from app.core.workspace import current_workspace

    project = tmp_path / "scoped"
    project.mkdir()
    seen: list[Path] = []

    async def _astream_events(input, config=None, *, version=None):
        seen.append(current_workspace())
        yield _ev("on_chat_model_stream", data={"chunk": AIMessageChunk(content="ok")})

    def _build(thread_id, checkpointer, *, model=None, provider=None, policy=None):
        graph = FakeGraph([], [_ok_state()])
        graph.astream_events = _astream_events  # type: ignore[method-assign]
        return graph

    monkeypatch.setattr(api_sessions, "build_session_graph", _build)

    response = client.post(
        "/sessions/s-1/messages",
        json={"content": "hi", "working_dir": str(project)},
    )

    assert response.status_code == 200
    assert seen == [project.resolve()]
    assert current_workspace() == Path.cwd()  # released after the turn


# --- PATCH /sessions/{id} («open project») -----------------------------------


def test_patch_session_opens_and_persists_working_dir(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "patched"
    project.mkdir()

    response = client.patch("/sessions/s-1", json={"working_dir": str(project)})

    assert response.status_code == 200
    assert response.json()["working_dir"] == str(project.resolve())
    updates = [
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q and "working_dir" in q
    ]
    assert updates == [("s-1", str(project.resolve()))]


def test_patch_session_missing_dir_is_400(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    response = client.patch(
        "/sessions/s-1", json={"working_dir": str(tmp_path / "gone")}
    )

    assert response.status_code == 400
    assert "does not exist" in response.json()["detail"]
    # nothing was written
    assert not any(
        "working_dir" in q for kind, q, _ in fake_pool.executed if kind == "fetchrow"
    )


def test_patch_session_closes_the_project_with_null(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "was-open"
    project.mkdir()
    fake_pool.session_row["working_dir"] = str(project)

    response = client.patch("/sessions/s-1", json={"working_dir": None})

    assert response.status_code == 200
    assert response.json()["working_dir"] is None
    updates = [
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q and "working_dir" in q
    ]
    assert updates == [("s-1", None)]


def test_patch_session_unknown_is_404(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    fake_pool.session_row = None

    response = client.patch("/sessions/nope", json={"working_dir": str(project)})

    assert response.status_code == 404


def test_patch_session_db_down_is_503(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    fake_pool.fail = True

    response = client.patch("/sessions/s-1", json={"working_dir": str(project)})

    assert response.status_code == 503


def test_post_message_binds_the_resolved_epoch_for_the_turn(
    client: TestClient, fake_pool: FakePool, fake_graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P-09: live turns resolve an epoch and bind it while the graph runs."""
    from app.core.epoch import ContextEpoch, TurnEpoch, peek_turn_epoch

    epoch = TurnEpoch(
        epoch=ContextEpoch("s-1", 1, "abc123", "initial", {}),
        stable_prefix="cached stable prefix",
        cache_key="key",
        cache_hit=False,
    )
    observed: list[object] = []
    original_run_turn = api_sessions.run_turn

    async def prepare(*args, **kwargs):
        return epoch

    async def captured(graph, content, config):
        observed.append(peek_turn_epoch())
        return await original_run_turn(graph, content, config)

    monkeypatch.setattr(api_sessions, "prepare_turn_epoch", prepare)
    monkeypatch.setattr(api_sessions, "run_turn", captured)

    response = client.post("/sessions/s-1/messages", json={"content": "hello"})
    assert response.status_code == 200
    assert observed == [epoch]


# --- P-41: persistent agent mode ---------------------------------------------


def test_p41_create_session_defaults_to_build_and_accepts_plan(
    client: TestClient, fake_pool: FakePool
) -> None:
    default = client.post("/sessions", json={"title": "default"})
    assert default.status_code == 200
    assert default.json()["agent_mode"] == "build"

    planned = client.post("/sessions", json={"agent_mode": "plan"})
    assert planned.status_code == 200
    assert planned.json()["agent_mode"] == "plan"
    inserts = [
        args
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "INSERT INTO sessions" in q
    ]
    assert [a[6] for a in inserts] == ["build", "plan"]

    invalid = client.post("/sessions", json={"agent_mode": "hacker"})
    assert invalid.status_code == 422


def test_p41_get_sessions_include_agent_mode(
    client: TestClient, fake_pool: FakePool
) -> None:
    assert client.get("/sessions/s-1").json()["agent_mode"] == "build"
    listed = client.get("/sessions").json()
    assert listed["items"][0]["agent_mode"] == "build"
    fake_pool.session_row["agent_mode"] = "architect"
    assert client.get("/sessions/s-1").json()["agent_mode"] == "architect"


def test_p41_patch_agent_mode_does_not_touch_working_dir(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "keep-me"
    project.mkdir()
    fake_pool.session_row["working_dir"] = str(project)

    response = client.patch("/sessions/s-1", json={"agent_mode": "architect"})
    assert response.status_code == 200
    data = response.json()
    assert data["agent_mode"] == "architect"
    assert data["working_dir"] == str(project)

    updates = [
        (q, args)
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q
    ]
    assert len(updates) == 1
    assert "agent_mode" in updates[0][0]
    assert "working_dir" not in updates[0][0]
    assert updates[0][1] == ("s-1", "architect")

    from app.core.observability.spans import get_span_buffer

    switches = [s for s in get_span_buffer() if s.span_type == "mode.switch"]
    assert len(switches) == 1
    assert switches[0].attributes["mode.from"] == "build"
    assert switches[0].attributes["mode.to"] == "architect"


def test_p41_patch_working_dir_null_does_not_change_agent_mode(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "was-open"
    project.mkdir()
    fake_pool.session_row["working_dir"] = str(project)
    fake_pool.session_row["agent_mode"] = "plan"

    response = client.patch("/sessions/s-1", json={"working_dir": None})
    assert response.status_code == 200
    assert response.json()["working_dir"] is None
    assert response.json()["agent_mode"] == "plan"

    updates = [
        (q, args)
        for kind, q, args in fake_pool.executed
        if kind == "fetchrow" and "UPDATE sessions" in q
    ]
    assert len(updates) == 1
    assert "working_dir" in updates[0][0]
    assert "agent_mode" not in updates[0][0]
    assert updates[0][1] == ("s-1", None)


def test_p41_patch_empty_body_is_400(client: TestClient, fake_pool: FakePool) -> None:
    response = client.patch("/sessions/s-1", json={})
    assert response.status_code == 400
    assert "empty patch" in response.json()["detail"]
    assert not any(
        kind == "fetchrow" and "UPDATE sessions" in q
        for kind, q, _ in fake_pool.executed
    )


def test_p41_patch_invalid_mode_422_and_unknown_session_404(
    client: TestClient, fake_pool: FakePool
) -> None:
    assert (
        client.patch("/sessions/s-1", json={"agent_mode": "unknown"}).status_code == 422
    )
    fake_pool.session_row = None
    assert (
        client.patch("/sessions/nope", json={"agent_mode": "plan"}).status_code == 404
    )


def test_p41_patch_mode_then_messages_and_resume_use_new_mode(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    patched = client.patch("/sessions/s-1", json={"agent_mode": "plan"})
    assert patched.status_code == 200
    assert fake_pool.session_row["agent_mode"] == "plan"

    sent = client.post("/sessions/s-1/messages", json={"content": "explore"})
    assert sent.status_code == 200
    assert sent.json()["agent_mode"] == "plan"
    assert fake_graph.built[-1]["agent_mode"] == "plan"
    assert fake_graph.built[-1]["policy"].agent_mode == "plan"

    streamed = client.post(
        "/sessions/s-1/messages?stream=true", json={"content": "explore"}
    )
    frames = _sse_frames(streamed.text)
    assert frames[-1][0] == "done"
    assert frames[-1][1]["agent_mode"] == "plan"

    fake_graph.states = [_interrupted_state(tool="bash")]
    resumed = client.post("/sessions/s-1/resume", json={"decision": "allow"})
    assert resumed.status_code == 200
    assert resumed.json()["agent_mode"] == "plan"
    assert fake_graph.built[-1]["agent_mode"] == "plan"
    assert fake_graph.built[-1]["policy"].agent_mode == "plan"

    fake_graph.states = [
        _interrupted_state(tool="bash"),
        _interrupted_state(),
        _ok_state(),
    ]
    resumed_stream = client.post(
        "/sessions/s-1/resume?stream=true", json={"decision": "allow"}
    )
    assert _sse_frames(resumed_stream.text)[-1][1]["agent_mode"] == "plan"


def test_p41_patch_mode_and_working_dir_together(
    client: TestClient, fake_pool: FakePool, tmp_path: Path
) -> None:
    project = tmp_path / "both"
    project.mkdir()
    response = client.patch(
        "/sessions/s-1",
        json={"agent_mode": "plan", "working_dir": str(project)},
    )
    assert response.status_code == 200
    data = response.json()
    assert data["agent_mode"] == "plan"
    assert data["working_dir"] == str(project.resolve())


def test_p41_degraded_db_falls_back_to_build(
    client: TestClient, fake_pool: FakePool, fake_graph, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Unavailable session row on the SSE path → build, not an error."""

    async def _db_down(session_id, *args, **kwargs):
        raise OSError("connection refused")

    monkeypatch.setattr(api_sessions, "get_session", _db_down)
    response = client.post("/sessions/s-1/messages?stream=true", json={"content": "hi"})
    frames = _sse_frames(response.text)
    assert frames[-1][0] == "done"
    assert frames[-1][1]["degraded"] is True
    assert frames[-1][1]["agent_mode"] == "build"
    # _build_graph_or_raise only forwards non-default modes (P-40 compatibility)
    assert fake_graph.built[-1]["agent_mode"] in (None, "build")
    assert fake_graph.built[-1]["policy"].agent_mode == "build"


def test_auto_approve_override_reaches_the_policy_and_rebuilds_cache(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    response = client.post(
        "/sessions/s-1/messages",
        json={"content": "hi", "auto_approve": True},
    )
    assert response.status_code == 200
    first = fake_graph.built[-1]["policy"]
    assert first.auto_approve is True
    assert first.check({"name": "bash", "args": {"command": "rm x"}}).action == "allow"

    # Same settings -> cached policy instance.
    client.post("/sessions/s-1/messages", json={"content": "hi", "auto_approve": True})
    assert fake_graph.built[-1]["policy"] is first

    # Toggling OFF rebuilds the policy (and keeps the session allowlist).
    first.record_session_allow("bash")
    response = client.post(
        "/sessions/s-1/messages",
        json={"content": "hi", "auto_approve": False},
    )
    assert response.status_code == 200
    second = fake_graph.built[-1]["policy"]
    assert second is not first
    assert second.auto_approve is False
    assert second.session_allowed_tools() == {"bash"}


def test_resume_passes_auto_approve_to_the_policy(
    client: TestClient, fake_pool: FakePool, fake_graph
) -> None:
    fake_graph.states = [_interrupted_state(tool="bash"), _ok_state()]
    response = client.post(
        "/sessions/s-1/resume",
        json={"decision": "allow", "auto_approve": True},
    )
    assert response.status_code == 200
    assert fake_graph.built[-1]["policy"].auto_approve is True
