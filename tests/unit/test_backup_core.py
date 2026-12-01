"""Unit tests for P-13 — logical backups, manifests, retention and restore."""

from __future__ import annotations

import json
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.core import backup
from app.core.config import Settings


class FakeRunner:
    """Runs pg_dump/pg_restore without a database or binaries."""

    def __init__(self, listing: bytes = b"TABLE public sessions\n") -> None:
        self.calls: list[tuple[list[str], dict[str, str] | None]] = []
        self.listing = listing

    def __call__(self, argv: list[str], *, env: dict[str, str] | None = None) -> bytes:
        self.calls.append((argv, env))
        if argv[0].endswith("pg_dump"):
            target = Path(argv[argv.index("--file") + 1])
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"PGDMP")
        if argv[0].endswith("pg_restore") and "--list" in argv:
            return self.listing
        return b""


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    memory = tmp_path / "memory"
    memory.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    l1 = tmp_path / "memory_l1.db"
    l1.write_bytes(b"sqlite-l1")
    (tmp_path / "orya_store.db").write_bytes(b"store")
    (memory / "PROJECT.md").write_text("project", encoding="utf-8")
    (memory / "LEARNED.md").write_text("learned", encoding="utf-8")
    (memory / "archive").mkdir()
    (memory / "archive" / "LEARNED_20260101.md").write_text("old", encoding="utf-8")
    (sessions / "abc.jsonl").write_text('{"event": 1}\n', encoding="utf-8")
    return Settings(
        _env_file=None,
        backup_dir=tmp_path / "backups",
        backup_enabled=True,
        backup_retention_days=30,
        memory_dir=memory,
        sessions_dir=sessions,
        backup_memory_l1_db=l1,
        database_url="postgresql://alice:s3cr3t@localhost:5432/orya",
    )


def test_create_backup_contains_dump_memory_l1_and_sessions(
    settings: Settings,
) -> None:
    info = backup.create_backup(settings=settings, runner=FakeRunner())
    assert info.has_pg_dump and info.files == 7
    assert info.path.is_file() and info.path.stat().st_size == info.size_bytes
    with tarfile.open(info.path, "r:gz") as tar:
        names = set(tar.getnames())
    assert {
        "db/postgres.dump",
        "memory/PROJECT.md",
        "memory/LEARNED.md",
        "memory/archive/LEARNED_20260101.md",
        "l1/memory_l1.db",
        "l1/orya_store.db",
        "sessions/abc.jsonl",
        "manifest.json",
    } == names
    sidecar = info.path.with_suffix(backup.ARCHIVE_SUFFIX + backup.SIDECAR_SUFFIX)
    assert sidecar.read_text(encoding="utf-8").startswith(info.sha256)


def test_create_backup_never_leaks_password_in_argv(settings: Settings) -> None:
    runner = FakeRunner()
    backup.create_backup(settings=settings, runner=runner)
    dump_call = next(call for call in runner.calls if call[0][0].endswith("pg_dump"))
    assert "s3cr3t" not in " ".join(dump_call[0])
    assert dump_call[1] is not None and dump_call[1]["PGPASSWORD"] == "s3cr3t"


def test_create_backup_obeys_kill_switch(settings: Settings) -> None:
    disabled = settings.model_copy(update={"backup_enabled": False})
    with pytest.raises(backup.BackupError, match="ORYA_BACKUP_ENABLED"):
        backup.create_backup(settings=disabled, runner=FakeRunner())


def test_verify_backup_detects_tampering(settings: Settings) -> None:
    info = backup.create_backup(settings=settings, runner=FakeRunner())
    assert backup.verify_backup(info.id, settings=settings, runner=FakeRunner()).ok
    sidecar = info.path.with_suffix(backup.ARCHIVE_SUFFIX + backup.SIDECAR_SUFFIX)
    sidecar.write_text("0" * 64 + "  tampered\n", encoding="utf-8")
    result = backup.verify_backup(info.id, settings=settings, runner=FakeRunner())
    assert not result.ok
    assert any("SHA-256" in issue for issue in result.issues)


def test_verify_backup_checks_member_checksums(settings: Settings) -> None:
    info = backup.create_backup(settings=settings, runner=FakeRunner())
    members: dict[str, bytes] = {}
    with tarfile.open(info.path, "r:gz") as tar:
        for member in tar.getmembers():
            source = tar.extractfile(member)
            members[member.name] = source.read() if source else b""
        manifest = json.loads(members["manifest.json"])
    manifest["files"][0]["sha256"] = "0" * 64
    manifest["id"] = "tampered"
    rewritten = info.path.with_name("tampered.tar.gz")
    with tarfile.open(rewritten, "w:gz") as tar:
        for name, data in members.items():
            payload = json.dumps(manifest).encode() if name == "manifest.json" else data
            item = tarfile.TarInfo(name)
            item.size = len(payload)
            tar.addfile(item, __import__("io").BytesIO(payload))
    sidecar = rewritten.with_suffix(backup.ARCHIVE_SUFFIX + backup.SIDECAR_SUFFIX)
    sidecar.write_text(
        f"{backup._sha256(rewritten)}  tampered.tar.gz\n", encoding="utf-8"
    )
    backup_info = backup._archive_info(rewritten)
    assert backup_info is not None
    result = backup.verify_backup(backup_info.id, settings=settings)
    assert not result.ok
    assert any("checksum mismatch" in issue for issue in result.issues)


def test_restore_defaults_to_staging(settings: Settings) -> None:
    info = backup.create_backup(settings=settings, runner=FakeRunner())
    (settings.memory_dir / "PROJECT.md").write_text("LIVE", encoding="utf-8")
    result = backup.restore_backup(info.id, settings=settings, runner=FakeRunner())
    assert result.ok and not result.applied
    assert (result.staging_dir / "memory" / "PROJECT.md").is_file()
    assert (settings.memory_dir / "PROJECT.md").read_text(encoding="utf-8") == "LIVE"


def test_restore_force_applies_and_creates_safety_backup(settings: Settings) -> None:
    info = backup.create_backup(settings=settings, runner=FakeRunner())
    (settings.memory_dir / "PROJECT.md").write_text("LIVE", encoding="utf-8")
    result = backup.restore_backup(
        info.id, settings=settings, runner=FakeRunner(), force=True
    )
    assert result.ok and result.applied and result.safety_backup
    assert (settings.memory_dir / "PROJECT.md").read_text(encoding="utf-8") == "project"
    assert (settings.backup_memory_l1_db).read_bytes() == b"sqlite-l1"


def test_unsafe_archive_member_is_rejected(settings: Settings, tmp_path: Path) -> None:
    archive = tmp_path / "evil.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        payload = b"pwned"
        member = tarfile.TarInfo("../escape.txt")
        member.size = len(payload)
        import io

        tar.addfile(member, io.BytesIO(payload))
    with tarfile.open(archive, "r:gz") as tar:
        with pytest.raises(backup.BackupError, match="unsafe archive path"):
            backup._safe_extract(tar, tmp_path / "dest")


def test_prune_keeps_newest_and_deletes_old(settings: Settings, monkeypatch) -> None:
    class FakeDateTime:
        current = datetime(2026, 1, 10, tzinfo=UTC)

        @classmethod
        def now(cls, tz=None):
            return cls.current

        @classmethod
        def fromisoformat(cls, text):
            return datetime.fromisoformat(text)

    monkeypatch.setattr(backup, "datetime", FakeDateTime)
    oldest = backup.create_backup(settings=settings, runner=FakeRunner())
    FakeDateTime.current = datetime(2026, 1, 11, tzinfo=UTC)
    backup.create_backup(settings=settings, runner=FakeRunner())
    FakeDateTime.current = datetime(2026, 1, 12, tzinfo=UTC)
    result = backup.prune_backups(settings=settings, days=1)
    assert result.deleted == (oldest.id,)
    assert not oldest.path.exists()


def test_stats_reset_and_failure_counter(settings: Settings) -> None:
    backup.reset_backup_stats()
    backup.create_backup(settings=settings, runner=FakeRunner())
    with pytest.raises(backup.BackupError):
        disabled = settings.model_copy(update={"backup_enabled": False})
        backup.create_backup(settings=disabled, runner=FakeRunner())
    stats = backup.get_backup_stats()
    assert stats["create"] == 2 and stats["failure"] == 1
    assert stats["bytes_written"] > 0 and stats["last_success_ts"] > 0
    backup.reset_backup_stats()
    assert backup.get_backup_stats()["create"] == 0
