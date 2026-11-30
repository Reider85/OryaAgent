"""Unit tests for the P-13 ``orya backup`` CLI contract."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import pytest

from app.core import backup
from app.core.backup_cli import add_backup_parser, run_backup_command


def _parse(*argv: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="orya")
    add_backup_parser(parser.add_subparsers(dest="command"))
    return parser.parse_args(["backup", *argv])


def _info(backup_id: str = "b1") -> backup.BackupInfo:
    return backup.BackupInfo(
        id=backup_id,
        path=Path("/tmp") / f"{backup_id}.tar.gz",
        created_at="2026-01-01T00:00:00+00:00",
        size_bytes=123,
        sha256="a" * 64,
        files=3,
        has_pg_dump=True,
    )


def test_cli_create_prints_artifact(monkeypatch, capsys) -> None:
    called: list[bool] = []

    def fake_create(dsn=None, *, include_pg=True):
        called.append(include_pg)
        return _info()

    monkeypatch.setattr(backup, "create_backup", fake_create)
    assert run_backup_command(_parse("create")) == 0
    out = capsys.readouterr().out
    assert "Created backup b1" in out and "123 bytes" in out
    assert called == [True]


def test_cli_create_no_pg_flag(monkeypatch) -> None:
    seen: list[bool] = []

    def fake_create(dsn=None, *, include_pg=True):
        seen.append(include_pg)
        return _info()

    monkeypatch.setattr(backup, "create_backup", fake_create)
    run_backup_command(_parse("create", "--no-pg"))
    assert seen == [False]


def test_cli_list_and_empty_list(monkeypatch, capsys) -> None:
    monkeypatch.setattr(backup, "list_backups", lambda: [_info()])
    assert run_backup_command(_parse("list")) == 0
    assert "b1" in capsys.readouterr().out
    monkeypatch.setattr(backup, "list_backups", lambda: [])
    run_backup_command(_parse("list"))
    assert "No backups found." in capsys.readouterr().out


def test_cli_verify_exit_code(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        backup,
        "verify_backup",
        lambda backup_id, **kwargs: backup.VerifyResult(
            ok=False, id=backup_id, issues=("bad",)
        ),
    )
    assert run_backup_command(_parse("verify", "b1")) == 1
    assert "Issue: bad" in capsys.readouterr().out


def test_cli_restore_forwards_force(monkeypatch, capsys) -> None:
    seen: list[bool] = []

    def fake_restore(backup_id, *, force=False, **kwargs):
        seen.append(force)
        return backup.RestoreResult(
            ok=True, id=backup_id, staging_dir=Path("/tmp/staging"), applied=force
        )

    monkeypatch.setattr(backup, "restore_backup", fake_restore)
    assert run_backup_command(_parse("restore", "b1", "--force")) == 0
    assert seen == [True]
    assert "Applied" in capsys.readouterr().out


def test_cli_s3_prune(monkeypatch, capsys) -> None:
    monkeypatch.setattr(
        backup,
        "prune_s3_archives",
        lambda: backup.S3ArchiveResult(uploaded=(), deleted=("k1",)),
    )
    assert run_backup_command(_parse("s3-prune")) == 0
    assert "S3 pruned: k1" in capsys.readouterr().out


def test_cli_error_exit_code(monkeypatch, capsys) -> None:
    def fail(*args, **kwargs):
        raise backup.BackupError("disabled")

    monkeypatch.setattr(backup, "create_backup", fail)
    assert run_backup_command(_parse("create")) == 1
    assert "Backup error: disabled" in capsys.readouterr().out


def test_main_wires_backup_subcommand(monkeypatch, capsys) -> None:
    import app.main as main_mod

    monkeypatch.setattr(backup, "list_backups", lambda: [_info()])
    monkeypatch.setattr(sys, "argv", ["orya", "backup", "list"])
    with pytest.raises(SystemExit) as exc:
        main_mod.main()
    assert exc.value.code == 0
    assert "b1" in capsys.readouterr().out
