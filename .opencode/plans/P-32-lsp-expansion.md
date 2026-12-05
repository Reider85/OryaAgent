# P-32 — LSP expansion: 9 серверов + format/imports/call-hierarchy

> Spec: `analytics/PROMPT_PRODUCTION.md` §24.5 (938–970). Dependencies: P-31 (`b2fa6b0`).

## Decisions

1. `LANGUAGE_LSP_CONFIGS` (`app/core/lsp/config.py`) becomes the single source of truth;
   `LSPBus._initialize_server_configs` is removed. Extension mapping is collision-free.
2. New `app/core/lsp/registry.py` owns PATH capability detection, lazy start,
   idle reap (10 min) and LRU cap (6 servers); disabled languages degrade to
   read+grep without raising into the agent loop.
3. All ten LSP tools (7 existing + 3 new) are appended to the live
   `get_tools()` registry; the canonical six-tool prefix never moves.
   `lsp_format` / `lsp_organize_imports` stay permission-gated (write),
   `lsp_call_hierarchy` is read-only and allowlisted.
4. Symbolic shortcut (P-21) arg map for format/organize_imports changes
   `file` → `file_path` so the new tools actually activate the bypass.
5. Docker: separate `deploy/Dockerfile.lsp-full` + optional `lsp-full` compose
   profile; base image stays unchanged. Bare compose remains infra-only.

## Implementation

- `app/core/lsp/config.py`: 9 new servers, `frontend` split, helper commands.
- `app/core/lsp/bus.py`: config conversion, runtime methods for formatting,
  organize-imports and call hierarchy, `lsp.call` spans + metrics hooks.
- `app/core/lsp/registry.py` (new): capability detection / lifecycle.
- `app/core/config.py`, `README.md`, `.env.example`: P-32 settings + docs.
- `app/tools/lsp.py`, `app/core/tools/__init__.py`, `app/core/tools.py`,
  `app/core/permissions.py`, `app/mcp/lsp_mcp.py`, `app/core/lsp/__init__.py`,
  UKB/capability/trigger/skill registries: 3 new tools end-to-end.
- `app/core/prompt.py`: dynamic available-capabilities note (after cacheable prefix).
- `app/core/lsp/metrics.py` (new), `app/api/metrics.py`: Prometheus series.
- `deploy/Dockerfile.lsp-full`, `docker-compose.yml`, `Makefile`: lsp-full profile.
- Tests: `tests/unit/test_lsp_registry.py`, `test_lsp_metrics.py`,
  `test_lsp_tools.py`, `tests/integration/test_lsp_format.py` + updates to
  existing LSP/tools/config/prompt/compose tests.

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → full `uv run pytest`.
