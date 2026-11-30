# Disaster Recovery runbook (P-13)

Targets: **RPO <= 5 min** (WAL segments archived continuously; Redis AOF `everysec`),
**RTO <= 30 min** (restore drill below). Keep this file next to the operators.

## What is protected

| Layer | Location | Mechanism | Retention |
| --- | --- | --- | --- |
| PostgreSQL | `postgres_data` volume | wal-g WAL archiving + daily base backups | 30 days (base), WAL until pruned |
| PostgreSQL (logical) | `ORYA_BACKUP_DIR` (`/data/backups` in compose) | `pg_dump -Fc` archives | 30 days |
| L0 memory | `ORYA_MEMORY_DIR` (`/data/memory`) | included in every logical archive | 30 days |
| L1 memory | `ORYA_MEMORY_L1_DB` (`/data/memory/memory_l1.db`) | included in every logical archive | 30 days |
| Session JSONL | `ORYA_SESSIONS_DIR` | included in archives + S3 cold archive | 90 days in S3 |
| Redis | `redis_data` volume | AOF every second + hourly RDB snapshot | volume lifetime |
| Off-site | S3 / MinIO bucket `orya-backups` | `orya backup archive` | 90 days |

## Routine operations

```bash
uv run orya backup create                       # dump + L0/L1 + sessions + manifest
uv run orya backup list
uv run orya backup verify <id>
uv run orya backup prune                         # local 30-day retention
uv run orya backup archive <id>                  # requires ORYA_BACKUP_S3_ENABLED=true
uv run orya backup s3-prune                      # S3 90-day retention
```

In compose, run these inside the application container so `pg_dump` sees the
same network and paths:

```bash
docker compose --profile app exec api orya backup create
docker compose --profile app exec api orya backup list
```

Set `ORYA_BACKUP_S3_ENABLED=true` and the standard `AWS_ACCESS_KEY_ID`,
`AWS_SECRET_ACCESS_KEY`, `AWS_DEFAULT_REGION` / `AWS_ENDPOINT_URL` variables,
then install the optional client with `uv sync --extra backup` (the app image
does not ship boto3). Local MinIO uses `http://minio:9000`, bucket
`orya-backups` (created by the compose `minio` service).

`WALG_S3_PREFIX` defaults to `orya/wal`; `backup-worker` (profile `backup`)
pushes a base backup and prunes base backups older than 30 days every day:

```bash
docker compose --profile backup up -d --build
docker compose --profile backup logs backup-worker
```

## Recovery A — logical restore (preferred)

1. Stop writers (the API container) to avoid a split-brain write window:
   `docker compose --profile app stop api`.
2. Identify the archive: `orya backup list` and `orya backup verify <id>`.
3. Dry run: `orya backup restore <id>` — this only unpacks to
   `ORYA_BACKUP_DIR/staging/<id>` and prints the plan.
4. Apply: `orya backup restore <id> --force`. The command first creates a
   **pre-restore safety backup**, then runs `pg_restore --clean --if-exists
   --single-transaction --exit-on-error` and replaces the memory/L1/session
   files. A failed safety dump aborts the restore.
5. Start the API and verify: `orya db current`, `/health`, `orya backup list`,
   and the L0 memory endpoints (`GET /memory`).

## Recovery B — PITR to a timestamp

Use when the logical dump is too old or corruption predates it.

1. Stop the database: `docker compose stop postgres`.
2. Start a scratch Postgres from the custom image with an empty PGDATA and
   mount `postgres_data` elsewhere as a source; restore the newest base
   backup: `wal-g backup-fetch /var/lib/postgresql/data LATEST`.
3. Put `restore_command = '/usr/local/bin/wal-g wal-fetch %f %p'` and
   `recovery_target_time = '<UTC timestamp>'` in `postgresql.auto.conf`,
   create `recovery.signal`, then start Postgres. WAL is fetched from the
   same S3 prefix used by `archive_command`.
4. Verify row counts and `orya db current`, then point the application at the
   restored database and restart it.
5. Take a fresh logical backup immediately after the incident.

## Recovery C — Redis

Redis only holds cache/rate/cost counters (all rebuildable). Restore is
rarely required; if a stale cache must be kept, stop `redis`, copy the AOF
and RDB files from the `redis_data` volume backup, then start it and check
`redis-cli info persistence` (`aof_enabled:1`, `rdb_last_save_time`).

## Recovery D — S3 cold archive

`orya backup archive [id]` uploads the newest (or selected) logical archive
and every session JSONL older than `ORYA_BACKUP_ARCHIVE_RETENTION_DAYS`.
Objects live under `<ORYA_BACKUP_S3_PREFIX>/backups/` and
`<ORYA_BACKUP_S3_PREFIX>/sessions/`. Download with any S3 client, then feed
the archive to Recovery A. `orya backup s3-prune` enforces the 90-day
retention.

## Restore drill (DoD, <= 30 min)

1. Create a fresh backup; note its id and the wall-clock start.
2. Corrupt or drop a scratch database and a copy of the memory dir.
3. Run `orya backup restore <id> --force` against the scratch targets.
4. Verify checksums (`orya backup verify <id>`), row counts, `/health`,
   L0/L1 memory reads, and restore of one session JSONL.
5. Record elapsed time; a result above 30 minutes blocks the release.

## Safety rules

- Never edit or delete archives by hand — use `orya backup prune`.
- `restore` without `--force` never writes to live state.
- Keep the pre-restore safety backup until the incident is closed.
- Do not point PITR and logical restores at different target databases.
