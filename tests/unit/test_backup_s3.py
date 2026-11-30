"""Unit tests for the P-13 S3 cold-archive seam (no boto3/network needed)."""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from app.core import backup
from app.core.config import Settings


class FakeS3:
    def __init__(self, objects: list[dict] | None = None) -> None:
        self.uploaded: list[tuple[str, str, str]] = []
        self.deleted: list[str] = []
        self.objects = objects or []

    def upload_file(self, filename: str, bucket: str, key: str) -> None:
        self.uploaded.append((filename, bucket, key))

    def list_objects_v2(self, **kwargs):
        return {"Contents": self.objects, "IsTruncated": False}

    def delete_objects(self, Bucket: str, Delete: dict) -> None:
        self.deleted.extend(obj["Key"] for obj in Delete["Objects"])


class FakeRunner:
    def __call__(self, argv: list[str], *, env=None) -> bytes:
        if argv[0].endswith("pg_dump"):
            Path(argv[argv.index("--file") + 1]).write_bytes(b"PGDMP")
        return b""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    memory = tmp_path / "memory"
    memory.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    l1 = tmp_path / "memory_l1.db"
    l1.write_bytes(b"l1")
    (memory / "PROJECT.md").write_text("p", encoding="utf-8")
    return Settings(
        _env_file=None,
        backup_dir=tmp_path / "backups",
        backup_enabled=True,
        backup_s3_enabled=True,
        backup_s3_bucket="test-bucket",
        backup_s3_prefix="prod",
        backup_archive_retention_days=90,
        memory_dir=memory,
        sessions_dir=sessions,
        backup_memory_l1_db=l1,
        database_url="postgresql://u:p@localhost/db",
    )


def test_archive_uploads_newest_backup_and_old_sessions(
    settings: Settings, tmp_path: Path
) -> None:
    info = backup.create_backup(settings=settings, runner=FakeRunner())
    old = settings.sessions_dir / "old.jsonl"
    old.write_text("{}\n", encoding="utf-8")
    stale = time.time() - 100 * 86400
    os.utime(old, (stale, stale))
    recent = settings.sessions_dir / "recent.jsonl"
    recent.write_text("{}\n", encoding="utf-8")
    client = FakeS3()
    result = backup.archive_to_s3(settings=settings, client=client)
    keys = list(result.uploaded)
    assert f"prod/backups/{info.path.name}" in keys
    assert "prod/sessions/old.jsonl" in keys
    assert "prod/sessions/recent.jsonl" not in keys
    assert all(bucket == "test-bucket" for _, bucket, _ in client.uploaded)


def test_archive_requires_kill_switch(settings: Settings) -> None:
    disabled = settings.model_copy(update={"backup_s3_enabled": False})
    with pytest.raises(backup.BackupError, match="ORYA_BACKUP_S3_ENABLED"):
        backup.archive_to_s3(settings=disabled, client=FakeS3())


def test_archive_missing_boto3_is_readable(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(name):
        raise ImportError(name)

    monkeypatch.setattr(backup.importlib, "import_module", fail)
    with pytest.raises(backup.BackupError, match="boto3 is not installed"):
        backup.archive_to_s3(settings=settings)


def test_prune_s3_deletes_only_expired_objects(settings: Settings) -> None:
    old = datetime.now(UTC) - timedelta(days=100)
    recent = datetime.now(UTC)
    client = FakeS3(
        [
            {"Key": "prod/backups/old.tar.gz", "LastModified": old},
            {"Key": "prod/backups/new.tar.gz", "LastModified": recent},
        ]
    )
    result = backup.prune_s3_archives(settings=settings, client=client)
    assert result.deleted == ("prod/backups/old.tar.gz",)
