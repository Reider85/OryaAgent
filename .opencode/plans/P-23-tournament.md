# P-23 — TournamentExecutor + judge-mcp 🆕

> Spec: `analytics/PROMPT_PRODUCTION.md` §7 (313–354); `analytics/BACKLOG.md` §P-23 (879–937). Dependencies: B-25, A-18, B-24.

## Decisions

1. `tier=tournament` from the B-25 planner activates a new `tournament` node in
   `TriModelPipeline`; `TOURNAMENT_ENABLED` defaults to **true**, A-18's
   `normalize_tier("tournament")→large` and the v6 `tier=None` path stay
   untouched. Tool permissions/injection handling stay in `_execute_node` via
   an injected `run_candidate` callback.
2. The tournament owns its bounded 2 replans on judge disagreement; the
   tri-model `test → replan` edge is skipped for tournament turns (no 2+2).
3. Cost guard runs **before** fan-out (`TOURNAMENT_MAX_COST_USD`, default
   $0.10); degrade uses the regular single-executor path with
   `tournament.degraded=true`.
4. Each executor gets its own `dfc.snapshot()` (B-24); DFC is never shared.
5. `judge.select_winner` is an MCP server following the `oriahs_mcp.py`
   pattern (official SDK + HTTP facade + stdio) and ships as an `app`-profile
   compose service on 8766. `JUDGE_MCP_ENABLED=false` locally uses the same
   judge coroutine in-process so tests need no infra.
6. Models are `models.yaml` aliases from `TOURNAMENT_MODELS` / YAML
   `tournament.models`; no model id is hardcoded.

## Implementation

- `app/core/config.py`: 9 new Settings fields + `tournament_block()`.
- `app/core/workflow/prompts.py`: `JUDGE_PROMPT` (JSON `winner_idx`).
- `app/mcp/judge_mcp.py` (new): SDK server, `create_http_app`, stdio entry
  point, `select_winner` (span `judge.call` with `judge.model`/`judge.cost`),
  `select_winner_via_mcp` client with `mcp.call` span + MCP metrics.
- `app/core/workflow/tournament.py` (new): `TournamentExecutor.run(plan,
  criteria, budget_usd=0.10)`, `ExecutorCandidate`, `TournamentResult`,
  `agent.tournament` span, cost degrade, bounded replans, symbolic fallback.
- `app/core/workflow/tournament_metrics.py` (new): verdicts, cost, wins,
  replans, degrades; `app/api/metrics.py`: `_render_tournament_metrics()` with
  `orya_tournament_total{verdict}` / `orya_tournament_cost_usd` /
  `orya_tournament_win_rate` / `orya_tournament_replan_total` /
  `orya_tournament_degraded_total`.
- `app/core/workflow/state.py` / `tri_model.py`: `tournament` graph node,
  per-candidate DFC snapshot via state `dfc`, injected executor model via
  `executor_model`, `TurnResult.tournament_result`.
- `deploy/Dockerfile.judge-mcp`, `docker-compose.yml` (`judge-mcp` service,
  api env/depends_on), `README.md`, `.env.example`.
- Tests: `tests/unit/test_tournament_executor.py`, `tests/unit/test_judge_mcp.py`,
  plus extensions to `test_tri_model.py`, `test_api_metrics.py`,
  `test_config.py`, `test_docker_compose.py`; the P-23 DoD probe
  (`tests/e2e/test_prod_dod.py`) activates automatically.

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → `uv run pytest`.

## Commit message

`P-23: TournamentExecutor + judge-mcp (parallel executors, cost degrade, bounded replans, spans/metrics)`
