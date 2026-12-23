# P-34 — Planning/todo + generic subagents

> Spec: `analytics/PROMPT_PRODUCTION.md` §24.7 (1007–1038), дубль `PROMPT_GAPS_CONNECTORS.md` §4.7. Dependencies: B-24 (DFC snapshot).

## Decisions

1. Plans are stored in the DFC Persistence layer per `session_id` (`DFC.todos`, mirrored into HOT/Redis, deep-copied in `snapshot()`) and checkpointed in `RecoveryState.todo` — `HooksIntegratedToolNode` invokes tools individually and cannot propagate LangGraph `Command` state from a tool.
2. `todo_write` / `todo_read` + `task` are appended after `web_fetch` in both `get_tools()` registries; canonical prefix untouched. Read-only and allowlisted in the permission policy.
3. `todo_block(state)` is a dynamic prompt suffix after the cacheable prefix; the planner rule (> 3 steps → `todo_write` first) is static in `_BEHAVIOR_RULES_BLOCK`, bumping `PROMPT_SCHEMA_VERSION` to `v7`.
4. `SubagentRunner` runs on an immutable `dfc.snapshot()` in a `dfc_scope` ContextVar, depth ≤ 2 (`task` guarded by `ToolException("depth limit")`), ≤ 4 parallel (`asyncio.Semaphore`), `$0.05` default per-subagent cap with pre-flight degrade (no exception into UI). Default tool subset is read-only; extensions via `ORYA_SUBAGENT_ALLOWED_TOOLS` still pass the permission policy.
5. `todo_write` and subagent status emit one `plan` custom event → normalized SSE `plan` frame → Chainlit/Next.js plan panel and ACP `session/update plan` entries (single source of events). ACP `initial_plan()`/`final_plan()` stay as fallback when no real plan exists.

## Implementation

- `app/core/config.py`, `ENV.md`, `.env.example`, `docs/README_FULL.md`, `analytics/README.md`, `README.md`: settings + docs.
- `app/core/dfc/dfc.py`, `__init__.py`: `todos`, `get_todos`/`set_todos`, `dfc_scope`, `active_dfc`, `ensure_dfc`.
- `app/core/plan_events.py`, `app/tools/todo.py`, `app/tools/task.py`, `app/core/subagents.py` (new).
- `app/core/graph.py`, `app/core/prompt.py`, `app/core/agent.py`, `app/core/tools/__init__.py`, `app/core/tools.py`, `app/core/tools/triggers.py`, `app/core/permissions.py`: state sync, prompt, events, registry, policy.
- `app/acp/adapter.py`, `app/ui/chainlit_app.py`, `app/web/nextjs/components/WebSocketContext.tsx`: plan rendering.
- Tests: `tests/unit/test_todo_tool.py`, `tests/unit/test_subagents.py`, updates to registry/config/prompt/ACP/Chainlit/web-tool tests.

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → full `uv run pytest`.
