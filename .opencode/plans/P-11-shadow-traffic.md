# P-11 — Shadow-traffic: dual prompt-version runs without touching the reply

> Ticket: P-11 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:131`, detailed spec `analytics/old/BACKLOG4.md:2111-2124`, `analytics/old/ROADMAP4.md:517-523`) | Estimate: 1 day | Status: executed

## Spec summary

- Shadow mode for a new prompt version: on every request compute both variants
  (old + new), log both into a `search_events`-analog, and return only the old
  one to the client. Parallel calls; nothing shared or user-visible on failure.
- Dependency: P-07 sticky A/B framework — the *other* experiment variant
  supplies the shadow `prompt_version` (plus optional model/provider).

## Decisions & deviations

- Full second graph run (operator choice), not a single duplicate LLM call:
  `build_session_graph("shadow:<turn_id>", checkpointer=None, policy=_ShadowDenyPolicy,
  system_prompt_fn=_versioned_prompt_fn(shadow_version))` + `run_turn`.
- Side-effect isolation instead of a subprocess: a minimal `PolicyLike` that
  denies all six `get_tools()` tools (no permission audit spans), no
  checkpointer (no interrupt/checkpoint writes), no cost identity (no user
  budget billing), no tenant/epoch/migration span contexts copied, own trace
  id — the shadow shares no mutable state with the turn.
- `get_llm(..., trace=False)` is an additive, opt-out keyword on the LLM seam:
  shadow calls emit no priced `llm.call` spans, so `_turn_usage()` in
  `sessions.py` (P-07/P-10 outcome accounting) cannot count them.
- Event sink: `ORYA_MEMORY_DIR/shadow_events.jsonl`, append-only under a
  `threading.Lock` with one `os.write` + `fsync`, rotated once at 10 MB. Two
  rows correlated by `turn_id` (`role=primary|shadow`); only hashes/metrics,
  never raw prompt or reply (PII-free). No DB migration.
- Pre-flight budget gate uses `price_usd()` with a fixed token assumption and
  `ORYA_SHADOW_MAX_COST_USD`; over the cap the shadow degrades with
  `shadow.degraded=true` and a counter, before any network call.
- `POST /sessions/{id}/resume` is deliberately not shadowed: it answers a
  permission interrupt and carries no new prompt version.
- `ORYA_SHADOW_TRAFFIC_ENABLED=false` is the default, so dev/tests/UI run
  exactly one graph as before. A P-07 DB experiment defined only through the
  admin API is visible after the next config reload; config-defined
  experiments work immediately.

## Files

New:
- `app/core/shadow_traffic.py` — plan, isolated detached run, JSONL events,
  `shadow.call` span, process-local counters.
- `tests/unit/test_shadow_traffic.py`, `tests/unit/test_shadow_traffic_metrics.py`.
- `.opencode/plans/P-11-shadow-traffic.md`.

Updated:
- `app/core/config.py` — `shadow_traffic_enabled`, `shadow_max_cost_usd`.
- `app/core/llm/factory.py` — `trace: bool | None` opt-out.
- `app/api/sessions.py` — schedule before the primary turn (JSON + SSE),
  append the primary event on completion.
- `app/api/metrics.py` + test_api_sessions.py — renderer and route wiring tests.
- `.env.example`, `README.md` — env reference (covered by `test_readme.py`).

## Verification

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_shadow_traffic.py tests/unit/test_shadow_traffic_metrics.py tests/unit/test_api_sessions.py tests/unit/test_readme.py -q
uv run pytest
```

Untracked WIP files `003_contracts_notifications.sql/.py` break the migration
naming/1:1 static tests independently of P-11; treat as pre-existing failures.

## DoD

- Kill-switch off = no task, no events, no new spans, unchanged reply.
- With an assignment: the first non-assigned P-07 variant is shadowed in a
  separate graph; the client sees only the primary reply.
- Tools are denied, no checkpointer/cost identity is shared, all failures are
  silent and counted; over-budget runs degrade before the model call.
- Both variants appear as correlated JSONL rows; `shadow.call` spans and
  `orya_shadow_*` series are exported.

## Commit message

`P-11: shadow-traffic dual prompt-version runs with isolated graph and JSONL events (...)`

(Only commit on explicit user request.)
