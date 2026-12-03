# P-27 — AGENTS.md loader (Python)

> Spec: `analytics/PROMPT_PRODUCTION.md:1066-1151` (Приложение A, A.1–A.5). Commit prefix: `P-27: agents_md loader (...)`.

## Decisions

1. `build_system_prompt(state, tools)` stays synchronous; AGENTS.md is loaded asynchronously once per turn in `app/api/sessions.py` and bound via a ContextVar (`agents_md_scope`). `_agents_md_prompt_fn` rebinds it around the synchronous prompt seam.
2. `agents_md_block()` lives in `build_stable_prefix`, ahead of dynamic git/memory sections, so the A-19 cacheable prefix is preserved. `PROMPT_SCHEMA_VERSION` bumped v2→v3; source signatures added to `epoch_components()`.
3. Full `ORYA_AGENTS_MD_*` settings cluster (enabled, global_dir, filenames, instruction_globs, two byte budgets, reference depth, shell timeout/output cap) with YAML fallbacks under `agents_md.*`. List fields use `NoDecode` so CSV/JSON env values both work.
4. Write protection: `PermissionPolicy.check()` returns `ask` (with `no_persist=True`) before session/allow-list rules; `write`/`edit` additionally refuse a protected path unless the human node marked it approved for the current turn (ContextVar). `always` never persists for protected files; unknown resume answers still deny.
5. `FrontmatterError` is raised for non-mapping YAML after one `fallback_sanitization()` retry; errors reach `errors[]`, `on_error` (emit_span + log) and the user, never an uncaught exception.
6. Shell substitution uses `create_subprocess_shell` where available and a thread-based fallback on ProactorEventLoop (Windows), keeping the timeout/cap/untrusted framing identical.

## Implementation

- New: `app/core/agents_md/{__init__,models,confinement,discovery,reader,frontmatter,references,api,context}.py`.
- Config: `app/core/config.py` fields + `_YAML_FALLBACKS` + path/list validators.
- Wiring: `app/api/sessions.py` (turn + resume preload), `app/core/prompt.py`, `app/core/epoch.py`, `app/core/permissions.py`, `app/core/graph.py`, `app/tools/{write,edit}.py`.
- Tests: five new `tests/unit/test_agents_md_*.py` files; extensions to `test_prompt.py`, `test_epoch.py`, `test_permissions.py`, `test_tools.py`, `test_config.py`.
- Docs: README AGENTS.md section + env table, `.env.example`, `docs/agents-md-test-plan.md`.

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → `uv run pytest`.

## Commit message

`P-27: agents_md loader (discovery, safe reader, frontmatter, references, write-protection)`
