"""E2E (P-30): ACP stdio session with a scripted model.

Drives the real ``ACPServer`` + ``ACPSessionAdapter`` + compiled graph
over an in-memory Content-Length transport. No network, no provider key:
the graph uses a scripted chat model and an in-memory checkpointer.
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, AIMessageChunk, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool
from langgraph.checkpoint.memory import MemorySaver

from app.acp.adapter import ACPSessionAdapter
from app.acp.protocol import INVALID_PARAMS, FrameParser, encode_frame
from app.acp.server import ACPServer
from app.core.config import clear_settings_cache
from app.core.graph import build_graph
from app.core.permissions import build_policy


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """No inherited env, no repo .env, temp config — no DB/LLM touched."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"DATABASE_URL", "LOG_LEVEL"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


class _Connection:
    """Duck-typed reader/writer for the ACP server (in-memory frames)."""

    def __init__(self) -> None:
        self._inbox: asyncio.Queue[bytes | None] = asyncio.Queue()
        self._outbox: asyncio.Queue[dict[str, Any]] = asyncio.Queue()
        self._parser = FrameParser()

    async def read(self, _size: int) -> bytes:
        item = await self._inbox.get()
        return b"" if item is None else item

    def write(self, data: bytes) -> None:
        for message in self._parser.feed(data):
            self._outbox.put_nowait(message)

    async def drain(self) -> None:
        return None

    def send(self, message: dict[str, Any]) -> None:
        self._inbox.put_nowait(encode_frame(message))

    def eof(self) -> None:
        self._inbox.put_nowait(None)

    async def recv(self, timeout: float = 5.0) -> dict[str, Any]:
        return await asyncio.wait_for(self._outbox.get(), timeout=timeout)


@tool("edit")
def _edit(path: str, old_string: str = "", new_string: str = "") -> str:
    """Scripted edit tool (the real one is never touched in this test)."""
    return f"edited {path}"


class _ScriptedModel(BaseChatModel):
    """Calls ``edit`` once, then answers with the tool result."""

    calls: int = 0

    @property
    def _llm_type(self) -> str:
        return "orya-scripted-acp"

    def _generate(self, messages, stop=None, run_manager=None, **kwargs) -> ChatResult:
        self.calls += 1
        if self.calls == 1:
            message = AIMessage(
                content="",
                tool_calls=[
                    {
                        "name": "edit",
                        "args": {
                            "path": "hello.py",
                            "old_string": "",
                            "new_string": "print('hi')",
                        },
                        "id": "call-1",
                        "type": "tool_call",
                    }
                ],
            )
        else:
            result = next(
                (
                    str(m.content)
                    for m in reversed(messages)
                    if isinstance(m, ToolMessage)
                ),
                "",
            )
            message = AIMessage(content=f"done: {result}")
        return ChatResult(generations=[ChatGeneration(message=message)])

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


def _scripted_factory():
    async def _factory(*, session_id, cwd, host_servers, client_call):
        policy = build_policy("strict")
        graph = build_graph(
            [_edit],
            _ScriptedModel(),
            MemorySaver(),
            policy,
        )
        return ACPSessionAdapter(
            session_id, cwd, graph=graph, policy=policy, client_call=client_call
        )

    return _factory


class _SlowAdapter:
    """Adapter whose prompt never finishes until cancelled."""

    async def prompt(self, _text: str):
        await asyncio.sleep(30)
        yield {"sessionUpdate": "done", "stopReason": "end_turn"}

    async def close(self) -> None:
        return None


async def _factory_slow(*, session_id, cwd, host_servers, client_call):
    return _SlowAdapter()


async def _pump(
    connection: _Connection,
    predicate,
    updates: list[dict[str, Any]],
    permissions: list[dict[str, Any]],
    timeout: float = 10.0,
) -> dict[str, Any]:
    """Read frames, auto-answer permissions, collect session updates."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while True:
        remaining = deadline - loop.time()
        if remaining <= 0:
            raise TimeoutError("ACP frame not received")
        message = await connection.recv(timeout=remaining)
        if message.get("method") == "session/request_permission":
            permissions.append(message["params"])
            connection.send(
                {
                    "jsonrpc": "2.0",
                    "id": message["id"],
                    "result": {
                        "outcome": {
                            "outcome": "selected",
                            "optionId": "allow_once",
                        }
                    },
                }
            )
        elif message.get("method") == "session/update":
            updates.append(message["params"]["update"])
        if predicate(message):
            return message


async def test_acp_session_prompt_permission_and_chunks() -> None:
    connection = _Connection()
    server = ACPServer(connection, connection, adapter_factory=_scripted_factory())
    server_task = asyncio.create_task(server.run())
    try:
        connection.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {}},
            }
        )
        init = await _pump(connection, lambda m: m.get("id") == 1, [], [])
        assert init["result"]["agentCapabilities"]["loadSession"] is True
        assert init["result"]["serverInfo"]["name"] == "OryaAgent"

        connection.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(Path.cwd()), "mcpServers": []},
            }
        )
        new = await _pump(connection, lambda m: m.get("id") == 2, [], [])
        session_id = new["result"]["sessionId"]

        updates: list[dict[str, Any]] = []
        permissions: list[dict[str, Any]] = []
        connection.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": "edit hello.py"}],
                },
            }
        )
        response = await _pump(
            connection,
            lambda m: m.get("id") == 3,
            updates,
            permissions,
        )

        assert response["result"]["stopReason"] == "end_turn"
        assert permissions and permissions[0]["options"]
        assert any(u.get("sessionUpdate") == "plan" for u in updates)
        assert any(u.get("sessionUpdate") == "tool_call" for u in updates)
        assert any(
            u.get("sessionUpdate") == "tool_call" and u.get("kind") == "edit"
            for u in updates
        )
        chunks = [u for u in updates if u.get("sessionUpdate") == "agent_message_chunk"]
        assert chunks and "done:" in chunks[-1]["content"]["text"]
    finally:
        connection.eof()
        await asyncio.wait_for(server_task, timeout=5)


async def test_acp_cancel_stops_turn_quickly() -> None:
    connection = _Connection()
    server = ACPServer(connection, connection, adapter_factory=_factory_slow)
    server_task = asyncio.create_task(server.run())
    try:
        connection.send(
            {
                "jsonrpc": "2.0",
                "id": 1,
                "method": "initialize",
                "params": {"protocolVersion": 1, "clientCapabilities": {}},
            }
        )
        await _pump(connection, lambda m: m.get("id") == 1, [], [])

        connection.send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "session/new",
                "params": {"cwd": str(Path.cwd()), "mcpServers": []},
            }
        )
        new = await _pump(connection, lambda m: m.get("id") == 2, [], [])
        session_id = new["result"]["sessionId"]

        connection.send(
            {
                "jsonrpc": "2.0",
                "id": 3,
                "method": "session/prompt",
                "params": {
                    "sessionId": session_id,
                    "prompt": [{"type": "text", "text": "slow"}],
                },
            }
        )
        await asyncio.sleep(0.05)
        loop = asyncio.get_running_loop()
        started = loop.time()
        connection.send(
            {
                "jsonrpc": "2.0",
                "method": "session/cancel",
                "params": {"sessionId": session_id},
            }
        )
        response = await _pump(
            connection, lambda m: m.get("id") == 3, [], [], timeout=2.0
        )
        elapsed = loop.time() - started

        assert response["result"]["stopReason"] == "cancelled"
        assert elapsed < 1.0
    finally:
        connection.eof()
        await asyncio.wait_for(server_task, timeout=5)


async def _initialize(connection: _Connection) -> None:
    connection.send(
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": 1, "clientCapabilities": {}},
        }
    )
    init = await _pump(connection, lambda m: m.get("id") == 1, [], [])
    assert init["result"]["agentCapabilities"]["loadSession"] is True


async def _new_acp_session(
    connection: _Connection,
    request_id: int,
    updates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    connection.send(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "session/new",
            "params": {"cwd": str(Path.cwd()), "mcpServers": []},
        }
    )
    return (
        await _pump(
            connection,
            lambda m: m.get("id") == request_id,
            updates if updates is not None else [],
            [],
        )
    )["result"]


async def _set_acp_mode(
    connection: _Connection,
    request_id: int,
    session_id: str,
    mode_id: str,
    updates: list[dict[str, Any]],
) -> dict[str, Any]:
    connection.send(
        {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "session/set_mode",
            "params": {"sessionId": session_id, "modeId": mode_id},
        }
    )
    return await _pump(connection, lambda m: m.get("id") == request_id, updates, [])


async def _drive_host_call(
    connection: _Connection,
    awaitable: Any,
    outgoing: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Run one adapter host call, answering any outbound JSON-RPC requests."""
    task = asyncio.create_task(awaitable)
    if outgoing is None:
        outgoing = []
    while not task.done():
        try:
            message = await connection.recv(timeout=0.2)
        except TimeoutError:
            break
        if message.get("method"):
            outgoing.append(message)
            result: dict[str, Any] = {}
            if message["method"] == "session/request_permission":
                result = {"outcome": {"outcome": "selected", "optionId": "allow_once"}}
            connection.send({"jsonrpc": "2.0", "id": message["id"], "result": result})
    await task
    return outgoing


async def test_acp_available_modes_and_set_mode() -> None:
    connection = _Connection()
    server = ACPServer(connection, connection, adapter_factory=_scripted_factory())
    server_task = asyncio.create_task(server.run())
    try:
        await _initialize(connection)
        updates: list[dict[str, Any]] = []
        first = await _new_acp_session(connection, 2, updates)
        session_id = first["sessionId"]
        assert first["modes"]["currentModeId"] == "build"
        assert [m["id"] for m in first["modes"]["availableModes"]] == [
            "build",
            "plan",
            "architect",
        ]
        assert [m["name"] for m in first["modes"]["availableModes"]] == [
            "Build",
            "Plan",
            "Architect",
        ]
        assert any(
            u.get("sessionUpdate") == "current_mode"
            and u.get("currentModeId") == "build"
            for u in updates
        )

        response = await _set_acp_mode(connection, 3, session_id, "plan", updates)
        assert response["result"] == {}
        assert updates[-1] == {
            "sessionUpdate": "current_mode",
            "currentModeId": "plan",
        }
        assert server._adapters[session_id].agent_mode == "plan"

        bad = await _set_acp_mode(connection, 4, session_id, "yolo", updates)
        assert bad["error"]["code"] == INVALID_PARAMS
        assert server._adapters[session_id].agent_mode == "plan"

        # Legacy aliases remain accepted and map onto build.
        await _set_acp_mode(connection, 5, session_id, "accept_edits", updates)
        assert updates[-1]["currentModeId"] == "build"
        assert server._adapters[session_id].agent_mode == "build"

        # Modes are per-session: a second session starts in build.
        await _set_acp_mode(connection, 6, session_id, "architect", updates)
        second = await _new_acp_session(connection, 7)
        assert second["modes"]["currentModeId"] == "build"
        assert server._adapters[second["sessionId"]].agent_mode == "build"
    finally:
        connection.eof()
        await asyncio.wait_for(server_task, timeout=5)


async def test_acp_plan_blocks_host_write_and_build_allows() -> None:
    connection = _Connection()
    server = ACPServer(connection, connection, adapter_factory=_scripted_factory())
    server_task = asyncio.create_task(server.run())
    try:
        await _initialize(connection)
        updates: list[dict[str, Any]] = []
        session = await _new_acp_session(connection, 2)
        session_id = session["sessionId"]
        adapter = server._adapters[session_id]
        adapter.set_client_capabilities({"fs": {"writeTextFile": True}})

        await _set_acp_mode(connection, 3, session_id, "plan", updates)
        outgoing_plan: list[dict[str, Any]] = []
        with pytest.raises(PermissionError, match="read-only"):
            await _drive_host_call(
                connection, adapter.write_text_file("a.py", "change"), outgoing_plan
            )
        # No permission request and no host fs callback in read-only mode.
        assert outgoing_plan == []

        await _set_acp_mode(connection, 4, session_id, "build", updates)
        outgoing = await _drive_host_call(
            connection, adapter.write_text_file("a.py", "change")
        )
        assert [m["method"] for m in outgoing] == [
            "session/request_permission",
            "fs/write_text_file",
        ]
        assert outgoing[1]["params"]["content"] == "change"
    finally:
        connection.eof()
        await asyncio.wait_for(server_task, timeout=5)
