# P-21 — SymbolicClassifier (LLM bypass для rename/format)

> Spec: `analytics/PROMPT_PRODUCTION.md` §5 (215–258). Dependencies: B-25, B-26, B-29.

## Decisions

1. All four intents are classified (`rename`, `format`, `organize_imports`,
   `extract_variable`), but only tools that actually exist are executed.
   `lsp.format` / `lsp.organize_imports` (P-32) and the P-31 transport fix are
   out of scope; those intents increment `orya_symbolic_shortcut_fallback_total`
   and take the regular executor path.
2. `classify(prompt)` is synchronous (regex table only); `classify_async()` adds
   the LLM-mini fallback so the literal AC tests stay await-free.
3. Integrated into both the tri-model batch pipeline (planner phase) and the
   interactive agent loop (pre-`agent` node). Kill-switch
   `SYMBOLIC_SHORTCUT_ENABLED=false` by default.
4. A rename spanning more than `SYMBOLIC_RENAME_MAX_FILES` files is prepared but
   not executed: in the interactive graph it goes through the `human` gate; the
   tri-model pipeline has no such node and falls back to the executor.

## Implementation

- `app/core/config.py`: `symbolic_shortcut_enabled`, `symbolic_classifier_model`,
  `symbolic_rename_max_files` (no `_YAML_FALLBACKS`, like A-18/A-20).
- `app/core/workflow/symbolic_classifier.py` (new): `SYMBOLIC_PATTERNS` table of
  `(id, regex, tool, arg_map)`, `SymbolicClassifier.classify` / `classify_async`,
  `try_symbolic_shortcut()` executing the tool under a `policy.check` gate with
  injection detection and `agent.symbolic_shortcut` span emission.
- `app/core/workflow/prompts.py`: `SYMBOLIC_CLASSIFIER_PROMPT` (JSON-shape).
- `app/core/workflow/symbolic_metrics.py` (new): counters + `get_symbolic_stats()`
  (usage gauge = shortcuts / turns).
- `app/api/metrics.py`: `_render_symbolic_metrics()` with HELP/TYPE always
  present, wired into `/metrics`.
- `app/core/workflow/state.py` / `tri_model.py`: `plan → symbolic|execute`,
  `symbolic → test|execute`, tester failure → one bounded executor retry;
  `TurnResult.symbolic_used`.
- `app/core/graph.py` / `agent.py`: `START → symbolic → agent|human|END`;
  `build_session_graph()` passes `session_id`.
- `README.md`, `.env.example`: env-var reference (required by `test_readme.py`).
- `tests/unit/test_symbolic_classifier.py` (new), `tests/unit/test_config.py`.

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → full pytest.
P-21 DoD probe (`tests/e2e/test_prod_dod.py::test_dod_v7_power_features[P-21-symbolic]`)
now activates: module + `orya_symbolic_shortcut_usage` are present.
