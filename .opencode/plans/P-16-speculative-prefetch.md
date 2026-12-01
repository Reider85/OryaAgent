# P-16 — Speculative pre-fetcher: read-ahead from the LLM stream

> Ticket: P-16 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:136`, detailed spec `analytics/old/BACKLOG5.md:1096-1158`; v7 context `analytics/PROMPT_PRODUCTION.md:268`) | Estimate: 1 day | Status: executed

## Spec summary

- Parse `astream_events(..., version="v2")` on the fly; on a partial `read` tool call start the read immediately in a detached task so the tool node's later call is a cache hit.
- Only `read`; an `edit` following a `read` reuses the warmed file. Max 5 concurrent pre-fetches; overload/errors are skipped silently.
- Metrics: `orya_prefetch_hit_total`, `orya_prefetch_miss_total`; DoD-12 (`tests/e2e/test_prod_dod.py:602-615`) auto-unskips when `app.core.prefetch.SpeculativePrefetcher` exists.

## Decisions & deviations

- `ORYA_PREFETCH_ENABLED=false` by default (operator choice): dev/test/UI streams stay byte-identical; counters are still exported at zero. `ORYA_PREFETCH_MAX_CONCURRENT=5`.
- Hook lives in `app/core/agent.py::_stream_normalized`, the only production `astream_events` consumer (covers JSON, SSE and resume); `graph.py` never streams, so the spec's "wrap graph.py" is inapplicable.
- Pre-fetch goes through `read.ainvoke()` and the M-21 `get_cache()` seam (`build_cache_key("read", args, mtime_ns)`); the spec's raw `orya:tool_cache:read:{sha256(path)}` Redis key would never be read by the real tool.
- Real streamed chunks carry partial JSON *strings* in `tool_call_chunks`; a per-call accumulator parses as soon as a path is available and dedupes by call index. `hit` = a real `read` tool result served from the warmed cache; `miss` = scheduled prefetch not reused by the turn's end.
- Skip/overload/path failures emit `prefetch.degraded=true` spans and `orya_prefetch_skip_total{reason}` but never surface in the UI (PROMPT_PRODUCTION.md:19). No semaphore acquisition is ever awaited inside the stream: `_inflight` gates scheduling, the semaphore bounds task execution.
- TTL comes from the shared cache (`ORYA_CACHE_TTL_SECONDS`); no second TTL setting. No Redis client of its own — the cache seam owns that.

## Files

New:
- `app/core/prefetch.py` — `SpeculativePrefetcher`, `stream_with_prefetch`, singleton + stats, `prefetch.read` spans.
- `tests/unit/test_prefetcher.py`.
- `.opencode/plans/P-16-speculative-prefetch.md`.

Updated:
- `app/core/agent.py` — stream wrapped by `get_prefetcher().stream_with_prefetch(...)`.
- `app/core/config.py` — `prefetch_enabled`, `prefetch_max_concurrent`.
- `app/api/metrics.py` — renderer, docstring, route composition.
- `tests/unit/test_api_metrics.py` — P-16 HELP/TYPE assertions.
- `README.md`, `.env.example` — env reference (enforced by `tests/unit/test_readme.py`).

## Verification

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_prefetcher.py tests/unit/test_api_metrics.py tests/unit/test_agent_runtime.py tests/unit/test_readme.py tests/e2e/test_prod_dod.py -q
uv run pytest
```

Untracked WIP files `003_contracts_notifications.sql/.py` and modified `memory_l1.db` are pre-existing and unrelated to P-16.

## DoD

- Kill-switch off = no prefetch tasks, unchanged stream; on = partial `read` warms the cache before the tool node executes.
- `edit` never triggers a prefetch; concurrency cap skips extra hints without awaiting; no user-visible errors.
- `orya_prefetch_hit_total`, `orya_prefetch_miss_total`, `orya_prefetch_skip_total{reason}` present in `/metrics` (zero-valued HELP/TYPE with the switch off).
- Degradations recorded as `prefetch.degraded=true` spans; no raw paths in span attributes (SHA-256 prefix only).

## Commit message

`P-16: speculative read-ahead prefetcher with bounded detached cache warming (...)`

(Only commit on explicit user request.)
