# P-24 — Concurrent Tester (extension of B-25 tri-model)

> Spec: `analytics/PROMPT_PRODUCTION.md` §8 (358–394); `analytics/BACKLOG.md` §P-24 (941–985). Dependencies: B-25, B-24, P-23.

## Decisions

1. B-25 shipped only a sequential `_test_node` and an unused `concurrent_tester` flag, so P-24 **creates** `_test_concurrent_node` instead of extending it. The v6 path and existing tri-model tests stay unchanged: activation is `ORYA_CONCURRENT_TESTER_ENABLED` (default `false`) or `TriModelPipeline(concurrent_tester=True)`.
2. Partial diffs come from a real v2 stream inside the executor node: `bound.astream_events(messages, version="v2")` with fallback to `astream()` and finally `ainvoke()`. The graph's `ainvoke` wrapper is kept; `astream_turn()` is added as the v2 event facade. No changes to `/sessions` SSE (still the v6 agent loop).
3. `parse_partial_diff()` is the only diff parser: fenced blocks (open/closed) → `ast.parse` for Python, `code_chunker.chunk_code` (tree-sitter) for other languages. Without an AST-capable parser the snapshot is `degraded` and the tester is not started (fail-closed).
4. Every chunk produces a new frozen `PartialDiff` snapshot; the tester receives one snapshot and its own state copy. No mutable partial-diff state is shared between runs (B-24/P-23 snapshot convention).
5. The tester only checks early-checkable criteria (deterministic hints such as `endpoint`, `exists`, `route`, `symbol`). An early fail requires a syntactically valid snapshot and confidence ≥ 0.8; it sets `state.early_abort_executor`, cancels the stream (polling the abort event every 20 ms, so stops ≤100 ms) and reuses the partial verdict instead of the final tester call. A closed malformed block cancels the tester and reruns the full `_test_node` on the final diff.
6. Spans: `agent.test.concurrent` (start + verdict), `agent.test.early_abort`, plus `concurrent=True`/`early_abort` on `agent.execute`/`agent.test`. Metrics: `orya_tri_model_early_abort_total`, `orya_tri_model_concurrent_total`, `orya_tri_model_partial_restart_total`; `orya_tri_model_verdict{verdict}` is reused unchanged.

## Implementation

- `app/core/config.py`: `concurrent_tester_enabled`, `concurrent_tester_max_diff_chars`, `concurrent_tester_abort_ms`, `concurrent_tester_min_confidence` + YAML fallback block.
- `app/core/workflow/partial_diff_parser.py` (new): `PartialDiff`, `parse_partial_diff`, `partial_checkable_criteria`.
- `app/core/workflow/state.py`: `dfc`/`partial_diff`/`partial_verdict`/`early_abort_executor`/`test_restarted` keys; `Verdict.is_early_fail` (+ dict round-trip).
- `app/core/workflow/metrics.py`: early-abort/concurrent/restart counters; `app/api/metrics.py`: renderer with always-present HELP/TYPE (activates the P-24 DoD probe).
- `app/core/workflow/tri_model.py`: streaming executor + tool-call chunk aggregation, `_test_concurrent_node`, early-abort controller, `_test_node` verdict reuse, `astream_turn()`.
- `tests/unit/test_concurrent_tester.py` (new): parser, concurrency span, ≤100 ms abort, metric increment, malformed restart, flag-off fallback; plus metric endpoint assertion. DoD probe in `tests/e2e/test_prod_dod.py` activates automatically.

## Verification

`uv run ruff format .` → `make lint` → `uv run pytest tests/unit/test_concurrent_tester.py tests/unit/test_tri_model.py tests/unit/test_api_metrics.py tests/e2e/test_prod_dod.py` → `uv run pytest`.

## Commit message

`P-24: Concurrent Tester — partial-diff streaming, AST parser, early abort, spans/metrics`
