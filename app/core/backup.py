"""Backup & DR (P-13): checksummed PostgreSQL + L0/L1 archive seam.

A backup is a ``<id>.tar.gz`` under ``settings.backup_dir`` containing a
PostgreSQL custom-format dump (``db/postgres.dump``), the whole L0 memory
tree (``memory/``), the L1 SQLite file and ``orya_store.db`` (``l1/``) and
the session-log JSONL projection (``sessions/``). ``manifest.json`` records
the SHA-256 of every member; a ``.sha256`` sidecar protects the archive
itself. PITR/WAL handling lives in the compose stack (wal-g); this module
owns logical dumps, verification, staging-first restore, retention and the
optional S3 cold archive.
"""

from __future__ import annotations

import hashlib
import importlib
import io
import json
import logging
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Protocol
from urllib.parse import unquote

from app.core.config import Settings, get_settings
from app.core.observability.spans import emit_span

logger = logging.getLogger(__name__)

MANIFEST_NAME = "manifest.json"
DUMP_ARCNAME = "db/postgres.dump"
ARCHIVE_SUFFIX = ".tar.gz"
SIDECAR_SUFFIX = ".sha256"
STAGING_DIRNAME = "staging"
MANIFEST_VERSION = 1

_PG_DSN_RE = re.compile(
    r"^(?P<scheme>[a-zA-Z][\w+.-]*://)(?P<user>[^:/@]+):(?P<password>[^@]+)@(?P<rest>.*)$"
)
_SKIP_SUFFIXES = (".tmp",)


class BackupError(RuntimeError):
    """A backup operation failed; the message is safe to show to an operator."""


class CommandRunner(Protocol):
    """Injectable subprocess seam (tests pass a fake)."""

    def __call__(
        self, argv: list[str], *, env: dict[str, str] | None = None
    ) -> bytes: ...


@dataclass(frozen=True)
class BackupInfo:
    """Metadata of one on-disk backup archive."""

    id: str
    path: Path
    created_at: str
    size_bytes: int
    sha256: str
    files: int
    has_pg_dump: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": str(self.path),
            "created_at": self.created_at,
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "files": self.files,
            "has_pg_dump": self.has_pg_dump,
        }


@dataclass(frozen=True)
class VerifyResult:
    """Outcome of a checksum/dump verification."""

    ok: bool
    id: str
    issues: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "id": self.id,
            "issues": list(self.issues),
            "notes": list(self.notes),
        }


@dataclass(frozen=True)
class RestoreResult:
    """Outcome of a staging-first restore."""

    ok: bool
    id: str
    staging_dir: Path
    applied: bool
    safety_backup: str | None = None
    details: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "id": self.id,
            "staging_dir": str(self.staging_dir),
            "applied": self.applied,
            "safety_backup": self.safety_backup,
            "details": list(self.details),
        }


@dataclass(frozen=True)
class PruneResult:
    """Local retention outcome."""

    deleted: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {"deleted": list(self.deleted)}


@dataclass(frozen=True)
class S3ArchiveResult:
    """S3 upload outcome."""

    uploaded: tuple[str, ...]
    deleted: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {"uploaded": list(self.uploaded), "deleted": list(self.deleted)}


_STATS_LOCK = threading.Lock()
_STATS: dict[str, int | float] = {
    "create": 0,
    "verify": 0,
    "restore": 0,
    "prune": 0,
    "archive": 0,
    "failure": 0,
    "bytes_written": 0,
    "last_success_ts": 0.0,
}


def get_backup_stats() -> dict[str, int | float]:
    """Return a copy of the process-local P-13 counters (for /metrics)."""
    with _STATS_LOCK:
        return dict(_STATS)


def reset_backup_stats() -> None:
    """Reset counters (test seam, mirrors app.core.chaos.reset())."""
    with _STATS_LOCK:
        for key in _STATS:
            _STATS[key] = 0.0 if key == "last_success_ts" else 0


def _record(kind: str, *, size: int = 0, ok: bool = True) -> None:
    with _STATS_LOCK:
        if kind in _STATS and isinstance(_STATS[kind], int):
            _STATS[kind] = int(_STATS[kind]) + 1
        if ok:
            _STATS["bytes_written"] = int(_STATS["bytes_written"]) + size
            _STATS["last_success_ts"] = time.time()
        else:
            _STATS["failure"] = int(_STATS["failure"]) + 1


def _span(kind: str, started: float, attrs: dict[str, Any], *, ok: bool) -> None:
    emit_span(
        span_type=f"backup.{kind}",
        name=f"backup.{kind}",
        attributes=attrs,
        status="ok" if ok else "error",
        start_time=started,
    )


def _run_command(argv: list[str], *, env: dict[str, str] | None = None) -> bytes:
    """Run a binary with captured output; failures become BackupError."""
    try:
        proc = subprocess.run(
            argv,
            check=True,
            capture_output=True,
            env=env,
        )
    except FileNotFoundError as exc:
        raise BackupError(
            f"Required binary {argv[0]!r} not found; install postgresql-client "
            "or run `orya backup` inside the api container"
        ) from exc
    except subprocess.CalledProcessError as exc:
        detail = exc.stderr.decode("utf-8", "replace").strip()
        raise BackupError(f"{argv[0]} failed: {detail or exc}") from exc
    return proc.stdout


def _clean_dsn(dsn: str) -> tuple[str, str]:
    """Split a DSN into a password-free DSN and its password for PGPASSWORD."""
    match = _PG_DSN_RE.match(dsn)
    if not match:
        return dsn, ""
    password = unquote(match.group("password"))
    clean = f"{match.group('scheme')}{match.group('user')}@{match.group('rest')}"
    return clean, password


def _pg_env(dsn: str) -> tuple[str, dict[str, str]]:
    clean, password = _clean_dsn(dsn)
    env = os.environ.copy()
    if password:
        env["PGPASSWORD"] = password
    return clean, env


def _binary_path(name: str) -> str:
    return shutil.which(name) or name


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _atomic_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def _backup_dir(settings: Settings | None = None) -> Path:
    settings = settings or get_settings()
    backup_dir = settings.backup_dir
    backup_dir.mkdir(parents=True, exist_ok=True)
    return backup_dir


def _new_id(now: datetime) -> str:
    return f"{now:%Y%m%dT%H%M%SZ}-{os.urandom(3).hex()}"


def _source_files(settings: Settings) -> list[tuple[Path, str]]:
    """Collect L0/L1/session files with stable archive names, no symlinks."""
    collected: list[tuple[Path, str]] = []
    seen: set[str] = set()

    def add(path: Path, arcname: str) -> None:
        key = str(path.resolve())
        if key in seen or not path.is_file() or path.is_symlink():
            return
        if path.name.endswith(_SKIP_SUFFIXES) or path.name.startswith("."):
            return
        seen.add(key)
        collected.append((path, arcname))

    memory_dir = settings.memory_dir
    if memory_dir.is_dir():
        for path in sorted(memory_dir.rglob("*")):
            rel = path.relative_to(memory_dir).as_posix()
            add(path, f"memory/{rel}")
    l1_db = settings.backup_memory_l1_db
    add(l1_db, f"l1/{l1_db.name}")
    store_db = memory_dir.parent / "orya_store.db"
    add(store_db, f"l1/{store_db.name}")
    sessions_dir = settings.sessions_dir
    if sessions_dir.is_dir():
        for path in sorted(sessions_dir.glob("*.jsonl")):
            add(path, f"sessions/{path.name}")
    return collected


def _pg_dump(dsn: str, target: Path, runner: CommandRunner | None) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    clean, env = _pg_env(dsn)
    argv = [_binary_path("pg_dump"), "--format=custom", "--file", str(target), clean]
    (runner or _run_command)(argv, env=env)


def _pg_restore(
    dsn: str, dump: Path, runner: CommandRunner | None, *, clean: bool
) -> None:
    clean_dsn, env = _pg_env(dsn)
    argv = [
        _binary_path("pg_restore"),
        "--dbname",
        clean_dsn,
        "--exit-on-error",
        "--no-owner",
    ]
    if clean:
        argv.extend(["--clean", "--if-exists", "--single-transaction"])
    argv.append(str(dump))
    (runner or _run_command)(argv, env=env)


def _pg_restore_list(dump: Path, runner: CommandRunner | None) -> str:
    argv = [_binary_path("pg_restore"), "--list", str(dump)]
    return (runner or _run_command)(argv, env=os.environ.copy()).decode(
        "utf-8", "replace"
    )


def _write_archive(final: Path, staging: Path, manifest: dict[str, Any]) -> int:
    tmp = final.with_name(f".{final.name}.tmp")
    with tarfile.open(tmp, "w:gz") as tar:
        for entry in sorted(manifest["files"], key=lambda item: item["path"]):
            source = staging / entry["path"]
            tar.add(source, arcname=entry["path"], recursive=False)
        manifest_bytes = json.dumps(
            manifest, ensure_ascii=False, sort_keys=True, indent=2
        ).encode("utf-8")
        info = tarfile.TarInfo(MANIFEST_NAME)
        info.size = len(manifest_bytes)
        info.mtime = int(time.time())
        tar.addfile(info, io.BytesIO(manifest_bytes))
    os.replace(tmp, final)
    return final.stat().st_size


def create_backup(
    dsn: str | None = None,
    *,
    settings: Settings | None = None,
    runner: CommandRunner | None = None,
    include_pg: bool = True,
) -> BackupInfo:
    """Create a checksummed archive; env/kill-switch and paths come from settings."""
    settings = settings or get_settings()
    started = time.time()
    now = datetime.now(UTC)
    backup_id = _new_id(now)
    backup_dir = _backup_dir(settings)
    ok = False
    size = 0
    try:
        if not settings.backup_enabled:
            raise BackupError("ORYA_BACKUP_ENABLED is false — backups are disabled")
        with tempfile.TemporaryDirectory(
            prefix=f".{backup_id}-", dir=str(backup_dir)
        ) as tmp_name:
            staging = Path(tmp_name)
            files: list[dict[str, Any]] = []
            if include_pg:
                dump = staging / DUMP_ARCNAME
                _pg_dump(dsn or settings.database_url, dump, runner)
                files.append(
                    {
                        "path": DUMP_ARCNAME,
                        "size": dump.stat().st_size,
                        "sha256": _sha256(dump),
                    }
                )
            for path, arcname in _source_files(settings):
                target = staging / arcname
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, target)
                files.append(
                    {
                        "path": arcname,
                        "size": target.stat().st_size,
                        "sha256": _sha256(target),
                    }
                )
            manifest: dict[str, Any] = {
                "id": backup_id,
                "ticket": "P-13",
                "version": MANIFEST_VERSION,
                "created_at": now.isoformat(),
                "pg_dump": DUMP_ARCNAME if include_pg else None,
                "files": files,
            }
            final = backup_dir / f"{backup_id}{ARCHIVE_SUFFIX}"
            size = _write_archive(final, staging, manifest)
            archive_hash = _sha256(final)
            _atomic_text(
                final.with_suffix(ARCHIVE_SUFFIX + SIDECAR_SUFFIX),
                f"{archive_hash}  {final.name}\n",
            )
            info = BackupInfo(
                id=backup_id,
                path=final,
                created_at=manifest["created_at"],
                size_bytes=size,
                sha256=archive_hash,
                files=len(files),
                has_pg_dump=include_pg,
            )
            ok = True
            return info
    finally:
        _span(
            "create",
            started,
            {"backup.id": backup_id, "backup.bytes": size},
            ok=ok,
        )
        _record("create", size=size, ok=ok)


def _archive_info(path: Path) -> BackupInfo | None:
    sidecar = path.with_suffix(ARCHIVE_SUFFIX + SIDECAR_SUFFIX)
    try:
        archive_hash = sidecar.read_text(encoding="utf-8").split()[0]
    except (OSError, IndexError):
        return None
    try:
        with tarfile.open(path, "r:gz") as tar:
            member = tar.extractfile(MANIFEST_NAME)
            if member is None:
                return None
            manifest = json.loads(member.read().decode("utf-8"))
    except (OSError, tarfile.TarError, ValueError):
        return None
    return BackupInfo(
        id=manifest.get("id", path.stem),
        path=path,
        created_at=manifest.get("created_at", ""),
        size_bytes=path.stat().st_size,
        sha256=archive_hash,
        files=len(manifest.get("files", [])),
        has_pg_dump=bool(manifest.get("pg_dump")),
    )


def list_backups(*, settings: Settings | None = None) -> list[BackupInfo]:
    """List readable backups, newest first."""
    backup_dir = _backup_dir(settings or get_settings())
    found = [
        info
        for path in backup_dir.glob(f"*{ARCHIVE_SUFFIX}")
        if (info := _archive_info(path)) is not None
    ]
    return sorted(found, key=lambda info: info.created_at, reverse=True)


def _find_backup(backup_id: str, settings: Settings) -> Path:
    backup_dir = _backup_dir(settings)
    if "/" in backup_id or "\\" in backup_id or ".." in backup_id:
        raise BackupError("Invalid backup id")
    path = backup_dir / f"{backup_id}{ARCHIVE_SUFFIX}"
    if not path.is_file():
        raise BackupError(f"Backup {backup_id!r} not found in {backup_dir}")
    return path


def verify_backup(
    backup_id: str,
    *,
    settings: Settings | None = None,
    runner: CommandRunner | None = None,
    check_pg: bool = True,
) -> VerifyResult:
    """Verify the sidecar hash and every member hash from the manifest."""
    settings = settings or get_settings()
    started = time.time()
    issues: list[str] = []
    notes: list[str] = []
    ok = False
    try:
        path = _find_backup(backup_id, settings)
        sidecar = path.with_suffix(ARCHIVE_SUFFIX + SIDECAR_SUFFIX)
        expected = sidecar.read_text(encoding="utf-8").split()[0]
        if _sha256(path) != expected:
            issues.append("archive SHA-256 does not match its sidecar")
        with tarfile.open(path, "r:gz") as tar:
            member = tar.extractfile(MANIFEST_NAME)
            if member is None:
                raise BackupError("manifest.json is missing from the archive")
            manifest = json.loads(member.read().decode("utf-8"))
            for entry in manifest.get("files", []):
                member = tar.extractfile(entry["path"])
                if member is None:
                    issues.append(f"missing member: {entry['path']}")
                    continue
                digest = hashlib.sha256(member.read()).hexdigest()
                if digest != entry["sha256"]:
                    issues.append(f"checksum mismatch: {entry['path']}")
        if check_pg and manifest.get("pg_dump"):
            if shutil.which("pg_restore"):
                listing = _pg_restore_list(
                    _extract_one(path, DUMP_ARCNAME, settings), runner
                )
                if "TABLE" not in listing and "TABLE DATA" not in listing:
                    notes.append("pg_restore listing contained no TABLE entries")
            else:
                notes.append("pg_restore not available — dump listing skipped")
        ok = not issues
    except (BackupError, OSError, tarfile.TarError, ValueError, IndexError) as exc:
        issues.append(str(exc))
    finally:
        _span("verify", started, {"backup.id": backup_id}, ok=ok)
        _record("verify", ok=ok)
    return VerifyResult(ok=ok, id=backup_id, issues=tuple(issues), notes=tuple(notes))


def _safe_extract(tar: tarfile.TarFile, dest: Path) -> list[str]:
    extracted: list[str] = []
    root = dest.resolve()
    for member in tar.getmembers():
        if member.issym() or member.islnk() or member.isdev():
            raise BackupError(f"unsafe archive member: {member.name}")
        parts = PurePosixPath(member.name).parts
        if any(part in ("..", ".") for part in parts):
            raise BackupError(f"unsafe archive path: {member.name}")
        target = (root / member.name).resolve()
        if not target.is_relative_to(root):
            raise BackupError(f"archive path escapes staging: {member.name}")
        if member.isdir():
            target.mkdir(parents=True, exist_ok=True)
        elif member.isfile():
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise BackupError(f"unreadable archive member: {member.name}")
            target.write_bytes(source.read())
        extracted.append(member.name)
    return extracted


def _extract_one(path: Path, arcname: str, settings: Settings) -> Path:
    dest = _backup_dir(settings) / STAGING_DIRNAME / f".check-{path.stem}"
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    with tarfile.open(path, "r:gz") as tar:
        for member in tar.getmembers():
            if member.name != arcname:
                continue
            target = (dest.resolve() / arcname).resolve()
            if not target.is_relative_to(dest.resolve()):
                raise BackupError(f"unsafe archive path: {member.name}")
            target.parent.mkdir(parents=True, exist_ok=True)
            source = tar.extractfile(member)
            if source is None:
                raise BackupError(f"unreadable archive member: {member.name}")
            target.write_bytes(source.read())
            return target
    raise BackupError(f"archive member {arcname} not found")


def _restore_file(source: Path, target: Path) -> None:
    if not source.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(f".{target.name}.restore.tmp")
    shutil.copy2(source, tmp)
    os.replace(tmp, target)


def restore_backup(
    backup_id: str,
    *,
    force: bool = False,
    dsn: str | None = None,
    settings: Settings | None = None,
    runner: CommandRunner | None = None,
    staging_root: Path | None = None,
) -> RestoreResult:
    """Unpack into staging; overwrite live state only with ``force=True``."""
    settings = settings or get_settings()
    started = time.time()
    ok = False
    applied = False
    safety: str | None = None
    details: list[str] = []
    path = _find_backup(backup_id, settings)
    staging = (staging_root or _backup_dir(settings) / STAGING_DIRNAME) / backup_id
    try:
        verified = verify_backup(
            backup_id, settings=settings, runner=runner, check_pg=False
        )
        if not verified.ok:
            raise BackupError(
                "archive verification failed: " + "; ".join(verified.issues)
            )
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir(parents=True)
        with tarfile.open(path, "r:gz") as tar:
            _safe_extract(tar, staging)
        details.append(f"unpacked to {staging}")
        if not force:
            details.append("staging only — pass --force to overwrite live state")
            ok = True
            return RestoreResult(
                ok=True,
                id=backup_id,
                staging_dir=staging,
                applied=False,
                details=tuple(details),
            )
        safety_info = create_backup(
            dsn or settings.database_url,
            settings=settings,
            runner=runner,
        )
        safety = safety_info.id
        details.append(f"pre-restore safety backup: {safety}")
        manifest = json.loads((staging / MANIFEST_NAME).read_text(encoding="utf-8"))
        if manifest.get("pg_dump"):
            _pg_restore(
                dsn or settings.database_url,
                staging / DUMP_ARCNAME,
                runner,
                clean=True,
            )
            details.append("PostgreSQL restored from custom dump")
        memory_src = staging / "memory"
        if memory_src.is_dir():
            for source in sorted(memory_src.rglob("*")):
                if source.is_file():
                    _restore_file(
                        source, settings.memory_dir / source.relative_to(memory_src)
                    )
            details.append("L0 memory restored")
        l1_src = staging / "l1"
        if l1_src.is_dir():
            for source in sorted(l1_src.glob("*")):
                if source.name == "orya_store.db":
                    target = settings.memory_dir.parent / source.name
                else:
                    target = settings.backup_memory_l1_db
                _restore_file(source, target)
            details.append("L1 SQLite restored")
        sessions_src = staging / "sessions"
        if sessions_src.is_dir():
            for source in sorted(sessions_src.glob("*.jsonl")):
                _restore_file(source, settings.sessions_dir / source.name)
            details.append("session JSONL restored")
        applied = True
        ok = True
        return RestoreResult(
            ok=True,
            id=backup_id,
            staging_dir=staging,
            applied=True,
            safety_backup=safety,
            details=tuple(details),
        )
    except (BackupError, OSError, tarfile.TarError, ValueError) as exc:
        details.append(str(exc))
    finally:
        _span(
            "restore",
            started,
            {"backup.id": backup_id, "backup.applied": applied},
            ok=ok,
        )
        _record("restore", ok=ok)
    return RestoreResult(
        ok=False,
        id=backup_id,
        staging_dir=staging,
        applied=False,
        safety_backup=safety,
        details=tuple(details),
    )


def prune_backups(
    *, settings: Settings | None = None, days: int | None = None
) -> PruneResult:
    """Delete local archives older than the daily retention, keeping the newest."""
    settings = settings or get_settings()
    started = time.time()
    cutoff = datetime.now(UTC) - timedelta(
        days=days if days is not None else settings.backup_retention_days
    )
    deleted: list[str] = []
    ok = False
    try:
        backups = list_backups(settings=settings)
        keep = backups[0].id if backups else None
        for info in backups:
            if info.id == keep or not info.created_at:
                continue
            created = datetime.fromisoformat(info.created_at)
            if created.tzinfo is None:
                created = created.replace(tzinfo=UTC)
            if created >= cutoff:
                continue
            info.path.unlink(missing_ok=True)
            info.path.with_suffix(ARCHIVE_SUFFIX + SIDECAR_SUFFIX).unlink(
                missing_ok=True
            )
            deleted.append(info.id)
        ok = True
    except (OSError, ValueError) as exc:
        logger.warning("backup prune failed: %s", exc)
    finally:
        _span("prune", started, {"backup.deleted": len(deleted)}, ok=ok)
        _record("prune", ok=ok)
    return PruneResult(deleted=tuple(deleted))


def _s3_client(client: Any | None) -> Any:
    if client is not None:
        return client
    try:
        module = importlib.import_module("boto3")
    except ImportError as exc:
        raise BackupError(
            "boto3 is not installed — run `uv sync --extra backup` to enable "
            "S3 archiving (P-13)"
        ) from exc
    return module.client("s3")


def _s3_key(settings: Settings, kind: str, name: str) -> str:
    return f"{settings.backup_s3_prefix.strip('/')}/{kind}/{name}"


def archive_to_s3(
    backup_id: str | None = None,
    *,
    settings: Settings | None = None,
    client: Any | None = None,
) -> S3ArchiveResult:
    """Upload the selected (or newest) archive and aged sessions to S3."""
    settings = settings or get_settings()
    if not settings.backup_s3_enabled:
        raise BackupError("ORYA_BACKUP_S3_ENABLED is false — S3 archive disabled")
    started = time.time()
    uploaded: list[str] = []
    ok = False
    try:
        s3 = _s3_client(client)
        backups = list_backups(settings=settings)
        selected = (
            [info for info in backups if info.id == backup_id]
            if backup_id
            else backups[:1]
        )
        if backup_id and not selected:
            raise BackupError(f"Backup {backup_id!r} not found")
        for info in selected:
            key = _s3_key(settings, "backups", info.path.name)
            s3.upload_file(str(info.path), settings.backup_s3_bucket, key)
            uploaded.append(key)
        cutoff = datetime.now(UTC) - timedelta(
            days=settings.backup_archive_retention_days
        )
        sessions_dir = settings.sessions_dir
        if sessions_dir.is_dir():
            for path in sorted(sessions_dir.glob("*.jsonl")):
                mtime = datetime.fromtimestamp(path.stat().st_mtime, UTC)
                if mtime >= cutoff:
                    continue
                key = _s3_key(settings, "sessions", path.name)
                s3.upload_file(str(path), settings.backup_s3_bucket, key)
                uploaded.append(key)
        ok = True
    except (BackupError, OSError) as exc:
        raise BackupError(str(exc)) from exc
    finally:
        _span("archive", started, {"backup.uploaded": len(uploaded)}, ok=ok)
        _record("archive", ok=ok)
    return S3ArchiveResult(uploaded=tuple(uploaded))


def prune_s3_archives(
    *, settings: Settings | None = None, client: Any | None = None
) -> S3ArchiveResult:
    """Apply the 90-day retention to S3 objects (paged list/delete)."""
    settings = settings or get_settings()
    started = time.time()
    cutoff = datetime.now(UTC) - timedelta(days=settings.backup_archive_retention_days)
    prefix = f"{settings.backup_s3_prefix.strip('/')}/"
    deleted: list[str] = []
    ok = False
    try:
        s3 = _s3_client(client)
        marker: str | None = None
        while True:
            kwargs: dict[str, Any] = {
                "Bucket": settings.backup_s3_bucket,
                "Prefix": prefix,
            }
            if marker:
                kwargs["Marker"] = marker
            response = s3.list_objects_v2(**kwargs)
            stale = [
                obj
                for obj in response.get("Contents", [])
                if obj["LastModified"].replace(tzinfo=obj["LastModified"].tzinfo or UTC)
                < cutoff
            ]
            if stale:
                s3.delete_objects(
                    Bucket=settings.backup_s3_bucket,
                    Delete={"Objects": [{"Key": obj["Key"]} for obj in stale]},
                )
                deleted.extend(obj["Key"] for obj in stale)
            if not response.get("IsTruncated"):
                break
            marker = (
                response.get("NextMarker") or stale[-1]["Key"]
                if stale
                else response.get("NextMarker")
            )
            if not marker:
                break
        ok = True
    except (BackupError, OSError) as exc:
        raise BackupError(str(exc)) from exc
    finally:
        _span("archive", started, {"backup.deleted": len(deleted)}, ok=ok)
        _record("prune", ok=ok)
    return S3ArchiveResult(uploaded=(), deleted=tuple(deleted))
