# P-13 — Backup & DR: PostgreSQL PITR, Redis AOF/RDB and S3 archive

> Ticket: P-13 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:133`, detailed spec `analytics/old/BACKLOG4.md:2146-2163`, `analytics/old/ROADMAP4.md:535-540`) | Estimate: 1 day | Status: executed

## Spec summary

- Full BACKLOG4 scope (operator decision): PostgreSQL PITR via wal-g (wal segment archiving + daily base backups, 30-day retention), Redis AOF + RDB with a persisted volume, S3-compatible cold archive for old sessions (90-day retention), and a DR runbook with RTO <= 30 min / RPO <= 5 min.
- The PROMPT_PRODUCTION note "бэкапы PostgreSQL + L0/L1" is covered by the logical-backup path: `pg_dump -Fc` dump plus a checksummed tar of the whole memory dir (six L0 MD files, `archive/`, `compaction.json`, `audit/`), `memory_l1.db`, `orya_store.db` and the session-log JSONL files.

## Decisions & deviations

- **wal-g over pgBackRest**: env-only configuration maps cleanly onto the existing MinIO service (`docker-compose.yml:237-254`) and needs no config-file mount. It ships inside a new `deploy/Dockerfile.postgres` (FROM `postgres:16`, pinned binary) because `archive_command` runs inside the DB server. Production points `WALG_S3_ENDPOINT` at real S3; local compose uses MinIO and the existing `MINIO_ROOT_USER/PASSWORD` variables.
- **Logical dump via `pg_dump`/`pg_restore` subprocesses** (operator decision) instead of a hand-rolled asyncpg dump: custom format preserves types, and both binaries exist in the postgres image. `postgresql-client` is added to `deploy/Dockerfile` so `orya backup` also works inside the `api` container. Missing binaries produce a readable error; unit tests inject a fake runner.
- **Restore is staging-first**: `orya backup restore <id>` unpacks to a staging dir, writes a pre-restore safety dump, and never touches live PostgreSQL/`memory_dir` without `--force`. Guard against tar path traversal (`..`/absolute members).
- **S3 seam is optional**: `boto3` lives in a new `backup` extra, is imported lazily, and is injectable; tests use a fake client and never hit a network. `uv.lock` is regenerated because CI enforces `uv lock --check`.
- **L1 path fix**: `get_sqlite_store()` now reads `ORYA_MEMORY_L1_DB` (default `memory_l1.db`, i.e. current behaviour) so compose can persist it at `/data/memory/memory_l1.db` instead of the unmounted `/app` CWD. All other L1 semantics are unchanged.
- **No schema migration**: backup metadata stays in local JSON manifests, not in PostgreSQL; `schema.sql`/Alembic are untouched.
- New services (`backup-worker`) carry `profiles: ["backup"]` so the A-10 invariant that a bare compose starts only postgres/redis still holds (`tests/unit/test_docker_compose.py:48-56`). Redis gets `appendonly everysec` + RDB snapshots + a `redis_data` volume; MinIO gets a second `orya-backups` bucket.

## Files

New:
- `app/core/backup.py`, `app/core/backup_cli.py`.
- `deploy/Dockerfile.postgres` — postgres:16 + wal-g binaries for WAL archiving/PITR.
- `scripts/backup.sh`, `scripts/restore.sh`, `docs/DR.md`.
- `.opencode/plans/P-13-backup-dr.md`.
- `tests/unit/test_backup_core.py`, `tests/unit/test_backup_cli.py`, `tests/unit/test_backup_config.py`, `tests/unit/test_backup_metrics.py`, `tests/unit/test_backup_s3.py`, `tests/e2e/test_backup_dr.py`, `tests/integration/test_backup_postgres.py`.

Updated:
- `app/core/config.py` — backup settings + YAML fallbacks + path validator + prod warning; `app/core/memory/sqlitestore.py` — L1 path from settings.
- `app/main.py` — `orya backup create|list|verify|restore|prune|archive`.
- `app/api/metrics.py` — `orya_backup_*` counters/gauges.
- `docker-compose.yml` — wal-g PITR on postgres, Redis persistence, `orya-backups` bucket, `backup-worker` service.
- `deploy/Dockerfile` — `postgresql-client`; `pyproject.toml` + `uv.lock` — `backup` extra with boto3.
- `.env.example`, `README.md`, `.gitignore`, `.dockerignore`, `Makefile`.
- `tests/unit/test_docker_compose.py` — extra assertions for the new persistence/PITR settings.

## Verification

```powershell
uv run ruff format .
make lint
uv run pytest
uv lock --check
docker compose --profile backup config -q
```

`tests/integration/test_backup_postgres.py` self-skips when `pg_dump`/`pg_restore` or Postgres are unavailable; all other new tests run without infra. No existing WIP work (ContractTimerCron files, `memory_l1.db`) is touched.

## DoD

- `orya backup create` produces a checksummed archive with PG dump + L0/L1 + adjacent state + session JSONL; `list`/`verify`/`prune` work; `restore` stays in staging unless `--force`.
- WAL segments reach S3/MinIO, daily base backups exist with 30-day retention, S3 archive retains 90 days, Redis survives a container restart via AOF+RDB.
- `docs/DR.md` documents logical restore, PITR-to-timestamp, Redis and S3 recovery with RTO <= 30 min / RPO <= 5 min.
- Format, lint, full test suite, `uv lock --check` and compose validation pass.

## Commit message

`P-13: backup & DR — pg_dump + L0/L1 archives, wal-g PITR, Redis persistence, S3 retention and DR runbook`

(Only commit on explicit user request.)
