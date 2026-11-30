"""E2E P-13: a full create → verify → stage → restore cycle with a fake model-free DB seam."""

from __future__ import annotations

from pathlib import Path

from app.core import backup
from app.core.config import Settings


class FakeRunner:
    def __call__(self, argv: list[str], *, env=None) -> bytes:
        if argv[0].endswith("pg_dump"):
            Path(argv[argv.index("--file") + 1]).write_bytes(b"PGDMP")
        if argv[0].endswith("pg_restore") and "--list" in argv:
            return b"TABLE public sessions\n"
        return b""


def test_full_backup_dr_roundtrip(tmp_path: Path) -> None:
    memory = tmp_path / "memory"
    memory.mkdir()
    sessions = tmp_path / "sessions"
    sessions.mkdir()
    (memory / "PROJECT.md").write_text("live project", encoding="utf-8")
    (sessions / "s1.jsonl").write_text("{}\n", encoding="utf-8")
    l1 = tmp_path / "memory_l1.db"
    l1.write_bytes(b"sqlite")
    settings = Settings(
        _env_file=None,
        backup_dir=tmp_path / "backups",
        backup_enabled=True,
        memory_dir=memory,
        sessions_dir=sessions,
        backup_memory_l1_db=l1,
        database_url="postgresql://u:p@localhost/db",
    )
    runner = FakeRunner()

    created = backup.create_backup(settings=settings, runner=runner)
    assert created.path.is_file()
    assert backup.verify_backup(created.id, settings=settings, runner=runner).ok
    assert [item.id for item in backup.list_backups(settings=settings)] == [created.id]

    staged = backup.restore_backup(created.id, settings=settings, runner=runner)
    assert staged.ok and not staged.applied
    assert (staged.staging_dir / "memory" / "PROJECT.md").read_text(
        encoding="utf-8"
    ) == "live project"

    (memory / "PROJECT.md").write_text("overwritten", encoding="utf-8")
    applied = backup.restore_backup(
        created.id, settings=settings, runner=runner, force=True
    )
    assert applied.ok and applied.applied and applied.safety_backup
    assert (memory / "PROJECT.md").read_text(encoding="utf-8") == "live project"
    assert (sessions / "s1.jsonl").read_text(encoding="utf-8") == "{}\n"
