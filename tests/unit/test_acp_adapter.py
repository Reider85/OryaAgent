"""Unit tests for the P-30 ACP adapter helpers and P-44 mode gate."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from app.acp import adapter as acp_adapter
from app.acp.adapter import (
    ACPSessionAdapter,
    extract_prompt_text,
    final_plan,
    initial_plan,
    permission_options,
    select_permission_option,
    tool_kind,
)
from app.acp.metrics import get_acp_stats, reset_acp_stats
from app.core.agent import PendingInterrupt
from app.core.config import clear_settings_cache
from app.core.permissions import PermissionConfig, PermissionPolicy


@pytest.fixture(autouse=True)
def _isolated_acp_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Keep repo .env and inherited ORYA_* out of policy defaults."""
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


def test_tool_kind_mapping() -> None:
    assert tool_kind("read") == "read"
    assert tool_kind("write") == "edit"
    assert tool_kind("edit") == "edit"
    assert tool_kind("bash") == "execute"
    assert tool_kind("git") == "execute"
    assert tool_kind("grep") == "search"
    assert tool_kind("web_fetch") == "fetch"
    assert tool_kind("todo_write") == "think"
    assert tool_kind("todo_read") == "read"
    assert tool_kind("task") == "think"
    assert tool_kind("mystery") == "other"


def test_permission_options_are_fresh_copies() -> None:
    first = permission_options()
    first[0]["optionId"] = "mutated"
    assert permission_options()[0]["optionId"] == "allow_once"
    kinds = {option["kind"] for option in permission_options()}
    assert {"allow_once", "allow_always", "reject_once"} <= kinds


def test_select_permission_option_variants() -> None:
    selected = {"outcome": {"outcome": "selected", "optionId": "allow_always"}}
    assert select_permission_option(selected) == "allow_always"
    assert select_permission_option({"optionId": "reject_once"}) == "reject_once"
    assert select_permission_option("allow_once") == "allow_once"
    assert select_permission_option({"outcome": {"outcome": "cancelled"}}) == ""
    assert select_permission_option(None) == ""


def test_extract_prompt_text_with_embedded_resource() -> None:
    blocks = [
        {"type": "text", "text": "look at this"},
        {"type": "resource", "resource": {"uri": "file://x", "text": "body"}},
        {"type": "image", "mimeType": "image/png", "data": "..."},
    ]
    assert extract_prompt_text(blocks) == "look at this\nbody"
    assert extract_prompt_text("plain") == "plain"
    assert extract_prompt_text([]) == ""


def test_plan_entries() -> None:
    assert [entry["status"] for entry in initial_plan()] == [
        "in_progress",
        "pending",
        "pending",
    ]
    assert all(entry["status"] == "completed" for entry in final_plan("ok"))
    assert all(entry["status"] == "completed" for entry in final_plan("error"))


def test_translate_plan_event(tmp_path: Path) -> None:
    adapter = ACPSessionAdapter("s-plan", tmp_path, graph=object())
    updates = adapter._translate(
        "plan",
        {
            "entries": [
                {"content": "step 1", "status": "in_progress", "priority": "high"},
                {"content": "step 2", "status": "pending", "priority": "low"},
            ],
            "source": "todo_write",
        },
    )
    assert updates == [
        {
            "sessionUpdate": "plan",
            "entries": [
                {"content": "step 1", "status": "in_progress", "priority": "high"},
                {"content": "step 2", "status": "pending", "priority": "low"},
            ],
        }
    ]


def test_translate_token_and_tool_events(tmp_path: Path) -> None:
    reset_acp_stats()
    adapter = ACPSessionAdapter("s-1", tmp_path, graph=object())
    token = adapter._translate("token", {"content": "hello"})
    assert token == [
        {
            "sessionUpdate": "agent_message_chunk",
            "content": {"type": "text", "text": "hello"},
        }
    ]
    assert get_acp_stats()["message_chunks"] == 1

    started = adapter._translate(
        "tool_start",
        {"run_id": "run-1", "tool": "edit", "args": {"path": "a.py"}},
    )
    assert started[0]["sessionUpdate"] == "tool_call"
    assert started[0]["kind"] == "edit"
    assert started[0]["status"] == "in_progress"

    finished = adapter._translate(
        "tool_end", {"run_id": "run-1", "tool": "edit", "output": "ok"}
    )
    assert finished[0]["status"] == "completed"
    failed = adapter._translate(
        "tool_end", {"run_id": "run-1", "tool": "edit", "output": "Error: nope"}
    )
    assert failed[0]["status"] == "failed"

    # P-17: explicit partial/final labels map onto ACP progress/completed.
    partial = adapter._translate(
        "tool_progress",
        {"tool": "reindex_codebase", "message": "1/2", "label": "partial"},
    )
    assert partial[0]["status"] == "in_progress"
    final_progress = adapter._translate(
        "tool_progress",
        {"tool": "reindex_codebase", "message": "done", "label": "final"},
    )
    assert final_progress[0]["status"] == "completed"


async def test_ask_permission_fail_closed_without_host(tmp_path: Path) -> None:
    reset_acp_stats()
    adapter = ACPSessionAdapter("s-2", tmp_path, graph=object())
    decision = await adapter._ask_permission(
        PendingInterrupt(tool="write", args={"path": "a.py"}, reason="strict")
    )
    assert decision == "deny"
    assert get_acp_stats()["permissions"]["deny"] == 1


async def test_ask_permission_maps_allow_once(tmp_path: Path) -> None:
    reset_acp_stats()

    async def _client_call(method: str, params: dict, timeout: float) -> dict:
        assert method == "session/request_permission"
        assert params["toolCall"]["title"] == "write"
        return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}

    adapter = ACPSessionAdapter(
        "s-3", tmp_path, graph=object(), client_call=_client_call
    )
    decision = await adapter._ask_permission(
        PendingInterrupt(tool="write", args={}, reason="strict")
    )
    assert decision == "approve"
    assert get_acp_stats()["permissions"]["allow"] == 1


async def test_ask_permission_unknown_option_denies(tmp_path: Path) -> None:
    reset_acp_stats()

    async def _client_call(method: str, params: dict, timeout: float) -> dict:
        return {"outcome": {"outcome": "selected", "optionId": "nope"}}

    adapter = ACPSessionAdapter(
        "s-4", tmp_path, graph=object(), client_call=_client_call
    )
    decision = await adapter._ask_permission(
        PendingInterrupt(tool="write", args={}, reason="strict")
    )
    assert decision == "deny"


async def test_read_text_file_uses_host_callback(tmp_path: Path) -> None:
    calls: list[str] = []

    async def _client_call(method: str, params: dict, timeout: float) -> dict:
        calls.append(method)
        return {"content": "hello"} if method == "fs/read_text_file" else {}

    adapter = ACPSessionAdapter(
        "s-5", tmp_path, graph=object(), client_call=_client_call
    )
    adapter.set_client_capabilities({"fs": {"readTextFile": True}})

    assert await adapter.read_text_file("a.py") == "hello"
    assert calls == ["fs/read_text_file"]


async def test_write_text_file_denied_without_host(tmp_path: Path) -> None:
    adapter = ACPSessionAdapter("s-6", tmp_path, graph=object())
    adapter.set_client_capabilities({"fs": {"writeTextFile": True}})

    with pytest.raises(PermissionError):
        await adapter.write_text_file("a.py", "x")


async def test_write_text_file_host_callback_after_permission(tmp_path: Path) -> None:
    calls: list[str] = []

    async def _client_call(method: str, params: dict, timeout: float) -> dict:
        calls.append(method)
        if method == "session/request_permission":
            return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}
        return {}

    adapter = ACPSessionAdapter(
        "s-7", tmp_path, graph=object(), client_call=_client_call
    )
    adapter.set_client_capabilities({"fs": {"writeTextFile": True}})

    await adapter.write_text_file("a.py", "x")
    assert calls == ["session/request_permission", "fs/write_text_file"]


# --- P-44: per-session agent mode --------------------------------------------


def test_agent_mode_defaults_to_build_and_set_agent_mode_preserves_policy(
    tmp_path: Path,
) -> None:
    policy = PermissionPolicy("strict", config=PermissionConfig.default())
    adapter = ACPSessionAdapter("s-mode", tmp_path, graph=object(), policy=policy)
    assert adapter.agent_mode == "build"
    assert adapter._policy is policy

    adapter.set_agent_mode("plan")
    assert adapter.agent_mode == "plan"
    assert isinstance(adapter._policy, PermissionPolicy)
    assert adapter._policy.agent_mode == "plan"
    assert adapter._policy.mode == "strict"  # permission policy axis untouched
    assert adapter._policy.config is policy.config
    assert adapter._graph is None  # next prompt rebuilds with the read-only filter

    with pytest.raises(ValueError):
        adapter.set_agent_mode("yolo")
    assert adapter.agent_mode == "plan"

    with pytest.raises(ValueError):
        ACPSessionAdapter("s-bad", tmp_path, agent_mode="yolo")


@pytest.mark.parametrize("mode", ["plan", "architect"])
async def test_read_only_mode_denies_host_write_and_terminal(
    tmp_path: Path, mode: str
) -> None:
    calls: list[str] = []

    async def _client_call(method: str, params: dict, timeout: float) -> dict:
        calls.append(method)
        return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}

    policy = PermissionPolicy("permissive", mode, config=PermissionConfig.default())
    # Session allowlist / permissive policy must not bypass the mode gate.
    policy._session_allowed.update({"write", "bash"})
    adapter = ACPSessionAdapter(
        "s-ro", tmp_path, graph=object(), policy=policy, client_call=_client_call
    )
    adapter.set_client_capabilities({"fs": {"writeTextFile": True}, "terminal": True})

    with pytest.raises(PermissionError, match="read-only"):
        await adapter.write_text_file("a.py", "x")
    with pytest.raises(PermissionError, match="read-only"):
        await adapter.terminal_run("echo hi")
    assert calls == []


async def test_build_mode_restores_host_write_after_switch(tmp_path: Path) -> None:
    calls: list[str] = []

    async def _client_call(method: str, params: dict, timeout: float) -> dict:
        calls.append(method)
        if method == "session/request_permission":
            return {"outcome": {"outcome": "selected", "optionId": "allow_once"}}
        return {}

    adapter = ACPSessionAdapter(
        "s-switch", tmp_path, graph=object(), client_call=_client_call
    )
    adapter.set_client_capabilities({"fs": {"writeTextFile": True}})
    adapter.set_agent_mode("plan")
    with pytest.raises(PermissionError):
        await adapter.write_text_file("a.py", "x")

    adapter.set_agent_mode("build")
    await adapter.write_text_file("a.py", "x")
    assert calls == ["session/request_permission", "fs/write_text_file"]


async def test_ensure_graph_passes_current_agent_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    def _fake_build_session_graph(_thread_id: Any, _checkpointer: Any, **kwargs: Any):
        seen.append(kwargs["agent_mode"])
        return object()

    monkeypatch.setattr(acp_adapter, "build_session_graph", _fake_build_session_graph)
    policy = PermissionPolicy("strict", config=PermissionConfig.default())
    adapter = ACPSessionAdapter(
        "s-graph", tmp_path, checkpointer=object(), policy=policy
    )
    assert await adapter._ensure_graph() is not None
    adapter.set_agent_mode("architect")
    assert await adapter._ensure_graph() is not None
    assert seen == ["build", "architect"]
