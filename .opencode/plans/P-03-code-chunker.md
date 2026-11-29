# P-03 — Code-chunker: tree-sitter AST chunks for OriaHS indexing

> Ticket: P-03 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:123`) | Estimate: 1 day | Status: executed

## Spec summary

- Detailed contract: `analytics/old/BACKLOG4.md:1957-1975` — `app/tools/code_chunker.py`,
  `tree-sitter-languages` for Python/JS/TS/Go/Rust, chunk functions/classes/
  top-level statements, one OriaHS document per chunk, metadata `path`,
  `symbol_name`, `symbol_type`, `start_line`, `end_line`.
- v7 framing: `analytics/PROMPT_PRODUCTION.md:73,101` (tree-sitter code-chunker
  for OriaHS indexing).
- P-02 explicitly deferred `external_ref = path::function_name` to this ticket
  (`.opencode/plans/P-02-oriahs-index.md:26`).

## Decisions & deviations

- **10th registered tool** (per request): appended after `oriahs_index` in the
  live registry; canonical `read…glob` prefix untouched. `app/core/tools.py` is
  shadowed by the package but mirrored for convergence.
- **Strict tree-sitter, no line-based fallback** (per request). Compatible
  version pair pinned in `pyproject.toml`: `tree-sitter>=0.20.4,<0.21.0` with
  `tree-sitter-languages>=1.10.0`. The published `tree-sitter-languages` 1.10.2
  wheels call the pre-0.21 `Language(...)` constructor; versions ≥0.21 fail
  with `TypeError: __init__() takes exactly 1 argument (2 given)`. 0.21.3 works
  but emits a `FutureWarning`; 0.20.4 is clean.
- **Chunking inside `OriaHSClient.index_file()`** (per request): one integration
  point covers `oriahs_index`, `index_directory` and the P-02 post-write hook;
  the `index_file(file_path)` MCP contract is unchanged, so no facade tool was
  added. The chunker is imported lazily inside the method to avoid a
  `app.core → app.tools` import cycle at module load.
- **Qualified symbol names** (`Class.method`) plus `~<start_line>` suffixes on
  duplicates keep `external_ref` unique. `package_clause` is not a statement
  (Go), so it is skipped.
- Kill-switch `ORYA_CODE_CHUNKER_ENABLED=false` degrades with a `code.chunk`
  `degraded` span and plain text — never a UI error (PROD priority postulate).

## Files

- `pyproject.toml` — new deps (pinned range); `uv.lock` refreshed by `uv sync`.
- `app/tools/code_chunker.py` (new) — `CodeChunk`, `LANGUAGE_BY_SUFFIX`,
  `SYMBOL_TYPES`, `chunk_code()`, `chunk_file()`, `code_chunker` tool.
- `app/core/oriahs_client.py` — `_build_index_payload()` gains optional
  `attributes`/`title`/`language`; `index_file()` posts one `/index` per chunk
  with `external_ref=<path>::<symbol>` and chunk metadata, aggregating doc ids.
- `app/core/config.py` — 2 env-only fields with legacy-free `AliasChoices`.
- `app/tools/__init__.py`, `app/core/tools/__init__.py`, `app/core/tools.py`,
  `app/core/tools/triggers.py`, `app/core/permissions.py` — 10th tool exposure.
- `.env.example`, `README.md` — env reference (pinned by `test_readme.py`).
- Tests: `tests/unit/test_code_chunker.py` (new), `tests/unit/test_oriahs_client.py`
  (chunked path + legacy tests pin the kill-switch), `tests/unit/test_config.py`,
  `tests/unit/test_tools.py`, `tests/integration/test_tools_integration.py`.

## Verification

```powershell
uv sync
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_code_chunker.py tests/unit/test_oriahs_client.py tests/unit/test_config.py tests/unit/test_tools.py tests/integration/test_tools_integration.py tests/unit/test_readme.py tests/test_oriahs_index.py tests/unit/test_reindex_on_write.py -q
uv run pytest
```

`make` is unavailable on the agent shell; the two ruff commands are its exact
equivalent. Full-repo ruff/pytest keep any pre-existing WIP failures (untracked
contracts/notifications files, agent.py:564, MDStore, BETA expectations,
Alembic drift); P-03 introduces none.

## DoD

- 5 languages produce function/class/statement chunks with the 5 required
  metadata fields; unsupported files return no chunks.
- Code files index as N separate OriaHS documents `path::symbol`; non-code
  files keep the P-02 `path:git-sha` contract; kill-switch restores it for code.
- `get_tools()` returns 10 tools in canonical order and every order/schema test
  is updated; the new tool is read-only-allowed and cache-backed.
- `format → lint → test` green for the P-03 scope.

## Commit message

`P-03: tree-sitter code chunker with per-chunk OriaHS indexing (...)`

(Only commit on explicit user request.)
