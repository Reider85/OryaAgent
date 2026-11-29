"""Unit tests for P-06 — per-tenant policy resolution (env > YAML > defaults)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache
from app.core.tenants import get_tenant_policy

_TENANT = "33333333-3333-3333-3333-333333333333"


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {"RLS_ENABLED", "TENANT_POLICIES"}:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


def test_default_policy_has_no_overrides():
    policy = get_tenant_policy(_TENANT)
    assert policy.tenant_id == _TENANT
    assert policy.rate_limit_rpm is None
    assert policy.rate_limit_learn_rpm is None
    assert policy.daily_budget_usd is None
    assert policy.allowed_models == ()


def test_yaml_tenants_block_is_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    (tmp_path / "config.yaml").write_text(
        f"tenants:\n  {_TENANT}:\n    rate_limit_rpm: 7\n"
        "    daily_budget_usd: 2.5\n"
        "    allowed_models: [claude-haiku-3.5]\n",
        encoding="utf-8",
    )
    policy = get_tenant_policy(_TENANT)
    assert policy.rate_limit_rpm == 7
    assert policy.daily_budget_usd == 2.5
    assert policy.allowed_models == ("claude-haiku-3.5",)


def test_env_json_overrides_yaml(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    (tmp_path / "config.yaml").write_text(
        f"tenants:\n  {_TENANT}:\n    rate_limit_rpm: 7\n", encoding="utf-8"
    )
    monkeypatch.setenv(
        "ORYA_TENANT_POLICIES",
        f'{{"{_TENANT}": {{"rate_limit_rpm": 11, "daily_budget_usd": 4}}}}',
    )
    clear_settings_cache()
    policy = get_tenant_policy(_TENANT)
    assert policy.rate_limit_rpm == 11
    assert policy.daily_budget_usd == 4


def test_invalid_entries_are_ignored(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv(
        "ORYA_TENANT_POLICIES",
        f'{{"{_TENANT}": {{"rate_limit_rpm": "oops", "daily_budget_usd": -1, '
        '"allowed_models": 42}}}',
    )
    clear_settings_cache()
    policy = get_tenant_policy(_TENANT)
    assert policy.rate_limit_rpm is None
    assert policy.daily_budget_usd is None
    assert policy.allowed_models == ()


def test_invalid_json_does_not_crash(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_TENANT_POLICIES", "not-json")
    clear_settings_cache()
    assert get_tenant_policy(_TENANT).rate_limit_rpm is None
