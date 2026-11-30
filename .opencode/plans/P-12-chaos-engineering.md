# P-12 — Chaos engineering: in-process fault injection with silent degradation

> Ticket: P-12 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:132`, detailed spec `analytics/old/BACKLOG4.md:2128-2142`, `analytics/old/ROADMAP4.md:525-533`) | Estimate: 1 day | Status: executed

## Spec summary

- Weekly chaos scenarios in CI (Sunday 06:00 UTC, non-prod), 4 scenarios: kill OriaHS, kill PostgreSQL, delay LLM, fill Redis.
- Postcondition checks in CI; a failed postcondition blocks the release. No chaos/error banner in the UI — every failure degrades through an existing fallback and is reported only in spans/metrics.

## Decisions & deviations

- Deterministic **in-process** harness (`app/core/chaos.py`) instead of killing Docker containers: reproducible in CI, no infra dependency, no real downtime. Faults are injected at the four existing resilience seams; recovery is the already-shipped fallback (grep / MemorySaver / retry+budget / cache-miss).
- Four fixed faults with one effect each:
  - `oriahs_down` → `httpx.ConnectError` inside `OriaHSClient.health()`/`_post()` → existing retry → `ORIAHS_FALLBACK_MESSAGE` / `degraded` readiness.
  - `postgres_down` → `OSError` before `asyncpg.create_pool()` → `resolve_checkpointer()` → `MemorySaver` with `degraded=True`.
  - `llm_delay` → `await asyncio.sleep()` before each attempt in `_ainvoke_with_retry` (5 s default from settings; 0.01 s in tests).
  - `redis_full` → OOM-shaped exception inside `CacheWrapper.get/set` `try` blocks → miss / skipped write.
- Control surface: programmatic `activate()/deactivate()/clear()/chaos_scope()` plus `ORYA_CHAOS_FAULTS` auto-activation in the FastAPI lifespan. No new HTTP endpoint (no extra attack surface). `count=1` auto-deactivates after one injection so recovery paths can be tested.
- Kill-switch `ORYA_CHAOS_ENABLED=false` by default; `ORYA_ENV=prod` gets a soft warning (controlled prod drills remain possible). Every injection emits a `chaos.injection` span and bumps `orya_chaos_injection_total{fault}`.
- Fault state is process-local behind `threading.RLock`; settings are read through `get_settings()` (never at import time).

## Files

New:
- `app/core/chaos.py` — fault enum, activation registry, inject/delay helpers, stats.
- `tests/chaos/__init__.py`, `tests/chaos/conftest.py`, `tests/chaos/_fakes.py`, `tests/chaos/test_scenarios.py`.
- `tests/unit/test_chaos_harness.py`, `tests/unit/test_chaos_workflow.py`.
- `.github/workflows/chaos.yml` — Sunday 06:00 UTC + `workflow_dispatch` gate.
- `.opencode/plans/P-12-chaos-engineering.md`.

Updated:
- `app/core/config.py` — `chaos_enabled`, `chaos_faults`, `chaos_llm_delay_seconds` (+ prod warning).
- `app/core/oriahs_client.py`, `app/db/__init__.py`, `app/core/graph.py`, `app/core/cache.py` — injection points.
- `app/main.py` — `activate_from_settings()` in the lifespan (additive to unrelated WIP).
- `README.md`, `.env.example` — env reference (covered by `test_readme.py`).

## Verification

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/chaos tests/unit/test_chaos_harness.py tests/unit/test_chaos_workflow.py tests/unit/test_readme.py -q
uv run pytest
```

Untracked `003_contracts_notifications.sql/.py` break the migration naming/1:1 static tests independently of P-12; unrelated worktree edits are left untouched.

## DoD

- Kill-switch off = no injection, no spans, no metrics, unchanged behavior.
- Four postconditions pass without user-visible errors: OriaHS fallback, PG → MemorySaver, LLM delay absorbed, Redis full → miss.
- Each injection is visible as `chaos.injection` span + `orya_chaos_injection_total{fault}`; CI gate runs weekly and on demand.

## Commit message

`P-12: chaos engineering fault-injection harness, four postcondition scenarios and weekly CI gate (...)`

(Only commit on explicit user request.)
