# P-10 — LLM-migration framework: sticky canary, session snapshots, rollback

> Ticket: P-10 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:130`, detailed spec `analytics/old/BACKLOG4.md:2092-2107`, `analytics/old/ROADMAP4.md:507-515`) | Estimate: 1 day | Status: executed

## Spec summary

- Zero-downtime model/provider migration: register a new (non-default) model,
  canary ramp 1% → 5% → 25% → 50% → 100%, eval comparison/alert on regression,
  rollback on any anomaly, snapshot sessions before migration.
- Approved scope: core seam + DB + REST API + metrics + tests; no Next.js UI.
- Approved semantics: lazy per-session snapshot on first canary assignment;
  automatic rollback from turn outcomes plus a manual endpoint.

## Decisions & deviations

- Spec suggests `orya_sessions.llm_models` and revision `007_llm_models`; actual
  repo head is `0005_ab_framework`, tables have no `orya_` prefix. Use
  `0006_llm_migration_framework` with `llm_migrations` + `llm_migration_snapshots`
  (both tenant-isolated with RLS like P-07 tables).
- Config fallback mirrors P-07: DB → `ORYA_LLM_MIGRATION_CONFIG` JSON →
  `llm_migration:` YAML (a block accessor, not `_YAML_FALLBACKS`, matching
  `experiments_block()`) → empty. Kill-switch `ORYA_LLM_MIGRATION_ENABLED=false`
  is the default, so dev/tests/UI keep the byte-for-byte v6 path.
- Sticky bucket `sha256(salt|migration_id|sticky_key)` — never `random`; only the
  16-hex hash reaches spans/events. The existing `_sticky_key(request)` from
  `sessions.py` (tenant-namespaced) is reused.
- Explicit model/provider overrides (request body or P-07 variant) win: an
  intentional override is never silently replaced by a canary model.
- Migration is applied **before** `resolve_turn_model`, so A-13/A-18 budget
  degradation and the 429 contract remain authoritative.
- Snapshots are written best-effort before switching a session to the canary;
  rollback returns each snapshotted session to its own original model/provider.
- Auto-rollback compares canary vs control error-rate/avg-cost over an in-memory
  window; thresholds and `min_samples` come from the migration config. Every
  DB failure degrades to logs/memory and never reaches the UI as an error.

## Files

New:
- `app/core/llm_migration.py`, `app/db/llm_migration.py`,
  `app/db/migrations/0006_llm_migration_framework.sql`,
  `alembic/versions/0006_llm_migration_framework.py`,
  `app/api/llm_migration.py`.
- `tests/unit/test_llm_migration.py`, `tests/unit/test_llm_migration_api.py`,
  `tests/unit/test_llm_migration_metrics.py`,
  `tests/integration/test_llm_migration_postgres.py`.

Updated:
- `app/db/schema.sql`, `app/core/config.py`, `app/api/sessions.py`,
  `app/core/llm/tracing.py`, `app/api/metrics.py`, `app/main.py`,
  `.env.example`, `README.md`.
- `tests/unit/test_db_schema.py`, `tests/unit/test_alembic.py`,
  `tests/integration/test_db_postgres.py`.

## Verification

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_llm_migration.py tests/unit/test_llm_migration_api.py tests/unit/test_llm_migration_metrics.py tests/unit/test_db_schema.py tests/unit/test_alembic.py -q
uv run pytest
```

Untracked WIP files `003_contracts_notifications.sql/.py` break the migration
naming/1:1 static tests independently of P-10; treat as pre-existing failures.
P-10-scoped tests (21 new tests plus `test_api_sessions`, `test_llm_tracing`,
`test_api_metrics`, `test_experiments`, `test_config`) pass; the full suite has
other pre-existing WIP failures (github-actions, web-sessions, BETA capability
and branching suites) unrelated to this ticket. Ruff is clean for every
P-10-touched file; full-repo lint still reports only the pre-existing WIP files.

## DoD

- Kill-switch off = unchanged model selection path and zero P-10 side effects.
- Sticky assignment is deterministic and PII-free; ramp visits all five phases.
- A session's pre-switch model/provider is snapshotted before the canary turn;
  rollback (manual or automatic) restores that model.
- `/llm-migrations` CRUD/ramp/rollback works; `/metrics` renders P-10 series;
  format → lint → test is green for the P-10 scope.

## Commit message

`P-10: LLM-migration framework with sticky canary, session snapshots and rollback (...)`

(Only commit on explicit user request.)
