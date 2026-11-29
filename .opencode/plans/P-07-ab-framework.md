# P-07 — A/B-framework (full): sticky variants, per-variant metrics, sequential testing

> Ticket: P-07 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:127`, detailed spec `analytics/old/BACKLOG4.md:2034-2051`) | Estimate: 2 days | Status: executed

## Spec summary

- `experiment_id` on every session; sticky distribution by `user_id` (never
  `random.random()`); daily metrics — success-rate, avg-cost, avg-steps,
  user-satisfaction; sequential testing; admin UI in Next.js.
- v7 framing (`analytics/PROMPT_PRODUCTION.md:127`): variant configs + metrics
  per variant. Dependency B-09 (basic prompt versioning) is not implemented,
  so P-07 owns the full variant/prompt-version path.
- No prior A/B code existed in `app/`, `tests/` or the Next.js frontend.

## Decisions & deviations

- **DB-backed definitions and events** (per request): new `0005_ab_framework`
  migration adds `experiment_id` / `experiment_variant` to `sessions`,
  tenant-isolated `experiments` and `experiment_events` tables. Both tables
  carry RLS policies like the seven P-06 tables, so `TENANT_TABLES` in
  `tests/unit/test_db_schema.py` grew; `test_alembic.py` head is now `0005`.
- **Config fallback mirrors P-06 tenant policies**: `experiments` DB →
  `ORYA_EXPERIMENTS_CONFIG` JSON → `experiments:` YAML → empty. Bad entries
  are logged and ignored; the framework is killed by
  `ORYA_EXPERIMENTS_ENABLED=false` (default), so dev/tests/UI are unchanged.
- **Sticky hash, no raw PII in spans**: `sha256(salt|experiment|tenant:user)`
  bucket for weighted variants; only the 16-hex `sticky_key_hash` is written
  to spans/events. With auth off the fallback key is the client IP.
- **Real variant effects**: a variant may pin a model alias, provider and
  `prompt_version`. Model selection happens in `sessions.py` between turns
  after the A-13/A-18 resolution, so the 429 budget contract is intact.
  Prompt version is injected through the existing `system_prompt_fn=` seam
  (`build_session_graph` / `build_graph`); no prompt module duplication.
- **Sequential testing**: two-proportion z-test with configurable `alpha`
  and `min_samples` (fixed-alpha repeated evaluation), verdict
  `inconclusive | no_difference | <variant>_wins`. No scipy dependency —
  `math.erfc` for the normal CDF.
- **Degradation over exceptions**: every DB read/write in `app/core/experiments.py`
  is best-effort with an in-memory event ring (5000 rows); feedback, outcome
  recording and assignment failures never surface as UI errors (PROD priority
  postulate). `/metrics` always renders P-07 HELP/TYPE lines.
- **Admin UI lives under the real Next.js app** (`app/web/nextjs/app/admin/
  experiments/`), not the suggested `frontend/` path — there is no `frontend/`
  directory in this repo. Feedback buttons are mounted on the chat tab.

## Files

- `app/db/schema.sql`, `app/db/migrations/0005_ab_framework.sql`,
  `alembic/versions/0005_ab_framework.py`, `app/db/experiments.py` (new),
  `app/db/session_log.py` (experiment columns on `create_session`).
- `app/core/config.py` — `experiments_enabled`, `experiments_config_json`,
  `experiments_block()`.
- `app/core/experiments.py` (new) — definitions, sticky bucket, overrides,
  events, daily aggregation, sequential verdict, spans, counters.
- `app/api/sessions.py` — assignment at create, variant overrides and prompt
  version per turn, outcome callback on SSE and JSON paths, feedback endpoint.
- `app/core/agent.py` — optional `system_prompt_fn` on `build_session_graph`.
- `app/api/experiments.py` (new), `app/api/metrics.py`, `app/main.py`.
- `.env.example`, `README.md` (env table + roadmap marker).
- `app/web/nextjs/app/admin/experiments/{page,ExperimentsPanel}.tsx`,
  `app/web/nextjs/components/ExperimentFeedback.tsx`, `pages/chat.tsx`.
- Tests: `tests/unit/test_experiments{,_api,_metrics}.py` (new),
  `tests/integration/test_experiments_postgres.py` (new, infra-conditional);
  updates to `test_db_schema.py`, `test_alembic.py`, `test_db_postgres.py`.

## Verification

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_experiments.py tests/unit/test_experiments_api.py tests/unit/test_experiments_metrics.py tests/unit/test_db_schema.py tests/unit/test_alembic.py -q
uv run pytest
```

Full-repo ruff/pytest keep any pre-existing WIP failures (untracked
contracts/notifications files, BETA expectations). P-07 introduces none.

## DoD

- Sticky assignment is deterministic and PII-free; two variants receive
  traffic; the kill-switch restores the unchanged v6 path.
- Session rows carry the assignment; variant model/prompt overrides apply on
  both `/messages` and `/resume`; outcomes/feedback are recorded best-effort.
- Daily per-variant metrics and sequential verdicts are served by the API and
  rendered in the Next.js admin page; P-07 counters appear on `/metrics`.
- `format → lint → test` green for the P-07 scope.

## Commit message

`P-07: A/B framework with sticky variants, daily metrics and admin UI (...)`

(Only commit on explicit user request.)
