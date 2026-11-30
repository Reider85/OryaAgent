"""Integration P-13: real pg_dump/verify against a local Postgres (self-skipping)."""

from __future__ import annotations

import os
import shutil
import socket
from pathlib import Path
from urllib.parse import urlsplit

import pytest

from app.core import backup
from app.core.config import Settings

pytestmark = pytest.mark.skipif(
    shutil.which("pg_dump") is None or shutil.which("pg_restore") is None,
    reason="pg_dump/pg_restore are not installed — run `make db-up` with postgresql-client",
)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    dsn = os.environ.get(
        "DATABASE_URL", "postgresql://orya:orya_password@localhost:5435/orya_sessions"
    )
    parsed = urlsplit(dsn)
    host = parsed.hostname or "localhost"
    port = parsed.port or 5432
    try:
        with socket.create_connection((host, port), timeout=2):
            pass
    except OSError:
        pytest.skip("PostgreSQL not reachable — run `make db-up` first")
    memory = tmp_path / "memory"
    memory.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    l1 = tmp_path / "memory_l1.db"
    l1.write_bytes(b"sqlite")
    (memory / "PROJECT.md").write_text("integration", encoding="utf-8")
    return Settings(
        _env_file=None,
        database_url=dsn,
        backup_dir=tmp_path / "backups",
        backup_enabled=True,
        memory_dir=memory,
        sessions_dir=sessions,
        backup_memory_l1_db=l1,
    )


def test_real_dump_verify_and_list(settings: Settings) -> None:
    created = backup.create_backup(settings=settings)
    assert created.has_pg_dump and created.path.stat().st_size > 0
    result = backup.verify_backup(created.id, settings=settings)
    assert result.ok, result.issues
    assert [item.id for item in backup.list_backups(settings=settings)] == [created.id]
    assert backup.prune_backups(settings=settings, days=1).deleted == ()
