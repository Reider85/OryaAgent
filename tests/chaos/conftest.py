"""Shared sandbox for chaos postcondition tests (P-12).

Every fault is opt-in and process-local, so the suite must start from a clean
settings cache, harness state, span buffer and degraded singletons. The
kill-switch is enabled here because the scenarios deliberately inject faults;
outside this directory it stays off.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

import app.db as db
from app.core import chaos as chaos_module
from app.core.agent import reset_memory_saver
from app.core.cache import set_cache
from app.core.config import clear_settings_cache
from app.core.cost_tracker import set_cost_store
from app.core.observability.spans import clear_span_buffer

_MANAGED_ENV_VARS = frozenset(
    {
        "CHAOS_ENABLED",
        "CHAOS_FAULTS",
        "CHAOS_LLM_DELAY_SECONDS",
        "DATABASE_URL",
        "DATABASE_POOL_SIZE",
        "DATABASE_MAX_OVERFLOW",
        "REDIS_URL",
        "CACHE_BACKEND",
        "COST_ROUTER_ENABLED",
        "ORYA_COST_ROUTER_ENABLED",
        "ORYA_LLM_RETRY_ATTEMPTS",
        "ORYA_LLM_RETRY_BACKOFF_SECONDS",
    }
)


@pytest.fixture(autouse=True)
def isolated_chaos(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in _MANAGED_ENV_VARS:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    monkeypatch.setenv("ORYA_CHAOS_ENABLED", "true")
    clear_settings_cache()
    chaos_module.reset_harness()
    clear_span_buffer()
    reset_memory_saver()
    set_cache(None)
    set_cost_store(None)
    db._pool = None
    db._pool_loop = None
    db._tenant_pool = None
    yield
    chaos_module.reset_harness()
    clear_span_buffer()
    reset_memory_saver()
    set_cache(None)
    set_cost_store(None)
    db._pool = None
    db._pool_loop = None
    db._tenant_pool = None
    clear_settings_cache()
