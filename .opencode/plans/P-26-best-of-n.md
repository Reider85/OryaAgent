# P-26 — Best-of-N execution (simplified tournament) 🆕

> Spec: `analytics/PROMPT_PRODUCTION.md` §10 (446–484); `analytics/BACKLOG.md` §P-26 (1051–1097). Dependencies: P-23, B-25, A-18.

## Decisions

1. Activation is decided by a **settings threshold**, not a live spend value:
   `tier=tournament` AND `Settings.tournament_max_cost_usd < BEST_OF_N_BUDGET_THRESHOLD_USD (0.05)`.
   The check happens in `TriModelPipeline._tournament_node` **before** P-23's
   `estimated > budget` guard, otherwise a sub-$0.05 budget would degrade to a
   single executor instead of running Best-of-N.
2. The HTTP `/sessions` path and A-18's `normalize_tier("tournament")→large` are
   untouched — `tier` reaches the tri-model graph only through the batch path.
3. `BestOfNResult` mirrors `TournamentResult` so the existing `test` node and
   `TurnResult.tournament_result` consume the winner unchanged; a separate
   `best_of_n_result` key is added for observability.
4. Winner selection is a pure deterministic token-coverage `match_score(diff,
   criteria)`; no judge model, no randomness. Exact ties prefer `models[0]`
   (`winner_idx=0`) and increment a tie-break counter.
5. Executor models come from settings (same alias, two temperatures); N and
   every threshold are configurable — no hardcoded ids/thresholds.

## Implementation

- `app/core/config.py`: 5 new Settings fields after the P-23 block —
  `best_of_n_enabled`, `best_of_n_budget_threshold_usd`, `best_of_n_n`,
  `best_of_n_model`, `best_of_n_temperatures`.
- `app/core/workflow/best_of_n.py` (new): `BestOfNExecutor`,
  `BestOfNResult`, `match_score`. Per-executor `dfc.snapshot()` through the
  injected `run_candidate`; `asyncio.gather(..., return_exceptions=True)`;
  cost estimate → pre-launch degrade via `run_single`; span `agent.best_of_n`
  with `best_of_n.n`/`best_of_n.models`/`best_of_n.winner_idx`/
  `best_of_n.verdict`/`best_of_n.degraded` and `agent.execute.parallel`.
- `app/core/workflow/best_of_n_metrics.py` (new): verdict/tie-break/cost
  counters + `get_best_of_n_stats()` / `reset_best_of_n_stats()`.
- `app/core/workflow/tri_model.py`: injectable `best_of_n_executor` and the
  branch inside `_tournament_node` choosing Best-of-N vs Tournament.
- `app/api/metrics.py`: `_render_best_of_n_metrics()` with
  `orya_best_of_n_total{verdict}`, `orya_best_of_n_tie_break_total`,
  `orya_best_of_n_cost_usd`, `orya_best_of_n_win_rate`; registered in `/metrics`.
  This activates the existing DoD probe in `tests/e2e/test_prod_dod.py`.
- Tests: `tests/unit/test_best_of_n.py` (new), extensions to
  `tests/unit/test_tri_model.py` and `tests/unit/test_api_metrics.py`.
- Docs: `README.md` (P-26 section + metrics list) and `.env.example`.

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → `uv run pytest`.

## Commit message

`P-26: Best-of-N executor (deterministic criteria match, low-budget activation, spans/metrics)`
