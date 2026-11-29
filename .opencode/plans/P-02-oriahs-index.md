# P-02 — oriahs_index: git-sha refs, post-write reindex and registry exposure

> Ticket: P-02 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:122`) | Estimate: 1 day | Status: executed

## Spec summary

- Detailed contract: `analytics/old/BACKLOG4.md:1938-1954` (`POST /index`,
  `external_ref = f"{path}:{git_sha}"` or `path::function_name` for code chunks,
  a real post-write hook replacing the B-10 stub, 5 s debounce).
- v7 relabel: incremental indexing **through MCP** (`PROMPT_PRODUCTION.md:122`);
  the tool must be available to the agent and degrade silently.
- Repo audit before coding: `oriahs_index` already existed as B-03
  (`app/tools/oriahs_index.py`) with the MCP seam, `validate_path`, git-aware
  filtering, caching, security framing and spans/metrics; the MCP facade and
  `POST /index` already existed (P-00). Only the P-02-specific gaps were built.

## Deviations & decisions

- **MCP seam kept** (same decision as P-01): the v4 spec called the backend
  directly; P-00 established `tool → oriahs-mcp HTTP facade → POST /index`, so
  nothing bypasses the facade.
- **git blob sha of the working-tree bytes**, via `git hash-object --no-filters`
  in a worker thread; an uncommitted edit therefore changes `external_ref`.
  The pre-existing sha256 content digest is the fallback when git is missing or
  the command fails. `HEAD:path` was rejected because it ignores uncommitted
  edits. `path::function_name` is deferred to P-03 (no tree-sitter chunker yet).
- **Debounce in the hook, not in the tool**: `write`/`edit` post-hooks schedule
  a per-path `asyncio.Task`, cancelling the previous one (5 s default). The
  hook returns immediately — `app/core/graph.py:751` awaits post-hooks, so a
  blocking sleep there would stall the agent loop. All indexing errors are
  logged and swallowed; the write/edit result is untouched.
- **Kill-switch `ORYA_ORIAHS_INDEX_ENABLED=false`** degrades to the exact
  P-00 fallback message with a `mcp.call` `degraded` span — never a UI error,
  per the PROD priority postulate.
- **Config-resolved TTL** (`ORYA_ORIAHS_INDEX_CACHE_TTL_S`), matching the P-01
  pattern; no settings are bound at import time.
- **Capability/trigger maps unchanged** — `oriahs_index` was already listed in
  `app/core/tools/triggers.py`; filtering remains inert until that seam is wired.
- Drive-by test-only fix: `tests/test_hooks_framework.py` decorator tests were
  registering `*_for_all_tools` hooks into the process-wide registry and
  leaking them (they overwrite tool results in later graph tests). An autouse
  fixture now snapshots/restores the registry. This became visible because P-02
  adds a new `edit` post-hook key.

## Files

- `app/core/config.py` — 3 P-02 Settings fields with legacy aliases.
- `app/core/oriahs_client.py` — `_git_blob_sha()`, optional `external_ref` on
  `_build_index_payload()`, threaded through `index_file()`.
- `app/tools/oriahs_index.py` — kill-switch, config TTL, P-02 docstring.
- `app/hooks/reindex_on_write.py` (new), `app/hooks/__init__.py` — debounced
  post-write hooks for `write`/`edit`.
- `app/tools/__init__.py`, `app/core/tools/__init__.py` — tool re-exported and
  appended to the live registry (9th position).
- `app/core/permissions.py` — allow rule for `oriahs_index`.
- `.env.example`, `README.md` — env reference updated (`test_readme.py` pins
  every env alias).
- Tests: `tests/test_oriahs_index.py`, `tests/unit/test_oriahs_client.py`,
  `tests/unit/test_config.py`, `tests/unit/test_reindex_on_write.py` (new),
  `tests/unit/test_tools.py`, `tests/integration/test_tools_integration.py`,
  `tests/test_hooks_framework.py` (registry cleanup).

## Verification

```powershell
uv run ruff format .
uv run ruff check <changed .py files>
uv run ruff format --check <changed .py files>
uv run pytest tests/test_oriahs_index.py tests/unit/test_oriahs_client.py tests/unit/test_config.py tests/unit/test_readme.py tests/unit/test_tools.py tests/unit/test_reindex_on_write.py tests/integration/test_tools_integration.py tests/integration/test_oriahs_mcp_integration.py
uv run pytest
```

`make lint` is unavailable on this agent shell (no `make` in PATH); the two
ruff commands are its exact equivalent. Full-repo `ruff check .` still reports
the pre-existing WIP errors in the seven untracked contracts/notifications
files; no P-02 file has any. The full suite likewise keeps its pre-existing
failures (`agent.py:564 KeyError: 'pending'`, missing `MDStore.get_session_memory_dir`,
BETA capability/UKB/LSP expectations, Alembic drift from the untracked WIP
migration). P-02 scoped tests are green and P-02 introduced no new failures in
the full run.

## DoD

- `get_tools()` returns 9 tools in canonical order (`oriahs_index` last);
  OpenAI schemas pin `path` as its only required arg.
- `external_ref = <path>:<git blob sha>`, updated on uncommitted edits, with a
  content-digest fallback; `POST /index` contract otherwise unchanged.
- Three writes to one file inside the debounce window produce one index call;
  a disabled tool / failed indexing never surfaces an error to the user.
- Spans `mcp.call` (including `degraded`) and MCP metrics unchanged; no new
  UI error banner.
- `format → lint → test` green for the P-02 scope.

## Commit message

`P-02: oriahs_index git-sha refs, post-write reindex and registry exposure (...)`

(Only commit on explicit user request.)
