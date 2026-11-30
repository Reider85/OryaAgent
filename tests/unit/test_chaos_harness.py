"""Unit tests for P-12 — the chaos harness contract and its kill-switch."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core import chaos
from app.core.config import clear_settings_cache, get_settings
from app.core.observability.spans import clear_span_buffer, get_span_buffer

_MANAGED_ENV_VARS = frozenset(
    {"CHAOS_ENABLED", "CHAOS_FAULTS", "CHAOS_LLM_DELAY_SECONDS"}
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    chaos.reset_harness()
    clear_span_buffer()
    yield
    chaos.reset_harness()
    clear_span_buffer()
    clear_settings_cache()


def _enable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ORYA_CHAOS_ENABLED", "true")
    clear_settings_cache()


def test_settings_defaults_are_inert():
    settings = get_settings()
    assert settings.chaos_enabled is False
    assert settings.chaos_faults == ""
    assert settings.chaos_llm_delay_seconds == 5.0


def test_kill_switch_off_means_no_injection():
    chaos.activate(chaos.ChaosFault.POSTGRES_DOWN)
    assert (
        chaos.maybe_fail(chaos.ChaosFault.POSTGRES_DOWN, OSError, "should not fire")
        is False
    )
    assert chaos.stats()["postgres_down"] == 0
    assert list(get_span_buffer()) == []


async def test_delay_is_a_noop_when_disabled():
    chaos.activate(chaos.ChaosFault.LLM_DELAY, delay_seconds=5)
    assert await chaos.maybe_delay(chaos.ChaosFault.LLM_DELAY) is False
    assert chaos.stats()["llm_delay"] == 0


def test_count_bounded_activation_auto_deactivates(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch)
    chaos.activate(chaos.ChaosFault.REDIS_FULL, count=2)
    for _ in range(2):
        with pytest.raises(OSError, match="full"):
            chaos.maybe_fail(chaos.ChaosFault.REDIS_FULL, OSError, "redis full")
    assert chaos.stats()["redis_full"] == 2
    assert chaos.active_faults() == ()
    assert chaos.maybe_fail(chaos.ChaosFault.REDIS_FULL, OSError, "redis full") is False


def test_chaos_scope_restores_previous_state(monkeypatch: pytest.MonkeyPatch):
    _enable(monkeypatch)
    chaos.activate(chaos.ChaosFault.ORIAHS_DOWN)
    with chaos.chaos_scope(chaos.ChaosFault.POSTGRES_DOWN):
        assert chaos.active_faults() == ("oriahs_down", "postgres_down")
    assert chaos.active_faults() == ("oriahs_down",)


async def test_env_fault_list_is_applied_once(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_CHAOS_ENABLED", "true")
    monkeypatch.setenv("ORYA_CHAOS_FAULTS", "oriahs_down, llm_delay, bogus")
    monkeypatch.setenv("ORYA_CHAOS_LLM_DELAY_SECONDS", "0")
    clear_settings_cache()

    assert chaos.activate_from_settings() == ("llm_delay", "oriahs_down")
    assert chaos.activate_from_settings() == ("llm_delay", "oriahs_down")
    assert await chaos.maybe_delay(chaos.ChaosFault.LLM_DELAY) is True
    assert chaos.stats()["llm_delay"] == 1
    assert chaos.active_faults() == ("llm_delay", "oriahs_down")


def test_unknown_fault_is_rejected():
    with pytest.raises(ValueError):
        chaos.activate("bogus")


def test_prod_warning_mentions_chaos(monkeypatch: pytest.MonkeyPatch):
    for name, value in (
        ("ORYA_ENV", "prod"),
        ("ORYA_AUTH_ENABLED", "true"),
        ("AUTH_SECRET_KEY", "test-secret-key-with-at-least-32-chars"),
        ("ORYA_RATE_LIMIT_ENABLED", "true"),
        ("CORS_ORIGINS", "https://example.test"),
        ("ORYA_CHAOS_ENABLED", "true"),
    ):
        monkeypatch.setenv(name, value)
    clear_settings_cache()
    warnings = get_settings().prod_warnings()
    assert any("ORYA_CHAOS_ENABLED" in warning for warning in warnings)
