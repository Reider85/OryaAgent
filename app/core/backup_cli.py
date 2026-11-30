"""Backup & DR CLI (P-13): ``orya backup`` subcommand registration/dispatch.

Kept separate from ``app.main`` so the argparse contract and every backup
operation can be unit-tested without booting FastAPI or touching a database.
"""

from __future__ import annotations

import argparse
from typing import Any

from app.core import backup


def add_backup_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register ``orya backup <command>`` and return its parser."""
    parser = subparsers.add_parser("backup", help="Backup & DR commands (P-13)")
    commands = parser.add_subparsers(dest="backup_command")

    create = commands.add_parser("create", help="Create a checksummed archive")
    create.add_argument("--no-pg", action="store_true", help="Skip the pg_dump step")
    create.add_argument("--dsn", default=None, help="Override DATABASE_URL")

    commands.add_parser("list", help="List local backup archives")

    verify = commands.add_parser("verify", help="Verify checksums of an archive")
    verify.add_argument("backup_id")
    verify.add_argument(
        "--no-pg-check", action="store_true", help="Skip the pg_restore listing check"
    )

    restore = commands.add_parser("restore", help="Restore an archive (staging first)")
    restore.add_argument("backup_id")
    restore.add_argument(
        "--force",
        action="store_true",
        help="Apply the archive to live PostgreSQL/memory (creates a safety dump)",
    )
    restore.add_argument("--dsn", default=None, help="Override DATABASE_URL")
    restore.add_argument("--staging", default=None, help="Override staging root")

    prune = commands.add_parser("prune", help="Apply daily retention")
    prune.add_argument("--days", type=int, default=None, help="Override retention days")

    archive = commands.add_parser("archive", help="Upload to the S3 cold archive")
    archive.add_argument("backup_id", nargs="?", default=None)

    commands.add_parser("s3-prune", help="Apply S3 cold-archive retention")

    return parser


def run_backup_command(args: argparse.Namespace) -> int:
    """Execute a parsed backup command; return a process exit code."""
    command = getattr(args, "backup_command", None)
    try:
        if command == "create":
            info = backup.create_backup(args.dsn, include_pg=not args.no_pg)
            print(f"Created backup {info.id} ({info.size_bytes} bytes): {info.path}")
        elif command == "list":
            backups = backup.list_backups()
            if not backups:
                print("No backups found.")
            for info in backups:
                print(
                    f"{info.id}  {info.created_at}  {info.size_bytes} bytes"
                    f"  pg_dump={'yes' if info.has_pg_dump else 'no'}"
                )
        elif command == "verify":
            result = backup.verify_backup(args.backup_id, check_pg=not args.no_pg_check)
            for issue in result.issues:
                print(f"Issue: {issue}")
            for note in result.notes:
                print(f"Note: {note}")
            print("Verified: " + ("OK" if result.ok else "FAILED"))
            return 0 if result.ok else 1
        elif command == "restore":
            from pathlib import Path

            result = backup.restore_backup(
                args.backup_id,
                force=args.force,
                dsn=args.dsn,
                staging_root=Path(args.staging) if args.staging else None,
            )
            for detail in result.details:
                print(detail)
            print("Applied" if result.applied else "Staged (no --force)")
            return 0 if result.ok else 1
        elif command == "prune":
            result = backup.prune_backups(days=args.days)
            print(
                "Pruned: "
                + (", ".join(result.deleted) if result.deleted else "nothing")
            )
        elif command == "archive":
            result = backup.archive_to_s3(args.backup_id)
            print(
                "Uploaded: "
                + (", ".join(result.uploaded) if result.uploaded else "nothing")
            )
        elif command == "s3-prune":
            result = backup.prune_s3_archives()
            print(
                "S3 pruned: "
                + (", ".join(result.deleted) if result.deleted else "nothing")
            )
        else:
            raise backup.BackupError("unknown backup command")
    except backup.BackupError as exc:
        print(f"Backup error: {exc}")
        return 1
    return 0
