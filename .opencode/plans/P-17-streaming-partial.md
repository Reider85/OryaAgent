# P-17 — Streaming partial results: explicit partial/final SSE labels

> Ticket: P-17 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:137`, detailed spec `analytics/old/BACKLOG5.md:1162-1199`; component `analytics/old/ARCHITECT5.md §6.9`) | Estimate: 1 day | Status: executed

## Spec summary

- Long-running tools show intermediate progress instead of a spinner (TRIZ #21 Rushing). P-05 already implemented `reindex_codebase` progress via LangChain custom `tool_progress` events normalized by `app/core/agent.py::_stream_normalized` and rendered by the Chainlit progress bar.
- P-17 completes the transport contract: every SSE payload carries an explicit `"label": "partial" | "final"`, `tool_progress` keeps `partial: bool` in sync with the label, and `?partial_results=false` switches `/sessions/{id}/messages` and `/resume` to a final-only stream.
- DoD-13 (`tests/e2e/test_prod_dod.py`, `test_dod_streaming_partial_results`) is no longer skipped: `partial_results` appears in `/openapi.json` and `app.core.streaming_partial` / `app.api.sessions.StreamingMode` define the label vocabulary.

## Decisions & deviations

- The spec's `AsyncIterator[str]` tool generator is not used: LangChain's `dispatch_custom_event("tool_progress", ...)` seam from P-05 already streams partial results out of long tools without breaking the `str` tool-return contract or the M-21 cache/ToolNode assumptions. Only `reindex_codebase` currently emits progress.
- `part=ial` vs `final` classification lives in a new `app/core/streaming_partial.py` seam (`StreamingMode`, `PartialLabel`, `label_for`, `label_frame`, `PartialResultTracker`), applied at the SSE serialization layer in `app/api/sessions.py::_sse_turn` — `app/core/agent.py` normalized events stay unchanged, so JSON paths and runtime unit tests keep their shape.
- `partial_results: bool = Query(True)` on both SSE endpoints: default streams labelled partials (additive `"label"` field, legacy keys preserved); `false` drops `token`, `tool_start` and partial `tool_progress` frames, while `done.reply` keeps the full answer for clients that rely on the fallback (Chainlit `_render_events`).
- Constraint «не стримить partial для коротких tools (< 1 сек)»: default `ORYA_STREAMING_PARTIAL_MIN_DURATION_SECONDS=0` (tool-side emission already limits progress to `reindex_codebase`, and synthetic progress in existing tests has zero elapsed time). Setting `1.0` enables a monotonic-clock duration guard in `PartialResultTracker` that suppresses partial progress from tools finishing too fast; terminal (`partial=False`) frames are never suppressed.

## Files

New:
- `app/core/streaming_partial.py` — label vocabulary, event classification, frame stamping/filtering, short-tool guard.
- `tests/unit/test_streaming_partial.py`.
- `.opencode/plans/P-17-streaming-partial.md`.

Updated:
- `app/api/sessions.py` — `partial_results` query flag on `/messages` and `/resume`, `_sse_turn` labelling/filtering, `StreamingMode` re-export.
- `app/core/config.py` + `ENV.md` — `streaming_partial_min_duration_seconds` (`ORYA_STREAMING_PARTIAL_MIN_DURATION_SECONDS`).
- `app/ui/chainlit_app.py` — `_progress_step` prefers `label` over `partial` for the `(partial)` / `(final)` marker.
- `app/acp/adapter.py` — final `tool_progress` maps to `completed` rather than `in_progress`.
- `tests/unit/test_api_sessions.py`, `tests/unit/test_chainlit_app.py`, `tests/unit/test_acp_adapter.py`, `tests/e2e/test_sse_roundtrip.py`, `tests/e2e/test_prod_dod.py` — updated SSE contract assertions, final-only mode, label handling, DoD-13 activated.
- `docs/README_FULL.md`, `analytics/README.md` — SSE frame contract with `label`, `partial_results` flag, roadmap status (`P-34` is the only remaining PROD ticket).

## Verification

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_streaming_partial.py tests/unit/test_api_sessions.py tests/unit/test_readme.py tests/unit/test_chainlit_app.py tests/unit/test_acp_adapter.py tests/e2e/test_sse_roundtrip.py tests/e2e/test_prod_dod.py -q
uv run pytest
```

## DoD

- Every SSE frame has `"label": "partial" | "final"`; `tool_progress` `partial` boolean matches `label`.
- `?partial_results=false` emits only final frames and still delivers the full `done.reply`.
- `test_dod_streaming_partial_results` runs (not skipped) and passes.
- Optional `ORYA_STREAMING_PARTIAL_MIN_DURATION_SECONDS` suppresses short-tool partial progress without dropping final frames.
