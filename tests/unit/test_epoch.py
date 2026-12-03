"""Tests for P-09 — context epoch: fingerprint, invalidation, live prompt seam."""

from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.cache import MemoryCache, get_cache, set_cache
from app.core.config import clear_settings_cache
from app.core.epoch import (
    EPOCH_CACHE_PREFIX,
    ContextEpoch,
    ContextEpochManager,
    TurnEpoch,
    epoch_components,
    epoch_fingerprint,
    epoch_index_path,
    epoch_span_context,
    get_epoch_manager,
    peek_epoch_attrs,
    peek_turn_epoch,
    prepare_turn_epoch,
    prompt_prefix_key,
    reset_epoch_manager,
)
from app.core.prompt import build_system_prompt


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox config/cache and stub the optional skill registry."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"CONTEXT_EPOCH_ENABLED"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_MEMORY_DIR", str(tmp_path / "memory"))
    clear_settings_cache()
    set_cache(MemoryCache())
    reset_epoch_manager()

    registry = SimpleNamespace(list_skills=lambda: [])
    monkeypatch.setattr(
        "app.core.skills.get_skill_registry", lambda: _FakeAwaitable(registry)
    )
    yield
    set_cache(None)
    reset_epoch_manager()
    clear_settings_cache()


class _FakeAwaitable:
    def __init__(self, value: Any) -> None:
        self.value = value

    def __await__(self):
        async def _value():
            return self.value

        return _value().__await__()


def _components(version: str = "v1") -> dict[str, Any]:
    return {
        "prompt": {"schema": "v1", "configured": version, "variant": ""},
        "tools": [{"name": "read"}],
        "skills": [],
        "memory": {"PROJECT.md": [1, 10]},
    }


def test_fingerprint_is_stable_and_changes_with_version():
    assert epoch_fingerprint(_components()) == epoch_fingerprint(_components())
    assert epoch_fingerprint(_components()) != epoch_fingerprint(_components("v2"))


async def test_epoch_components_cover_tools_skills_and_memory():
    from app.core.memory import get_md_store

    store = get_md_store()
    (store.memory_dir / "LEARNED.md").write_text("learned", encoding="utf-8")

    base = await epoch_components(tools=[])
    assert base["tools"] == []
    assert base["skills"] == []
    assert "LEARNED.md" in base["memory"] and base["memory"]["LEARNED.md"]

    (store.memory_dir / "LEARNED.md").write_text("changed", encoding="utf-8")
    changed = await epoch_components(tools=[])
    assert changed["memory"] != base["memory"]


async def test_ensure_bumps_generation_and_invalidates_prefixes():
    cache = get_cache()
    manager = ContextEpochManager(cache)
    await cache.set("stale-prefix", "body", path=epoch_index_path("thread-1"))

    first, changed = await manager.ensure("thread-1", _components())
    assert changed is True
    assert first.generation == 1 and first.reason == "initial"
    assert await cache.get("stale-prefix") is None

    same, changed = await manager.ensure("thread-1", _components())
    assert changed is False
    assert same.id == first.id

    second, changed = await manager.ensure("thread-1", _components("v2"))
    assert changed is True
    assert second.generation == 2 and second.reason == "prompt_version"
    assert manager.get_stats()["epochs_total"] == {"initial": 1, "prompt_version": 1}


async def test_reason_reflects_tools_skills_and_memory():
    manager = ContextEpochManager(get_cache())
    base, _ = await manager.ensure("thread-2", _components())
    assert base.generation == 1

    tools = _components()
    tools["tools"] = [{"name": "read"}, {"name": "oriahs_search"}]
    _, changed = await manager.ensure("thread-2", tools)
    assert changed

    skills = dict(tools)
    skills["skills"] = [{"name": "review", "version": "1.0", "active": True}]
    _, changed = await manager.ensure("thread-2", skills)
    assert changed

    memory = dict(skills)
    memory["memory"] = {"PROJECT.md": [2, 10]}
    _, changed = await manager.ensure("thread-2", memory)
    assert changed

    stats = manager.get_stats()["epochs_total"]
    assert stats["tools"] == 1 and stats["skills"] == 1 and stats["memory"] == 1


async def test_prepare_turn_epoch_reuses_the_stable_prefix():
    first = await prepare_turn_epoch(thread_id="thread-3", tools=[])
    assert first.cache_hit is False
    assert first.epoch.generation == 1
    assert first.cache_key == prompt_prefix_key(
        first.stable_prefix, "", "", first.epoch.id
    )
    assert get_cache().get is not None

    second = await prepare_turn_epoch(thread_id="thread-3", tools=[])
    assert second.cache_hit is True
    assert second.stable_prefix == first.stable_prefix
    assert get_epoch_manager().get_stats()["cache_hits"] == 1

    bumped = await prepare_turn_epoch(
        thread_id="thread-3", tools=[], prompt_version="v2"
    )
    assert bumped.cache_hit is False
    assert bumped.epoch.generation == 2
    assert bumped.epoch.reason == "prompt_version"


async def test_kill_switch_restores_the_original_path(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_CONTEXT_EPOCH_ENABLED", "false")
    clear_settings_cache()

    epoch = await prepare_turn_epoch(thread_id="thread-4", tools=[])
    assert epoch.epoch.generation == 0
    assert epoch.epoch.reason == "disabled"
    assert epoch.cache_key == ""
    assert await get_cache().get(f"{EPOCH_CACHE_PREFIX}:thread-4") is None


def test_span_context_stages_epoch_attributes():
    epoch = TurnEpoch(
        epoch=ContextEpoch("thread-5", 3, "abc", "tools", {}),
        stable_prefix="stable",
        cache_key="key",
        cache_hit=True,
    )
    assert peek_turn_epoch() is None
    with epoch_span_context(epoch):
        attrs = peek_epoch_attrs() or {}
        assert attrs["context.epoch"] == "000003-abc"
        assert attrs["context.epoch_reason"] == "tools"
        assert attrs["context.epoch_generation"] == 3
        assert attrs["llm.call.cache_hit"] is True
        assert peek_turn_epoch() is epoch
    assert peek_epoch_attrs() is None
    assert peek_turn_epoch() is None


def test_build_system_prompt_uses_the_bound_epoch(monkeypatch: pytest.MonkeyPatch):
    epoch = TurnEpoch(
        epoch=ContextEpoch("thread-6", 1, "abc", "initial", {}),
        stable_prefix="CACHED STABLE PREFIX",
        cache_key="key",
        cache_hit=True,
    )
    monkeypatch.setattr(
        "app.core.prompt._git_status_line", lambda workspace=None: "?? dirty"
    )
    with epoch_span_context(epoch):
        content = build_system_prompt({"messages": []}, [])[0].content
    assert content.startswith("CACHED STABLE PREFIX\n\n")
    assert "Git status:\n?? dirty" in content


async def test_epoch_components_include_agents_md_signatures(monkeypatch):
    async def fake_signatures() -> list[list[Any]]:
        return [["AGENTS.md", 123, 10]]

    monkeypatch.setattr("app.core.agents_md.api.agents_md_signatures", fake_signatures)

    components = await epoch_components(tools=[])

    assert components["agents_md"] == [["AGENTS.md", 123, 10]]
