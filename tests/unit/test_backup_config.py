"""Unit tests for P-13 backup settings and the L1 path seam."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
import yaml

from app.core.config import Settings, clear_settings_cache, get_settings


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_") or name in {
            "DATABASE_URL",
            "REDIS_URL",
            "AWS_ACCESS_KEY_ID",
        }:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


def test_backup_defaults() -> None:
    settings = Settings(_env_file=None)
    assert settings.backup_dir == Path.home() / ".orya" / "backups"
    assert settings.backup_enabled is True
    assert settings.backup_retention_days == 30
    assert settings.backup_archive_retention_days == 90
    assert settings.backup_s3_enabled is False
    assert settings.backup_s3_bucket == "orya-backups"
    assert settings.backup_s3_prefix == "orya"
    assert settings.backup_memory_l1_db == Path("memory_l1.db")


def test_backup_env_overrides(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("ORYA_BACKUP_DIR", str(tmp_path / "archives"))
    monkeypatch.setenv("ORYA_BACKUP_ENABLED", "false")
    monkeypatch.setenv("ORYA_BACKUP_RETENTION_DAYS", "7")
    monkeypatch.setenv("ORYA_BACKUP_ARCHIVE_RETENTION_DAYS", "14")
    monkeypatch.setenv("ORYA_BACKUP_S3_ENABLED", "true")
    monkeypatch.setenv("ORYA_BACKUP_S3_BUCKET", "prod-backups")
    monkeypatch.setenv("ORYA_BACKUP_S3_PREFIX", "prod")
    monkeypatch.setenv("ORYA_MEMORY_L1_DB", str(tmp_path / "l1.db"))
    settings = get_settings()
    assert settings.backup_dir == tmp_path / "archives"
    assert settings.backup_enabled is False
    assert settings.backup_retention_days == 7
    assert settings.backup_archive_retention_days == 14
    assert settings.backup_s3_enabled is True
    assert settings.backup_s3_bucket == "prod-backups"
    assert settings.backup_s3_prefix == "prod"
    assert settings.backup_memory_l1_db == tmp_path / "l1.db"


def test_backup_yaml_fallback(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text(
        yaml.safe_dump(
            {
                "backup": {
                    "dir": str(tmp_path / "yaml-backups"),
                    "retention_days": 45,
                    "memory_l1_db": str(tmp_path / "yaml-l1.db"),
                }
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    settings = get_settings()
    assert settings.backup_dir == tmp_path / "yaml-backups"
    assert settings.backup_retention_days == 45
    assert settings.backup_memory_l1_db == tmp_path / "yaml-l1.db"


def test_prod_warnings_mention_backup_gaps() -> None:
    settings = Settings(
        _env_file=None,
        app_env="prod",
        auth_enabled=True,
        auth_secret_key="a" * 40,
        rate_limit_enabled=True,
        cors_origins="https://example.com",
        backup_enabled=False,
    )
    warnings = settings.prod_warnings()
    assert any("ORYA_BACKUP_ENABLED" in item for item in warnings)
    assert any("ORYA_BACKUP_S3_ENABLED" in item for item in warnings)


async def test_get_sqlite_store_uses_configured_l1_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import app.core.memory.sqlitestore as store_mod

    captured: dict[str, object] = {}

    class FakeStore:
        def __init__(self, db_path=None, encryption_key=None):
            captured["db_path"] = db_path

        async def initialize(self):
            captured["initialized"] = True

    monkeypatch.setattr(store_mod, "_sqlite_store", None)
    monkeypatch.setattr(store_mod, "SQLiteStore", FakeStore)
    monkeypatch.setenv("ORYA_MEMORY_L1_DB", str(tmp_path / "custom.db"))
    clear_settings_cache()

    result = await store_mod.get_sqlite_store()
    assert isinstance(result, FakeStore)
    assert captured["db_path"] == tmp_path / "custom.db"
    assert captured["initialized"] is True

    monkeypatch.setattr(store_mod, "_sqlite_store", None)
    clear_settings_cache()
