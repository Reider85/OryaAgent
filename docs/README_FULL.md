# OryaAgent — Full Guide

**Self-hosted senior Python coding agent with a web UI and long-term memory.** FastAPI + LangGraph + Chainlit + Next.js, 37 LLM providers with 46 aliases, permission-gated tool execution, per-user budgets, hybrid L0/L1/L2 memory and production-grade observability — all in one Docker-Compose-friendly stack.

> Looking for the short version? See the [root README](../README.md).

![OryaAgent demo](../assets/demo.gif)

## Table of Contents

- [About OryaAgent](#about-oryaagent)
- [Feature Tour](#feature-tour)
- [Requirements](#requirements)
- [Quick Start](#quick-start)
- [Starting and stopping the project](#starting-and-stopping-the-project)
  - [Quick start with Make](#quick-start-with-make)
  - [One-command start](#one-command-start)
  - [Starting the full Docker stack](#starting-the-full-docker-stack)
  - [Pre-built Docker images](#pre-built-docker-images)
  - [Make targets](#make-targets)
  - [Stopping](#stopping)
  - [Logs and health checks](#logs-and-health-checks)
- [Configuration](#configuration)
- [Architecture](#architecture)
- [The Agent Loop](#the-agent-loop)
- [Dynamic Fast Context (DFC)](#dynamic-fast-context-dfc)
- [Tri-Model Pipeline](#tri-model-pipeline)
- [Built-in Tools](#built-in-tools)
- [Long-term Memory](#long-term-memory)
- [LLM Providers](#llm-providers)
- [Hooks, Skills & Branching](#hooks-skills--branching)
- [Security](#security)
- [Observability](#observability)
- [Cost Management](#cost-management)
- [Performance](#performance)
- [API Reference](#api-reference)
- [Web UI: Chainlit UI + Next.js](#web-ui-chainlit-ui--nextjs)
- [CLI](#cli)
- [MCP & ACP](#mcp--acp)
- [Database & Migrations](#database--migrations)
- [Deployment](#deployment)
- [Testing](#testing)
- [Project Structure](#project-structure)
- [Roadmap & Phases](#roadmap--phases)
- [Contributing](#contributing)
- [License](#license)

---

## About OryaAgent

OryaAgent is a self-hosted, production-minded coding agent:

- **A LangGraph state machine** drives every turn: `symbolic → agent → human → tools → assess → (agent | recover)` with a soft `finalize` path, streaming SSE output, an interrupt-driven permission gate and automatic failure recovery.
- **Hybrid long-term memory** across L0 Markdown files, L1 SQLite FTS5 + optional SQLCipher, L2 OriaHS/Qdrant semantic recall, background compaction, LLM extraction and `/learn`.
- **One declarative LLM seam** covers 37 providers and 46 model aliases — Western, Chinese, aggregators and local servers — configured entirely in YAML.
- **Production-grade safety**: bearer-JWT auth, rate limiting, row-level multi-tenancy, prompt-injection detection, session-log encryption at rest, an OS-level bash sandbox and protected instruction files.
- **Cost control**: per-user daily USD budgets with automatic model degrade, tiered complexity routing, tournament / best-of-N fan-outs, provider-native prompt caching and symbolic shortcuts.
- **Full observability**: OpenTelemetry-style spans exported to Langfuse, five Grafana dashboards, Prometheus metrics, a ClickHouse audit trail and W3C trace propagation through MCP.
- **Two clients**: a Chainlit chat UI and a Next.js web UI, both consuming the same FastAPI API; plus an ACP server for editor integration and an MCP client/server boundary.

MVP, ALPHA, BETA and PROD are implemented (see [Roadmap & Phases](#roadmap--phases)).

## Feature Tour

### The agent

- **Deterministic state machine** — `symbolic → agent → human → tools → assess → (agent | recover)` plus `finalize`; ordering is enforced by tests.
- **Interrupt-driven permission gate** — destructive tool calls pause the run and wait for `approve | deny | always` from the UI. Batches are all-or-nothing.
- **Failure recovery** — every tool error is triaged; the model is asked for alternative plans (bounded rounds) and recovery tokens are dropped from the streamed reply.
- **Loop guards** — doom-loop detection, caller-supplied `until(state)` conditions and a soft finalize reserve prevent `GraphRecursionError` from reaching the UI.
- **Streaming-first** — turns stream as SSE: `token`, `tool_start`, `tool_progress`, `tool_end`, `interrupt`, `budget`, `done`, `error`.
- **Token-efficient prompts** — cache-first layout: stable sections first, dynamic git/memory blocks last; DFC HOT context is appended to the cacheable prefix.

### Tools

The active registry exposes 38 built-in tools in capability groups: the six core file/shell tools (`read`, `write`, `edit`, `bash`, `grep`, `glob`), file operations (`list`, `find`, `delete`, `mkdir`, `move`, `copy`, `chmod`), `git`, `pkg`, ten LSP tools, OriaHS indexing/search tools, `memory_search`, `web_search`, `web_fetch`, `todo_write`, `todo_read` and `task`. External MCP tools are bridged as `mcp__<server>__<tool>`. Every path is validated before I/O; every output is wrapped as untrusted content and scanned for prompt injection. See [Built-in Tools](#built-in-tools).

### Memory

L0 uses six Markdown files with per-file byte budgets and atomic appends (`O_APPEND` + `fsync` under a lock); L1 is a SQLite FTS5 store (optional SQLCipher) with a memory outbox; L2 is OriaHS/Qdrant semantic recall. Background compaction is archive-first, `/learn` turns notes into structured records, a batch extractor pulls facts from recent turns and `memory_search` merges lexical + semantic hits. See [Long-term Memory](#long-term-memory).

### Providers

37 providers across four tiers — Western (Anthropic, OpenAI, Google, xAI), Chinese (DeepSeek, Qwen, GLM/Z.AI, MiMo, Kimi, Baichuan…), aggregators (OpenRouter, Together, Groq, SiliconFlow…) and local (Ollama, LM Studio, vLLM, llama.cpp…). Adding an OpenAI-compatible provider is YAML-only. Import your existing config from opencode, continue, aider or cline with one command. See [LLM Providers](#llm-providers).

### Safety

Bearer-JWT auth, per-user rate limiting, row-level multi-tenancy, strict/permissive/auto permission modes, session-log encryption at rest, prompt-injection detection, path-validated tools, a bash sandbox (bwrap / sandbox-exec / Job Object) and protected instruction files. See [Security](#security).

### Observability

One span seam feeds Langfuse (OTLP/HTTP JSON export), the OryaObservability SDK with PII masking, a sampling proxy with an always-keep audit trail, Prometheus metrics and five file-provisioned Grafana dashboards. See [Observability](#observability).

### Cost control

Per-identity daily USD budgets (degrade at 70%, warn at 90%, refuse at 100%), tiered small/large/tournament model routing, cheap best-of-N fan-out under low budgets, tournament + judge-mcp, rerank policy, symbolic shortcuts, DFC and provider-native prompt caching. See [Cost Management](#cost-management) and [Performance](#performance).

### UI

A Chainlit UI on `:8001` and a Next.js UI under `app/web/nextjs` (served through the API's `/web/*` routes or run as a standalone frontend) — session management, provider/model settings, interrupt approval dialogs, folder picker, memory/branch/skills/hooks screens and slash commands (`/review`, `/explain`, `/plan`, `/audit`, `/compare`, `/check`, `/history`, `/component` plus local `/learn`, `/memory`, `/skills`). See [Web UI: Chainlit UI + Next.js](#web-ui-chainlit-ui--nextjs).

---

## Requirements

- **Python 3.11+** (3.12 is the repo venv; 3.13/3.14 supported — pin with `uv python pin 3.12` if langchain compatibility complains).
- **[uv](https://docs.astral.sh/uv/)** for dependency management.
- **Docker & Docker Compose** (for PostgreSQL 16 and Redis 8).
- **ripgrep** binary on `PATH` (a hard dependency of the `grep`/`glob` tools).
- **Node.js 18+** only for the optional Next.js UI in `app/web/nextjs`. Python tooling is enough for the API, Chainlit UI and MCP/ACP servers.

## Quick Start

```bash
git clone https://github.com/Reider85/OryaAgent.git
cd OryaAgent
uv sync                                    # install deps (Python 3.12 venv)
docker compose up -d                       # postgres + redis (stateful infra only)
make dev                                   # FastAPI on :8000 (--reload)
make ui                                    # Chainlit UI on :8001 (separate terminal)
curl http://localhost:8000/health          # → {"status":"ok", ...}
```

Open **http://localhost:8001**, create a session, start a turn.

Your first real turn needs an API key — copy `.env.example` to `.env` and set `ORYA_LLM_API_KEY` (or use a local Ollama / LM Studio server, see [ENV.md](../ENV.md)).

---

## Starting and stopping the project

There are three ways to run OryaAgent: **Make targets** (two terminals, best for development), the **one-command start scripts** (everything up in one shot) and the **full Docker stack**. All of them are described below, together with how to stop each one.

### Quick start with Make

Two terminals — the API with hot reload and the UI:

```bash
# terminal 1 — FastAPI on :8000
docker compose up -d        # postgres + redis
make dev

# terminal 2 — Chainlit UI on :8001
make ui
```

Stop with `Ctrl+C` in each terminal; bring the infra down with `make db-down` or `docker compose down`.

### One-command start

The start scripts bring up the whole stack and wait for each component to be healthy:

```bash
scripts/start.sh                                            # Linux / macOS / Git Bash
powershell -ExecutionPolicy Bypass -File scripts\start.ps1  # native Windows
```

What `start.sh` does, in order:

1. Checks that ports 8000 (API) and 8001 (UI) are free.
2. `uv sync` — installs dependencies (skip with `--skip-sync`).
3. Starts the Docker daemon if it is down (Docker Desktop / `systemctl start docker`; waits up to 120 s; disable with `--no-docker-start`).
4. `docker compose up -d postgres redis` and waits for `pg_isready`. Busy default ports that you did not explicitly configure are automatically moved to a free port from `+3` and recorded in `logs/runtime.env`; an explicitly configured busy port fails fast with the owning process named.
5. `orya db migrate` — applies pending Alembic migrations (idempotent).
6. Starts uvicorn in the background → `logs/api.log` + `logs/api.pid`, waits for `GET /health`.
7. Starts the oriahs-mcp facade on `:8765` (best-effort) → `logs/mcp.log` + `logs/mcp.pid`.
8. Starts Chainlit in the background → `logs/ui.log` + `logs/ui.pid`, waits for `:8001`.

Flags (PowerShell spellings in parentheses):

| Flag | Effect |
| --- | --- |
| `--skip-sync` (`-SkipSync`) | Skip `uv sync` (deps already installed) |
| `--reload` (`-Reload`) | Run uvicorn with `--reload` |
| `--stack` (`-Stack`) | Start the full containerized stack (app + observability) instead of local processes; `uv sync`, migrations and PID files are skipped — the `api` container runs `orya db migrate` itself |
| `--no-docker-start` (`-NoDockerStart`) | Never try to auto-start a down Docker daemon |

### Starting the full Docker stack

Profile-driven Docker Compose (recommended for a server):

| Profile | Services |
| --- | --- |
| *(default)* | `postgres` (16) · `redis` (8, `allkeys-lru`) |
| `app` | `api` · `chainlit` · `oriahs-mcp` · `judge-mcp` |
| `observability` | `langfuse` · `langfuse-worker` · `clickhouse` · `minio` · `prometheus` · `grafana` · `sampler-proxy` · init jobs |
| `backup` | `backup-worker` (daily wal-g base backups) |
| `lsp-full` | optional language-server toolchain sidecar |

```bash
# 1. stateful infra only (the default Quick Start)
docker compose up -d

# 2. full app stack
echo "COMPOSE_PROFILES=app" >> .env
docker compose up -d --build

# 3. full app + observability
echo "COMPOSE_PROFILES=app,observability" >> .env
docker compose up -d --build
# API:        http://localhost:8000
# UI:         http://localhost:8001
# Langfuse:   http://localhost:3000
# Prometheus: http://localhost:9090
# Grafana:    http://localhost:3001
# sampler:    http://localhost:4321/sampler/status

# 4. optional language-server sidecar (never part of the default stack)
make stack-lsp
```

The `api` container runs `orya db migrate` before `uvicorn`; every service has a health check and `restart: unless-stopped`.

### Pre-built Docker images

```bash
docker pull ghcr.io/reider85/orya-agent:latest
docker run --rm -p 8000:8000 -p 8001:8001 ghcr.io/reider85/orya-agent:latest

# a specific version
docker pull ghcr.io/reider85/orya-agent:v7.0.0
```

### Make targets

| Target | Effect |
| --- | --- |
| `make dev` | FastAPI dev server on `:8000` (`--reload`, selector event loop) |
| `make ui` | Chainlit UI on `:8001` |
| `make setup` / `make install` | `uv sync` + hints |
| `make test` | `uv run pytest` (~60 s; infra-dependent tests self-skip) |
| `make lint` / `make format` | Ruff check + format gate |
| `make check` | `check-lint` + `check-format` + `check-type` |
| `make db-up` / `make db-down` | postgres container up / `docker compose down` |
| `make db-migrate` / `make db-current` / `make db-downgrade REV=base` | Alembic upgrade head / current revision / rollback |
| `make redis-up` / `make redis-down` | redis container up / stop |
| `make stack-up` / `make stack-down` | full compose stack (infra + app + observability) |
| `make stack-infra` | postgres + redis only |
| `make stack-app` | api + chainlit only (requires infra) |
| `make stack-obs` | observability only (requires infra + app) |
| `make stack-lsp` | optional `lsp-full` language-server sidecar |
| `make stack-backup` | wal-g PITR stack (postgres with WAL archiving) |
| `make backup` | `orya backup create` (see [Backup & DR](#backup--dr)) |
| `make backup-list` / `make backup-verify ID=…` / `make backup-restore ID=…` / `make backup-prune` / `make backup-archive` / `make backup-s3-prune` | Backup & DR subcommands |

### Stopping

**Stop everything started by the one-command script** (local processes **and** the whole container stack):

```bash
scripts/stop.sh            # Linux / macOS / Git Bash
powershell -ExecutionPolicy Bypass -File scripts\stop.ps1   # native Windows
```

`stop.sh` / `stop.ps1` will:

1. Kill the API, UI and oriahs-mcp processes by their PID files (`logs/api.pid`, `logs/ui.pid`, `logs/mcp.pid`) — on Windows via `taskkill /T` (covers the uvicorn reloader and chainlit children), on POSIX via `TERM` with a `KILL` follow-up.
2. Run `docker compose down` for **all** compose projects holding the target ports (8000/8001/8765) — including projects started from other directories — then `docker stop` any container still holding a port.
3. Sweep leftover `python`/`uv`/`chainlit`/`node` listeners on 8000/8001/8765.
4. Remove stale `start.*.lock` and PID files and verify the ports are actually free.

The `logs/` directory and `logs/runtime.env` (the port memory) are kept. Flags: `--skip-docker` (`-SkipDocker`) stops only the local API/UI processes and leaves containers running.

**Stop the stack the Make way:**

```bash
make stack-down      # whole stack: infra + app + observability (volumes kept)
# or step by step
docker compose down  # infra containers
```

**Stop the dev-mode processes** — `Ctrl+C` in the `make dev` / `make ui` terminals, then `make db-down` for the containers.

### Logs and health checks

| What | Where |
| --- | --- |
| API log | `logs/api.log` (+ `logs/api.err.log`) |
| UI log | `logs/ui.log` (+ `logs/ui.err.log`) |
| oriahs-mcp log | `logs/mcp.log` (+ `logs/mcp.err.log`) |
| Actual ports used | `logs/runtime.env` |
| Liveness | `curl http://localhost:8000/health` |
| Readiness | `GET /health/ready` |
| Observability status | `GET /health/observability` |
| Sampler proxy | `GET /health/sampler-proxy` |
| Local runners / hybrid mode | `GET /health/local-runners`, `GET /health/hybrid-mode` |
| Prometheus metrics | `GET /metrics` |
| Tool cache stats | `GET /tools/cache-stats` |
| Interactive API docs | `http://localhost:8000/docs` |

---

## Configuration

**Precedence**: environment variables → `.env` in the working directory → `~/.orya/config.yaml` (a ~10-field YAML fallback) → defaults. Copy `.env.example` to `.env` for a commented template.

👉 **The complete, grouped reference for every environment variable lives in [ENV.md](../ENV.md).**

Quick inspection and validation:

```bash
orya config show     # redacted effective settings with per-field source
orya config check    # validates the prod guardrails (exit 1 on violations)
```

The most common knobs:

| Variable | Purpose |
| --- | --- |
| `ORYA_LLM_PROVIDER` / `ORYA_LLM_MODEL` / `ORYA_LLM_API_KEY` | Default provider + model + key |
| `ORYA_DATABASE_URL` / `ORYA_REDIS_URL` | Postgres / Redis DSNs |
| `ORYA_PERMISSION_POLICY` | `strict` / `permissive` / `auto` |
| `ORYA_MEMORY_DIR` | Where the six memory files live |
| `ORYA_ENV` | `dev` (default) / `prod` (fail-fast guardrails) |

## Architecture

```
                  ┌──────────────────────┐   ┌──────────────────────┐
                  │    Chainlit UI       │   │   Next.js Web UI     │
                  │ app/ui/chainlit_app  │   │ app/web/nextjs       │
                  │ HTTP + SSE client    │   │ /web/* + WebSocket   │
                  └──────────┬───────────┘   └──────────┬───────────┘
                             │ HTTP/SSE                 │ HTTP/WS
                             ▼                          ▼
   ┌──────────────────────────────────────────────────────────────────────┐
   │                           FastAPI app                                │
   │                         app/main.py (8000)                           │
   │  middleware: auth · rate-limit · CORS · X-Request-ID                 │
   │  routers: llm · sessions · learn · memory · metrics · skills ·       │
   │           workspace · health · batch · experiments · migrations ·    │
   │           sqlite-store · web sessions · Next.js · UI routers         │
   │  lifespan: cache · rate-limit · cost-store · Langfuse · SDK ·        │
   │            MCP v2 · OriaHS · L1 outbox · compaction · projection ·  │
   │            connection-pool · predictive-planner · local runners      │
   └───────────────┬──────────────────────────────┬───────────────────────┘
                   ▼                              ▼
   ┌──────────────────────────────┐   ┌──────────────────────────────────┐
   │ LangGraph build_graph         │   │ LLM seam (app/core/llm)           │
   │ symbolic → agent → human →    │   │ factory.get_llm()                 │
   │ tools → assess → agent|recover│   │ cost / tiered routers             │
   │            └─ finalize        │   │ prompt cache · connection pool    │
   │ DFC hot assembly · ACP/MCP    │   │ YAML: providers / models /        │
   │                               │   │ capabilities / pricing            │
   └───────┬───────────────┬───────┘   └──────────────┬───────────────────┘
           ▼               ▼                          ▼
   ┌──────────────┐  ┌──────────────┐   ┌──────────────────────────────┐
   │ Tools (35 +  │  │ Permissions  │   │ Observability seam            │
   │ MCP bridge)  │  │ Policy       │   │ spans → Langfuse / SDK /      │
   │ file/git/pkg │  │ interrupt()  │   │ sampler-proxy → ClickHouse    │
   │ LSP/OriaHS/  │  │ resume()     │   │ Prometheus / Grafana / PII    │
   │ web/memory   │  └──────────────┘   └──────────────────────────────┘
   └──────┬───────┘
          ▼
   ┌──────────────────────────────────────────────────────────────────────┐
   │ Memory: L0 MDStore (6 files) → L1 SQLite FTS5/SQLCipher + outbox →   │
   │ L2 OriaHS/Qdrant · Compactor · MemoryExtractor · /learn · DFC        │
   └──────────────────────────────────────────────────────────────────────┘
          ▼
   ┌──────────────────────────────────────────────────────────────────────┐
   │ Persistence: asyncpg (app tables) · psycopg (LangGraph checkpoints)  │
   │ Redis (cache/rate-limit/cost/outbox) · SQLite L1 · Alembic            │
   └──────────────────────────────────────────────────────────────────────┘
```

**Dependency direction matters (enforced by tests):**

- `app/core/llm/` — the **only** place `langchain_anthropic` / `langchain_openai` may be imported.
- `app/core/graph.py` — `build_graph(tools, model, checkpointer, policy, *, system_prompt_fn, trim_fn, until=None)`; must not import `prompt.py` / `context.py` (they are injected callables — cacheable-prefix ordering depends on it).
- `app/core/tools/__init__.py` — `get_tools(session_id=None)` is the live registry seam, mirrored by `app/core/tools.py` (sync-tested). `tests/integration/test_tools_integration.py` pins all 38 built-in tools in order (see [Built-in Tools](#built-in-tools)).
- `app/core/permissions.py` — precedence `deny → session allowlist → allowlist → mode`; fail-closed.
- `app/core/memory/` — `MDStore` is the only entry point for the six L0 MD files; L1/L2 layers sit behind the same seam.
- `app/db/` — only `migrate.py` + `alembic/` may import SQLAlchemy/Alembic; app code stays asyncpg-only.

## The Agent Loop

`app/core/graph.py :: build_graph(...)` assembles a LangGraph state machine with seven nodes:

```
   START → symbolic → (agent | human | finalize)
                     agent → human → tools → assess → (agent | recover)
                     recover → human          finalize → END
```

- **`symbolic`** — P-21 deterministic-intent shortcut (rename / format / organize-imports / extract-variable); can bypass the executor LLM and route straight to the relevant LSP tool.
- **`agent`** — invokes the model (selected by the cost router between turns). Streams tokens back to the SSE channel.
- **`human`** — consumes `PermissionPolicy.check()`; turns `ask` decisions into `interrupt()` pauses. The UI answers with `resume_command("approve" | "deny" | "always")` (the last whitelists the tool for the session).
- **`tools`** — runs the batch. A cache hit returns `ToolMessage(metadata={"from_cache": True})`; long tools emit `tool_progress` events.
- **`assess`** — triages tool results. Success → back to `agent`; error → `recover`.
- **`recover`** — asks the model for alternative plans (bounded by `ORYA_RECOVERY_MAX_ROUNDS` / `ORYA_RECOVERY_VARIANTS`). Recover-node tokens are **dropped from the streamed reply** so the user only sees the final answer.
- **`finalize`** — soft stop for doom loops, caller-supplied `until(state)` conditions and the recursion backstop: answers pending tool calls with refusal ToolMessages, binds the model with `tool_choice="none"` and returns a text-only answer plus `stop_reason` (`doom_loop` / `recursion_guard` / `condition`).

**Batch semantics** — if any call in one AI message is refused (by a rule or by the user), the whole batch is refused. Providers require exactly one `ToolMessage` per tool-call id; partial execution would desync the conversation history.

**Loop guards** — a repeated tool call with identical arguments is a doom loop (`ORYA_DOOM_LOOP_THRESHOLD`, default 3): the permission gate asks the user (or `ORYA_DOOM_LOOP_ACTION=finalize` stops immediately). `build_graph(..., until=...)` adds a caller-supplied stop condition for planners. The recursion limit (`ORYA_RECURSION_LIMIT`, default 100) is only an emergency backstop; `ORYA_AGENT_SOFT_STOP_ENABLED` turns it into a normal text answer.

## Dynamic Fast Context (DFC)

`app/core/dfc/` implements the BETA context manager behind `TriModelPipeline` and the DFC-aware system-prompt builder:

| Layer | Role |
| --- | --- |
| **HEAT** | Predicted next context (`HeatCache`, TTL/LRU, warmed by the predictive planner) |
| **HOT** | Active per-turn context (default cap 8,000 tokens), promoted from tool/retrieval output |
| **WARM** | Recent cross-turn context (default cap 32,000 tokens), LRU-evicted into COLD |
| **COLD** | `CompactSummary` records produced by the background compactor |
| **ICE** | External context reachable through UKB (LSP + memory namespaces) |

`DFC.assemble_hot(plan)` combines the cacheable prompt prefix with the current HOT entries and prefetch hints; `snapshot()` gives each tournament / best-of-N executor an isolated copy; `BackgroundCompactor` moves the oldest WARM entries to COLD without blocking the turn. HEAT/WARM can be persisted to Redis with a one-hour TTL. Metrics include `orya_dfc_hot_size_tokens`, `orya_dfc_warm_size_tokens`, `orya_dfc_cold_size`, compaction counters and heat-cache hits/misses.

## Tri-Model Pipeline

`app/core/workflow/tri_model.py` compiles a separate LangGraph subgraph for complex turns:

```
symbolic → plan → execute → test → (done | replan → execute)
                   └─ optional concurrent partial-diff tester
                   └─ tournament tier → P-23 fan-out / P-26 Best-of-N
```

- **Plan** chooses steps, acceptance criteria, prefetch hints and tier (`small | large | tournament`).
- **Execute** streams the executor response and tool calls, using a DFC snapshot for context isolation.
- **Test** verifies the result against the criteria; `P-24` can run a concurrent tester against partial diffs and abort the executor early when a high-confidence failure is detected.
- **Replan** is bounded by `ORYA_TOURNAMENT_MAX_REPLANS`; tournament mode (`P-23`) fans out N executors + judge, while low-budget turns use the cheaper Best-of-N mode (`P-26`).
- **Symbolic shortcut** (`P-21`) bypasses the executor LLM for the four deterministic intents defined in `SYMBOLIC_PATTERNS`.

## Built-in Tools

All tools live in `app/tools/`, are async, take `Annotated[str, "..."]` params, raise `ToolException` on failure and use shared seams for path validation, subprocesses and ripgrep.

**Active registry (`get_tools()` currently returns 38):**

| Group | Tools |
| --- | --- |
| Core file/shell | `read`, `write`, `edit`, `bash`, `grep`, `glob` |
| File operations (P-35) | `list`, `find`, `delete`, `mkdir`, `move`, `copy`, `chmod` |
| Command wrappers (P-36/P-37) | `git`, `pkg` |
| OriaHS / codebase | `oriahs_health`, `oriahs_search`, `oriahs_index`, `oriahs_wait_index`, `oriahs_delete`, `reindex_codebase`, `code_chunker`, `memory_search` |
| LSP | `lsp_hover`, `lsp_definition`, `lsp_references`, `lsp_symbol_search`, `lsp_rename`, `lsp_diagnostics`, `lsp_code_action`, `lsp_format`, `lsp_organize_imports`, `lsp_call_hierarchy` |
| Retrieval / web | `web_search`, `web_fetch` |
| Planning / subagents | `todo_write`, `todo_read`, `task` |

The full registry is enforced by the integration test (38 built-in tools, including the P-35…P-37 file/git/package tools, P-33 web tools and P-34 planning/subagent tools). External MCP tools are appended by `app/mcp/bridge.py` as `mcp__<server>__<tool>` when `ORYA_MCP_CLIENT_V2` is enabled.

| Tool class | Permission / caching notes |
| --- | --- |
| `read` / `grep` / `glob` / `list` / `find` | read-only tools may use the tool-result cache; `validate_path()` runs before I/O |
| `write` / `edit` / file-ops / `bash` / `git` / `pkg` | destructive or mutating tools require the permission gate; writes are atomic and invalidate relevant caches |
| OriaHS tools | semantic search/index/delete/wait/reindex and tree-sitter chunking; update cache + `doc_id` mappings |
| LSP tools | 10 JSON-RPC-backed operations across 19 language configurations; missing server degrades to read+grep |
| `web_search` / `web_fetch` | injection-scanned, SSRF-guarded, cached (15 minutes for fetch); host allowlist in `ORYA_WEB_FETCH_ALLOWLIST` |
| `pkg` | npm/pip/uv/cargo/go command matrix with trusted-source allowlists and model-supplied URL rejection |
| `todo_write` / `todo_read` / `task` | plan lives in DFC/LangGraph checkpoint and is streamed as `plan` frames; `task` delegates to a read-only subagent on an immutable `dfc.snapshot()` (depth ≤ 2, ≤ 4 parallel, `$0.05` default per-subagent cap with graceful budget degrade) |

**Untrusted-output handling** — every user-visible file/shell output goes through `wrap_untrusted()` / `detect_injection()` in `app/core/security.py`.

**Adding or wiring a tool** — create/re-export `app/tools/<name>.py`, add it to `get_tools()` in the registry order, update `EXPECTED_NAMES`/`EXPECTED_REQUIRED_ARGS` in `tests/integration/test_tools_integration.py`, add unit tests and update the permission allowlist where relevant.

## Long-term Memory

Memory is layered: **L0** Markdown is the durable, human-editable source; **L1** is a SQLite FTS5 store with an outbox; **L2** is optional semantic recall through OriaHS/Qdrant. LLM extraction and compaction feed the layers without blocking turns.

### L0 — the six Markdown files

| File | Budget (bytes) | Purpose |
| --- | --- | --- |
| `PROJECT.md` | 8 192 | Project context (mission / stack) |
| `LEARNED.md` | 4 096 | Things the agent learned |
| `PREFERENCES.md` | 2 048 | User preferences |
| `FACTS.md` | 2 048 | Hard facts about the codebase |
| `DECISIONS.md` | 2 048 | Short ADR-style decisions |
| `MEMORY_INDEX.md` | 8 192 | L1/L2 index placeholder |

### L1 / L2 and background work

- **`MDStore`** — `append` / `read` / `read_all` / `mtime` / `stats` / `compact_if_needed` / `rewrite`. Atomic appends: one `os.write` into `O_APPEND` + `fsync` under a per-file lock; `fcntl.flock` where available. Rewrites are locked read-modify-write ending in `tmp` + `fsync` + `os.replace`. Never open the MD files directly — use `get_md_store()`.
- **L1 SQLiteStore** (`B-21`) — `FTS5` lexical memory in `ORYA_MEMORY_L1_DB` (optional SQLCipher via `ORYA_SQLCIPHER_KEY`), with a memory outbox and drain worker (`ORYA_MEMORY_L2_INDEX_ENABLED`, `ORYA_MEMORY_L2_DRAIN_INTERVAL_SECONDS`).
- **L2 semantic recall** (`P-18`) — OriaHS/Qdrant collection `ORYA_MEMORY_SEARCH_COLLECTION` (default `agent_memory`, 1024-dim cosine); embeddings come from `ORYA_MEMORY_EMBEDDING_URL` when set. `memory_search` merges L1 lexical and L2 semantic hits with `ORYA_MEMORY_SEARCH_LEXICAL_WEIGHT` / `ORYA_MEMORY_SEARCH_SEMANTIC_WEIGHT`.
- **Background Compactor** — runs on the FastAPI lifespan (`ORYA_MEMORY_COMPACT_INTERVAL_SECONDS`, `0` disables). Strategy: partition raw blocks (headers and free text are always kept), **append candidates to `memory/archive/{stem}_{UTCdate}.md` first**, then rewrite the file under the lock. A failed pass never kills the loop.
- **Memory extractor** (`B-22`) — batch LLM worker (`ORYA_LLM_MEMORY_EXTRACTOR_MODEL`, `ORYA_MEMORY_EXTRACTOR_BATCH_SIZE`, `ORYA_MEMORY_EXTRACTOR_INTERVAL_MINUTES`, `ORYA_MEMORY_EXTRACTOR_CONFIDENCE_THRESHOLD`) extracts facts from recent turns and feeds L1/outbox.
- **`/learn`** — turns a free-form note (or a successful tool-call sequence) into structured `MemoryItem` records appended to the right L0 file. Explicit user commands (`/learn`, `/memory/*`, `/skills`) never interrupt the permission flow.
- **Offline evaluation** (`P-19`) — `eval/nightly_agent_learn_eval.py` computes `learn_reuse_rate` over the dataset in `eval/datasets/agent_learn_quality.jsonl` using `ORYA_LEARN_EVAL_SNAPSHOT` / `ORYA_LEARN_EVAL_WINDOW_DAYS`.

### Memory endpoints

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/sessions/{id}/memory` | Concatenated L0 content for the session UI |
| `GET` | `/memory/stats` · `/sessions/{id}/memory/stats` | Per-file size, mtime, line/token counts, last compaction |
| `POST` | `/memory/compact` · `/sessions/{id}/memory/compact` | Force a compaction pass |
| `GET` | `/memory/{session_id}/stats` | L1 memory statistics |
| `POST` | `/memory/{session_id}/remember` | Add a structured memory with optional expiry |
| `DELETE` | `/memory/{session_id}/forget/{memory_id}` | Forget one memory |
| `POST` | `/memory/{session_id}/search` | FTS5 search over a session memory |
| `GET` | `/memory/{session_id}/list` | Paginated session memories |
| `POST` | `/memory/{session_id}/export` · `/import` | JSON export / import |
| `POST` | `/learn` · `/sessions/{id}/learn` | Append structured learnings |

## LLM Providers

`app/core/llm/factory.py :: get_llm(provider, model)` is the **single** place a chat model is constructed. Everything else is declarative YAML:

| File | Purpose |
| --- | --- |
| `providers.yaml` | 37 provider entries: adapter (`anthropic` / `openai` / `google_genai` / `openai_compat`), base URL, env var for the key, default model, tier |
| `models.yaml` | 46 stable aliases mapped to `(provider, model_id, context_window, supports_tools, supports_streaming, suggests)` |
| `capabilities.yaml` | Per-model capability matrix; reasoning models without reliable tool-calling are detected and fail-fast with a `suggests:` replacement |
| `pricing.yaml` | Per-token USD pricing; consumed by the cost tracker and cost spans |

Provider API keys are listed in [ENV.md](../ENV.md#provider-api-keys).

### Four provider tiers (37 entries)

| Tier | Providers |
| --- | --- |
| **Western (4)** | Anthropic · OpenAI · Google Gemini · xAI Grok |
| **Chinese (15)** | DeepSeek · Qwen · GLM / Z.AI (Zhipu + Z.AI) · Xiaomi MiMo · Moonshot / Kimi · Baichuan · Minimax · StepFun · Yi · iFlytek · SenseNova · ByteDance Doubao · Tencent Hunyuan · Baidu ERNIE |
| **Aggregator (10)** | OpenRouter · Together · Groq · Fireworks · SiliconFlow · NVIDIA NIM · Cerebras · SambaNova · OpenCode Zen · OpenCode Go |
| **Local (8)** | Ollama · LM Studio · vLLM · llama.cpp · TGI · LocalAI · Jan · GPT4All |

### Importers

```bash
orya import --from opencode   # opencode.json
orya import --from continue   # ~/.continue/config.json
orya import --from aider      # .aider.conf.yml
orya import --from cline      # VS Code Cline settings
```

Each importer prints found providers, the chosen default and the missing env vars you need to activate.

### LLM HTTP API

All LLM endpoints are mounted under `/llm`:

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/llm/providers` | All providers from `providers.yaml` |
| `GET` | `/llm/models` | All aliases from `models.yaml` |
| `GET` | `/llm/models/remote/{provider}` | Live `GET /v1/models` from the provider |
| `GET` | `/llm/health/{provider}` | Probe the provider health path |

## Hooks, Skills & Branching

- **Hooks** (`app/hooks/`, `B-04/B-05`, `P-02/P-04`) — pre/post-tool hooks including auto-format and auto-lint per language (Java/checkstyle, Rust/clippy, Go/govet, JS/ESLint, Prettier/rustfmt/google-java-format), cache invalidation, debounced reindexing after `write`/`edit`, and index cleanup after `bash rm`. Execution audit lives in `app/core/hooks_audit.py` and `app/hooks/` with UI/API under `/hooks` and `/api/hooks` (see wiring note below).
- **Skills** (`app/skills/`, `B-06/B-07`, `B-30`) — declarative tool bundles: `code-review`, `frontend-tsx`, `go-mod`, `java-maven`, `javascript-node`, `rust-cargo`. Browse/activate through the Chainlit `/skills` command, the `/skills/*` API and the Next.js skills pages.
- **Branching** (`app/core/branch_manager.py`, `branch_merger.py`, `B-09/B-10/B-18`) — fork a session at any turn, list/inspect/delete branches, and merge tool-call/message sequences. Endpoints live under `/sessions/{id}/fork`, `/branches`, `/branches/{branch_id}` and `/merge`; the UI is under `/ui/branches`.
- **Language capability layer** (`B-30`) — `app/core/language/capability_layer.py` maps Java, Rust, Go, JavaScript and frontend tasks to language-specific toolchains, LSP servers and hooks.

> **Current wiring note:** the `app/api/capability.py` and `app/api/hooks.py` routers exist, but `app/main.py` does not mount them yet; the hooks UI and sqlite-store audit routes are mounted. The behavior above describes the implemented modules and tests; unmounted routes are called out explicitly rather than presented as live endpoints.

## Security

### Permission policy

```
ToolCall → deny-list          → DENY   (always, wins over everything)
         → session allowlist  → ALLOW  ("always" answer this session)
         → allow-list         → ALLOW  (bypasses the mode)
         → mode               → strict:     ask on write/edit/bash
                               permissive:  ask on bash with rm/mv/sudo
                               otherwise    ALLOW
```

- **Modes**: `strict` (default), `permissive`, `auto` (sandbox-only). Per-user overrides via `~/.orya/permissions.yml`.
- **Agent modes (P-39…P-44)**: `build` (full access, default), `plan` (read-only research + `todo_write`, produces a step-by-step plan), `architect` (read-only exploration, produces a design with trade-offs). The mode is persisted on `sessions.agent_mode` (`0007_agent_modes`, `NOT NULL DEFAULT 'build'` with a CHECK constraint); set it on `POST /sessions` or switch it with `PATCH /sessions/{id}` (`{"agent_mode": "plan"}`). PATCH is a partial update based on the fields present in the body — `"working_dir": null` closes the project without touching the mode, an empty body is 400, an unknown mode is 422. The session row is the single source of truth: `/messages`, `/resume` and the SSE `done` frame all read/report `agent_mode` (DB degradation falls back to `build`). Read-only modes enforce an explicit tool allowlist and a fail-closed permission gate ahead of session/allow-list/mode rules. In ACP (`orya acp`), each session advertises `availableModes` (`build`/`plan`/`architect`) with `currentModeId` (`build` by default), switches modes via `session/set_mode` (emits `current_mode`, unknown `modeId` → `INVALID_PARAMS`, legacy `default`/`accept_edits` map to `build`) and enforces the same mode gate on host `fs/write_text_file` and `terminal/*` callbacks; `agent_mode` is separate from `permission_policy` and model `tier`.
- **Fail-closed**: no checkpointer ⇒ `ask` = `deny`; unknown resume answer = `deny`; a mixed approve/refuse batch is wholly refused.
- **Protected files** — changing `AGENTS.md` / `AGENT.md` / `CLAUDE.md` always requires explicit confirmation; "always" does not grant a persistent bypass.
- **AGENTS.md loader** (`P-27`) — discovers workspace/global instructions, parses frontmatter, expands bounded `@file` references and trusted `` !`shell` `` substitutions, and injects the result into the system prompt via `ORYA_AGENTS_MD_*` settings.
- **Tool-level guards** — `pkg` rejects model-supplied index/registry URLs and runs only allowlisted commands; `git` validates subcommands/flags; file operations check paths, protected files and chmod rules; `web_fetch` enforces the host allowlist/SSRF guard.

### Auth

Bearer-JWT middleware on all non-public endpoints (`/health` and `AUTH_PUBLIC_PATHS` stay public).

```bash
# server-side
AUTH_ENABLED=true AUTH_SECRET_KEY=$(openssl rand -hex 32)

# mint a token — raw JWT to stdout
orya auth token --user alice --ttl 3600

# use it
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/sessions

# without it → 401
```

`ORYA_ENV=prod` refuses to boot unless auth, rate limiting and a non-wildcard CORS list are configured.

### Rate limiting

Redis-backed, per-identity RPM + a separate tighter `/learn` RPM; kill-switch `ORYA_RATE_LIMIT_ENABLED` (default off — zero-cost startup). `ORYA_TRUSTED_CLIENTS` exempts selected users/IPs.

### Multi-tenancy (RLS)

`ORYA_RLS_ENABLED=true` enables row-level security on all app tables: requests send `X-Tenant-ID: <uuid>`; a missing header uses the default tenant, an invalid UUID gets 400. Rate-limit buckets, daily budgets and allowed model aliases are tenant-scoped; per-tenant overrides come from `ORYA_TENANT_POLICIES` or the `tenants:` block in `~/.orya/config.yaml`.

```bash
curl -H "X-Tenant-ID: 11111111-1111-1111-1111-111111111111" \
     -H "Authorization: Bearer $TOKEN" http://localhost:8000/sessions
```

### Untrusted output & injection detection

- **`wrap_untrusted(text)`** — wraps file/shell/web output for the model.
- **`detect_injection(text)`** — flags prompt-injection attempts; a hit stamps `security.incident=true` on the span (always-keep in the sampler proxy).
- **`validate_path(path)`** — every FS tool calls this before any I/O. Allowed roots: `cwd`, `~/.orya`, `settings.memory_dir`.

### Session-log encryption at rest

`ORYA_SESSION_LOG_ENCRYPTION_ENABLED=true` + a ≥ 16-char key (32 bytes recommended) encrypts `messages.content` / `messages.tool_calls` with pgcrypto. The background projection worker polls every `ORYA_SESSION_LOG_PROJECTION_INTERVAL_S` seconds (default 30; `0` disables).

### Bash sandbox

`ORYA_SANDBOX_ENABLED=true` isolates bash commands: bwrap on Linux, `sandbox-exec` on macOS, a Job Object on Windows (memory/process/CPU limits, kill-on-close). Egress is forced through a filtering proxy with a domain allowlist (empty = network denied). Credential paths still require approval in `auto` mode; the deny-list is always enforced.

### MCP and ACP boundaries

- **MCP client v2** (`P-28`/`P-29`) — connects to external MCP servers from `~/.orya/mcp.json` or `ORYA_MCP_SERVERS`; credentials are resolved from `${VAR}` placeholders, never inline. Supports OAuth 2.1 loopback PKCE, per-server circuit breakers, bounded retries/timeouts/payload sizes and W3C `traceparent` propagation.
- **OriaHS MCP facade** — the sibling `oriahs-mcp` service exposes OriaHS over HTTP/JSON-RPC; trace headers are propagated across the boundary (`P-19`).
- **ACP server** (`P-30`) — `orya acp` serves the Agent Client Protocol over stdio for editor hosts; protocol frames own stdout while logging/tracing stay on their dedicated sinks (`app/acp/`).

## Observability

A layered span pipeline on the `emit_span` seam:

```
TracedChatModel ─┐
PermissionPolicy ─┤── emit_span() ── buffer ──► Langfuse exporter
MDStore          ─┤                              (OTLP/HTTP JSON, gen_ai.*)
agent_obs bridge ─┘                                      │
                                                         ▼
                                              sampler proxy
                                              cost.over_budget, security.incident
                                                         │
                              ┌──────────────────────────┤
                              ▼                          ▼
                      Langfuse (ClickHouse)    Prometheus + ClickHouse audit
```

### Spans emitted

| Span | Key attributes |
| --- | --- |
| `llm.call` | `gen_ai.*`, `cost.input_tokens`, `cost.output_tokens`, `cost.usd`, cache/pool attributes |
| `agent.loop` / `agent.execute` / `agent.symbolic_shortcut` / `agent.tournament` / `agent.best_of_n` | turn id, model alias, tier, degraded flags, `agent.mode` (P-41) |
| `tool.call` / `tool.web_fetch` / `tool.web_search` / `tool.pkg` / `tool.sandbox` | tool name, args (PII-masked), `from_cache`, safety attributes |
| `memory.write` / `memory.read` / `memory.search` / `memory.add` / `memory.delete` | file/session, bytes, hit counts (PII-masked) |
| `agent.permission` / `permission.audit` | tool, decision (`allow`/`ask`/`deny`), reason, `permission.mode`, `permission.agent_mode` |
| `mode.switch` (P-41) | `session.id`, `mode.from`, `mode.to`, `agent.mode` on a successful `PATCH /sessions/{id}` |
| `mcp.call` / `mcp.initialize` / `ukb.lookup` / `lsp.call` | server/tool, propagated trace headers, latency |
| `batch.run` / `retrieval.*` / `predictive_planner.*` / `dfc.*` | feature-specific counters, strategy, compaction/heat metrics |
| `acp.session` / `acp.prompt` / `acp.permission` | ACP protocol session and permission events |

### Tracing wrapper

`TracedChatModel` wraps every model and emits **one `llm.call` span per invocation** with cost attributes (`ORYA_LLM_TRACE_ENABLED=false` returns the raw adapter). The same wrapper accumulates `orya_llm_cost_usd_total{model}` on `/metrics`.

### Langfuse OTLP/HTTP JSON export

A hand-rolled exporter (no `langfuse` SDK dependency). Auto-on when `LANGFUSE_HOST` + `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY` are set: span batches are POSTed to `{LANGFUSE_HOST}/api/public/otel/v1/traces` with Basic auth. Fail-open to `LANGFUSE_DIRECT_URL` when the sampler proxy is unreachable. Kill-switch: `ORYA_LANGFUSE_EXPORT_ENABLED`.

### PII masking

Opt-in via the sibling OryaObservability SDK. When its `PIIDetector` is available, span content is masked; **fail-closed** to `[REDACTED:guardrail_unavailable]` without it. Kill-switches: `ORYA_AGENT_OBS_ENABLED`, `ORYA_AGENT_OBS_GUARDRAIL_ENABLED`.

### Sampler proxy

A sidecar that fronts Langfuse and decides which traces to keep: `cost.over_budget=true` at 90% budget and `security.incident=true` on injection are always kept. The audit sink is `observability.audit_events_hot` in ClickHouse; `GET /sampler/status` and `GET /metrics` expose its state.

### Health endpoints

| Method | Path | Returns |
| --- | --- | --- |
| `GET` | `/health` | `{"status":"ok", ...}` + component probes |
| `GET` | `/health/ready` | Readiness probe for databases/caches/integrations |
| `GET` | `/health/observability` | Langfuse exporter + SDK + sampler-proxy status |
| `GET` | `/health/sampler-proxy` | `GET /sampler/status` proxied |
| `GET` | `/health/local-runners` | Local-runner availability and health |
| `GET` | `/health/hybrid-mode` | GitHub Actions / local runner routing state |

### Metrics

`GET /metrics` exposes spend (`orya_llm_cost_usd_total`), router switches, span throughput and error rates (`orya_agent_spans_total`, `orya_agent_span_duration_ms_*`), cache hits/misses/evictions, pool health, tournament and best-of-N outcomes, predictive-planner accuracy, per-mode turn counts (`orya_agent_mode_turns_total{mode}`), and more. Per-tool cache stats: `GET /tools/cache-stats`.

### Grafana dashboards

The `observability` profile starts Grafana on `:3001` (default login `admin`/`admin` — override it). Datasources and dashboards are **file-provisioned only** from `grafana/provisioning/` — no manual import:

- `orya-throughput` — LLM/tool/agent span rates, cache lookups, A/B assignments
- `orya-latency` — average/max span duration, shadow-traffic duration
- `orya-cost` — USD/s and cumulative spend per model, budget switches
- `orya-errors` — error spans, export drops, injection warnings, backup failures
- `orya_memory_health` — L0/L1/L2 memory sizes, extraction and `/learn` reuse metrics

Production note: configure Redis `maxmemory-policy allkeys-lru` server-side so the shared cache evicts cleanly.

## Cost Management

Per-identity daily USD budgets with graceful degradation:

```
   turn requested ──► resolve_turn_model(identity, alias, tier=…)
                         │
                         ▼
           ┌─────────────────────────────┐
           │ spend_usd_today(identity)   │
           └────────────┬────────────────┘
                        │
  < 70 %  ─────────────┼──────────────► requested alias
  70–90 % ─────────────┼──────────────► fallback alias  (silent)
  90 –100% ────────────┼──────────────► fallback + budget SSE warning
  ≥ 100 % ─────────────┼──────────────► 429 Budget Exhausted
```

Kill-switch: `ORYA_COST_ROUTER_ENABLED`. Settings: `ORYA_COST_BUDGET_DEFAULT_USD`, `ORYA_COST_ROUTER_FALLBACK_MODEL`, `ORYA_COST_BACKEND`. A `budget` SSE frame tells the UI about every degrade.

**Tiered routing** (`A-18`) adds complexity-based selection on top: `small` → cheap alias, `large` (default) → full alias, `tournament` → parallel fan-out. The tier picks the model; the budget can only *lower* it to `small` at 90% (or block at 100%). Tier aliases come from `ORYA_TIERED_ROUTER_*_MODEL` / `tiered_router.models` YAML.

**Tournament / best-of-N** (`P-23`/`P-26`) — when a turn is marked `tournament`, N executors run in parallel at different temperatures and a judge model (optionally through `judge-mcp` at `ORYA_JUDGE_MCP_URL`) picks the winner; when the remaining budget is small, the cheaper best-of-N fan-out (same model, deterministic criteria match) runs instead. Both degrade to a single executor when the estimated cost is over the cap (`ORYA_TOURNAMENT_MAX_COST_USD` / `ORYA_BEST_OF_N_BUDGET_THRESHOLD_USD`).

**Cost tracking** — `TracedChatModel` prices every call from `pricing.yaml` with `price_usd()` and records the identity-scoped daily total; the `/metrics` counter `orya_llm_cost_usd_total{model}` is identity-independent and emitted even when the cost router is off. `ORYA_COST_BACKEND=auto|memory|redis` selects the counter store; per-tenant policies can override daily budgets and allowed models.

## Performance

- **Prompt caching** — the stable system-prompt prefix is cached provider-natively (Anthropic `cache_control`, OpenAI automatic, Gemini context-caching); hit rate is exposed as `orya_prompt_cache_hit_rate`. `ORYA_LLM_PROMPT_CACHE_ENABLED` is the kill-switch.
- **Context epochs** — the prefix cache is invalidated per epoch; changing the prompt version, tools or memory files bumps the epoch (`orya_context_epoch_total{reason}`).
- **Connection pool** — per-provider keepalive clients (warm TCP+TLS), async health checks, `tcp.pool_hit` / `tcp.connect_duration_ms` span attributes, pool metrics.
- **Speculative prefetch** — partial model tool-call chunks warm the read cache before the tool node asks (detached, bounded, silent on failure).
- **Predictive planner** — a small background model predicts the next prompt and pre-warms LSP/memory hints into the DFC Heat Cache above a confidence threshold, with a DPO feedback loop (`ORYA_PREDICTIVE_*`).
- **Concurrent tester** — AST-aware validation of partial candidate diffs while the executor streams; an early fail stops the executor within 100 ms (`ORYA_CONCURRENT_TESTER_*`).
- **Symbolic shortcut** (`P-21`) — deterministic rename/format/organize-imports/extract-variable intents bypass the executor LLM; an LLM-mini fallback classifier handles ambiguous cases.
- **Rerank policy** (`P-25`) — skips rerank for short/identifier queries, uses a fallback chain when the cross-encoder is unavailable and caches decisions in an LRU; L0 memory updates invalidate it.
- **DFC** — five-layer context (HEAT/HOT/WARM/COLD/ICE) with background WARM→COLD compaction and per-executor snapshots.
- **Batch pipeline** (`P-20`) — `prompts.yml → results.jsonl` through `BatchRunner` + `BenchmarkComparator` (API + `orya batch` CLI). `ORYA_BATCH_ENABLED` gates the endpoints/CLI.
- **GitHub Actions hybrid runner** — optional monitor and routing between GitHub-hosted and local runners, with monthly minute budgets and health checks (`ORYA_GITHUB_ACTIONS_*`, `ORYA_LOCAL_RUNNERS_ENABLED`).

## API Reference

All endpoints are mounted under `/`. Health is always public; everything else requires the Bearer header when `AUTH_ENABLED=true`. Interactive docs: `http://localhost:8000/docs`.

### Sessions

| Method | Path | Effect |
| --- | --- | --- |
| `POST` | `/sessions` | Create a session (provider/model overrides, experiment, workspace, `agent_mode`) |
| `GET` | `/sessions` | List sessions (paginated) |
| `GET` | `/sessions/{id}` | Session metadata + typed messages |
| `PATCH` | `/sessions/{id}` | Partial update: switch `agent_mode` (`build`/`plan`/`architect`) and/or open/close `working_dir` |
| `DELETE` | `/sessions/{id}` | Soft-delete the session |
| `POST` | `/sessions/{id}/messages?stream=true` | Send a turn → JSON or SSE stream |
| `POST` | `/sessions/{id}/resume?stream=true` | Answer an `interrupt` with `approve` / `deny` / `always` → JSON or SSE stream |
| `POST` | `/sessions/{id}/fork` | Fork a branch from a turn |
| `GET` | `/sessions/{id}/branches` · `/branches/{branch_id}` | List / inspect branches |
| `DELETE` | `/sessions/{id}/branches/{branch_id}` | Delete a branch |
| `POST` | `/sessions/{id}/merge` | Merge a branch into the session |
| `POST` | `/sessions/{id}/predict` | Predictive-planner hint for the next prompt |
| `POST` | `/sessions/{id}/experiment/feedback` | Record A/B satisfaction feedback |
| `POST` | `/sessions/{id}/batch/run` · `/batch/run/async` | Run a sync or detached benchmark over a session |
| `GET` | `/batch/status/{job_id}` · `/batch/results/{job_id}` | Poll / download batch results |
| `POST` | `/batch/compare` | Diff two benchmark runs |

### SSE frame contract

```
event: token          data: {"content": "import ", "label": "partial"}

event: tool_start     data: {"run_id": "...", "tool": "bash", "args": {...}, "label": "partial"}

event: tool_progress  data: {"tool": "reindex_codebase", "progress": 0.5, "message": "...", "partial": true, "label": "partial"}

event: tool_end       data: {"run_id": "...", "tool": "bash", "output": "...", "from_cache": false, "label": "final"}

event: interrupt      data: {"tool": "bash", "args": {...}, "reason": "...", "label": "final"}

event: budget         data: {"spend_usd": 0.42, "budget_usd": 1.0, "model": "glm-4.5-flash", "degraded": true, "label": "final"}

event: done           data: {"turn_id": "...", "status": "ok", "tokens_in": 1234, "tokens_out": 567, "cost_usd": 0.012, "stop_reason": null, "partial_results": true, "agent_mode": "build", "label": "final"}

event: error          data: {"detail": "...", "label": "final"}
```

`done.status` is `ok` / `interrupted` / `error`; `done.stop_reason` is set by the soft `finalize` node (`doom_loop`, `recursion_guard`, `condition`). **P-17**: every SSE payload carries an explicit `"label": "partial" | "final"` — `token`, `tool_start` and in-progress `tool_progress` frames are `partial`; `tool_progress` with `"partial": false`, `tool_end`, `budget`, `interrupt`, `done` and `error` are `final`. Pass `?partial_results=false` on `/sessions/{id}/messages` or `/sessions/{id}/resume` to suppress all `partial` frames (final-only stream; `done.reply` still carries the full answer). `ORYA_STREAMING_PARTIAL_MIN_DURATION_SECONDS` optionally suppresses partial progress from tools finishing faster than the threshold.

### Other groups

| Group | Endpoints |
| --- | --- |
| LLM | `GET /llm/providers` · `/llm/models` · `/llm/models/remote/{provider}` · `/llm/health/{provider}` |
| Memory & Learn | `GET /sessions/{id}/memory` · `/memory/stats` · `POST /memory/compact` · `/learn` · session-scoped `/memory/{id}/*` CRUD/export/import |
| Observability | `GET /health` · `/health/ready` · `/health/observability` · `/health/sampler-proxy` · `/health/local-runners` · `/health/hybrid-mode` · `/metrics` · `/tools/cache-stats` |
| Workspace | `GET /workspace/browse` |
| Slash commands | `GET /slash/commands` |
| Skills | `GET /skills` · `/skills/search` · `/categories` · `/tags` · `/active` · `POST /skills/activate` · `GET /skills/{name}` |
| Hooks & audit | `GET /ui/hooks/*` · `/api/hooks/executions` · `/api/hooks/statistics` (the standalone `/hooks` router is implemented but not mounted in `app/main.py`) |
| Branch UI | `/ui/branches/*` |
| Experiments | `GET/POST /experiments` · `GET /experiments/{id}` · `/experiments/{id}/metrics` · `POST /experiments/{id}/assign` · `POST /sessions/{id}/experiment/feedback` |
| LLM migrations | `GET/POST /llm-migrations` · `GET /llm-migrations/{id}` · `/bucket` · `POST /ramp` · `/rollback` |
| GitHub Actions | `/api/github/actions/usage` · `/budget` · `/runner-selection` · `/all-selections` · `/optimize` · `/status` |
| Web sessions / UI | `/web/api/sessions/*` · `/web/*` Next.js pages + WebSocket `/web/ws/{session_id}` · `/ui/*` legacy UI APIs |
| Batch | `/sessions/{id}/batch/run` · `/batch/status/{job_id}` · `/batch/results/{job_id}` · `/batch/compare` |
| Capability / ACP | `app/api/capability.py` and `app/acp/` are implemented; capability HTTP routes are not mounted in `app/main.py` yet; ACP runs over stdio via `orya acp` |

## Web UI: Chainlit UI + Next.js

### Chainlit UI

`app/ui/chainlit_app.py` is a **pure `httpx` client** of the FastAPI API — it never builds or drives a graph.

- **Endpoint**: `ORYA_API_URL` (default `http://127.0.0.1:8000`); **port**: `CHAINLIT_PORT` (default `8001`).
- **Settings UI**: pick provider/model/system-prompt overrides (`ORYA_UI_SETTINGS_PATH`), plus the session-scoped **Agent Mode** switch (`Build` / `Plan` / `Architect`; `plan` and `architect` are read-only). The current mode is read from `GET /sessions/{id}` and switched via `PATCH /sessions/{id}` (`{"agent_mode": "plan"}`) — never stored in `settings.json` or shipped in `/messages` payloads; it applies from the next turn. `/plan` stays a one-shot slash preset and does not change the mode.
- **Folder picker**: open a workspace from the chat via `GET /workspace/browse`; the picker folds into a confirmation card after selection.
- **Interrupt UI**: approve / deny / always buttons on permission dialogs; multiple interrupts in one batch loop until the run is no longer interrupted.
- **Session UI**: sidebar with the active `Mode:` line, new/switch session (re-reads the mode from the server and refreshes the selector), history, degraded in-memory fallback when Postgres is unavailable.
- **Local commands**: `/learn`, `/memory [stats|compact]` and `/skills [activate|deactivate|info]`.

### Next.js Web UI

- **Source**: `app/web/nextjs` (Next.js 14 + React 18 + TypeScript + Tailwind; Node.js >= 18).
- **Served routes**: FastAPI mounts the Next.js helper router under `/web/*` (`/web/`, `/web/sessions`, `/web/settings`, `/web/api/*`, WebSocket `/web/ws/{session_id}`); the static Next.js app can also run standalone with `npm run dev` inside `app/web/nextjs`.
- **Screens/components**: chat interface (composer with the session-scoped **Agent Mode** switch: `Build` / `Plan` / `Architect`, `read-only` badge for `plan`/`architect`), session sidebar with search/filter, settings panel, tool-call visualization (collapsible JSON tree), memory list/edit/delete + import/export, branch manager, skills browser, hooks audit view, `admin/experiments` A/B page.
- **Agent mode in the chat**: the switcher reads `agent_mode` from `GET /sessions/{id}` on mount and on session change, and switches it with `PATCH /sessions/{id}` (`{"agent_mode": "plan"}`), with optimistic update and rollback + inline error on failure; it is disabled while streaming, on connection error or with a pending interrupt, and blocks the composer until the PATCH settles. The mode is never sent in `/messages` or `/resume` payloads, never stored in `localStorage`, and has no client-side tool/prompt logic — the server session row is the single source of truth.
- **Streaming**: WebSocket manager + SSE-compatible REST routes for token and tool events (`B-11`…`B-20`).
- **Separate port variable**: `ORYA_NEXTJS_PORT` (default 3000) is reserved for the Next.js frontend.

### Slash commands

Both UIs resolve preset commands through the server — `GET /slash/commands` feeds autocomplete; clients send only the command text. All eight presets are ordinary chat turns, so tool calls still pass the normal permission policy:

| Command | Effect |
| --- | --- |
| `/review [path\|diff]` | Findings with severity, missing tests and security issues |
| `/explain [path\|symbol]` | Structured explanation via `read` + LSP |
| `/audit` | Dependency vulnerability report (`pkg audit`) |
| `/plan [task]` | Plan only (cheap tier, no tool execution) |
| `/compare [a b]` | File/ref comparison via `git diff` |
| `/check [focus]` | Diagnostics + focused test run |
| `/history [n]` | Commit summary via `git log` |
| `/component [name]` | Scaffold via the existing `write` tool (permission-gated) |

Local commands handled by the clients before a chat turn: `/learn`, `/memory`, `/skills`.

## CLI

`orya` is the console entry point (`orya --help`):

| Command | Effect |
| --- | --- |
| `orya --sandbox …` | Global flag: sets `ORYA_SANDBOX_ENABLED=1` for the process |
| `orya import --from opencode\|continue\|aider\|cline` | Ingest provider config from another agent into local YAML |
| `orya db migrate` | Apply pending Alembic migrations |
| `orya db downgrade <rev>` | Roll back to a revision (e.g. `base`) |
| `orya db current` | Print the current database revision |
| `orya auth token --user <sub> [--ttl <s>]` | Mint a Bearer JWT |
| `orya config show` | Redacted effective settings with per-field source |
| `orya config check [--fix]` | Validate prod guardrails (exit 1 on violations) |
| `orya batch run --input prompts.yml --output results.jsonl` | Async batch benchmark over HTTP |
| `orya batch compare --current results.jsonl --baseline main/results.jsonl` | Diff two benchmark runs |
| `orya backup create\|list\|verify\|restore\|prune\|archive\|s3-prune` | Backup & DR operations (see below); `restore` refuses live overwrite without `--force` |
| `orya acp` | Run the Agent Client Protocol server over stdio (`P-30`) |

## MCP & ACP

### MCP client v2

- **External servers** — `ORYA_MCP_CONFIG_PATH` (default `~/.orya/mcp.json`, Claude Desktop `mcpServers` format) or `ORYA_MCP_SERVERS` JSON override; set `ORYA_MCP_CLIENT_V2=false` to disable.
- **Tool bridge** — discovered tools are exposed to the graph as `mcp__<server>__<tool>` through `app/mcp/bridge.py`.
- **Hardening (`P-29`)** — OAuth 2.1 loopback PKCE (`ORYA_MCP_OAUTH_*`), `${VAR}` credential indirection, per-tool timeout (`ORYA_MCP_TOOL_TIMEOUT_S`), bounded retry attempts (`ORYA_MCP_CALL_MAX_ATTEMPTS`), circuit breaker (`ORYA_MCP_CIRCUIT_*`), payload and tool-count caps (`ORYA_MCP_MAX_PAYLOAD_BYTES`, `ORYA_MCP_MAX_TOOLS`).
- **Trace propagation** — W3C `traceparent` and MCP trace headers are injected at the boundary (`ORYA_MCP_TRACE_PROPAGATION_ENABLED`); `eval/nightly_mcp_trace_eval.py` checks trace completeness against `eval/datasets/mcp_trace_completeness.jsonl`.
- **OriaHS facade** — `app/mcp/oriahs_mcp.py` exposes the sibling OriaHS REST service over MCP; `app/mcp/judge_mcp.py` exposes the tournament judge; `app/mcp/lsp_mcp.py` and `app/mcp/ukb_mcp.py` expose LSP/UKB facades.

### ACP server

`orya acp` implements the Agent Client Protocol over stdio (`app/acp/`): session lifecycle, prompts, permission callbacks, host capability negotiation and metrics/spans (`acp.session`, `acp.prompt`, `acp.permission`). `session/new` returns `availableModes` (`build`, `plan`, `architect`) and a per-session `currentModeId` (default `build`); `session/set_mode` validates `modeId` (legacy `default`/`accept_edits` → `build`, unknown → `INVALID_PARAMS`), updates that session's graph and policy and emits `current_mode`. Read-only modes block host-backed write/terminal mutations before the permission callback. Logging and trace output are diverted so protocol frames keep stdout exclusively.

## Database & Migrations

- **Runtime**: asyncpg pool — sessions, session log, memory audit log, experiments, LLM migrations, branches, RLS-scoped tables.
- **Checkpoints**: a separate psycopg pool (`AsyncPostgresSaver`) — loop-bound singleton; checkpoint tables are created by `setup()`, not in `schema.sql`/Alembic.
- **L1 memory**: SQLite FTS5 store at `ORYA_MEMORY_L1_DB` (optional SQLCipher key `ORYA_SQLCIPHER_KEY`) plus outbox table for L2 indexing.
- **Schema**: `app/db/schema.sql` is canonical; Alembic orchestrates migrations (`alembic/versions/NNNN_name.py` wrap `app/db/migrations/NNNN_name.sql`). Current revisions: `0001_init`, `0002_session_log_encryption`, `0003_branch_schema`, `0004_multi_tenant_rls`, `0005_ab_framework`, `0006_llm_migration_framework`, `0007_agent_modes`.
- **All entry points** funnel through `app/db/migrate.py` (`make db-migrate`, `orya db migrate`, the compose `api` container).
- **SQLAlchemy/Alembic** are imported only by `migrate.py`/`alembic/`; app code stays asyncpg-only.

> **A schema change requires THREE edits**: `schema.sql` + a new migration SQL + an Alembic wrapper. `tests/unit/test_db_schema.py` (SQL drift) and `tests/unit/test_alembic.py` (1:1 wrapper) fail otherwise.

## Deployment

### Docker Compose

Five profiles (see [Starting the full Docker stack](#starting-the-full-docker-stack)). Bare `docker compose up -d` stays postgres+redis only — locked by `tests/unit/test_docker_compose.py`. Set `COMPOSE_PROFILES` in `.env` to add the app and/or observability services. The `app` profile includes `api`, `chainlit`, `oriahs-mcp` and `judge-mcp`; `observability` adds Langfuse v3, ClickHouse, MinIO, Prometheus, Grafana and `sampler-proxy`; `backup` runs wal-g PITR; `lsp-full` is an opt-in language-server sidecar.

### Dockerfiles

- `deploy/Dockerfile` — one image, two commands: `api` → `uvicorn app.main:app` (default) and `chainlit` → `chainlit run app/ui/chainlit_app.py`. Multi-stage build on `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`; installs ripgrep and libpq5; `orya db migrate` runs before uvicorn.
- `deploy/Dockerfile.postgres` — PostgreSQL 16 + wal-g; `deploy/Dockerfile.oriahs-mcp`, `deploy/Dockerfile.judge-mcp`, `deploy/Dockerfile.lsp-full` — MCP/judge and language-server sidecars.

### Backup & DR

`orya backup create|list|verify|restore|prune|archive|s3-prune` writes a checksummed archive (PostgreSQL custom dump + L0/L1 memory + session JSONL) into `ORYA_BACKUP_DIR`; `restore` requires `--force` to overwrite live data. WAL archiving / PITR uses wal-g (`backup` compose profile); Redis uses AOF + RDB on a persistent volume. Off-site archives go to S3/MinIO (`ORYA_BACKUP_S3_ENABLED`). Recovery procedures and RTO/RPO targets: [`DR.md`](DR.md).

### Production checklist

- [ ] `ORYA_ENV=prod` and `orya config check` passes
- [ ] `AUTH_ENABLED=true` + `AUTH_SECRET_KEY` (32-byte hex)
- [ ] `ORYA_RATE_LIMIT_ENABLED=true`
- [ ] `CORS_ORIGINS` non-wildcard
- [ ] `ORYA_SESSION_LOG_ENCRYPTION_ENABLED=true` + key set
- [ ] `ORYA_COST_ROUTER_ENABLED=true` with budget + fallback model
- [ ] `LANGFUSE_HOST` + both keys set (or the sampler proxy in front)
- [ ] `ORYA_LLM_TRACE_ENABLED=true`
- [ ] Postgres / Redis persistence volumes
- [ ] Backups for `~/.orya` — `orya backup create` (see `DR.md`)
- [ ] `ORYA_BACKUP_S3_ENABLED=true` + `AWS_*` credentials for off-site archive
- [ ] For multi-tenant deployments: `ORYA_RLS_ENABLED=true`, tenant policies and `X-Tenant-ID` at the proxy
- [ ] For external MCP servers: `ORYA_MCP_CONFIG_PATH`/`ORYA_MCP_SERVERS`, `${VAR}` credentials and OAuth settings reviewed

## Testing

| Suite | Path | When |
| --- | --- | --- |
| **unit** | `tests/unit/` (141 test modules) | Always — no infra |
| **integration** | `tests/integration/` (29 modules) | Postgres / live providers / `rg` (conditional self-skip) |
| **e2e** | `tests/e2e/` (9 modules) | Always — fake-model HTTP/UI round trips incl. ACP and production DoD |
| **smoke** | `tests/smoke/` (2 modules) | Always — canonical tasks with a scripted fake model |

```bash
uv run pytest                    # full suite; expect conditional skips without infra
uv run pytest -x                 # fast-fail locally
make lint && make test           # lint gate is ruff check + ruff format --check
make check                       # lint + format + mypy app
```

CI (`.github/workflows/ci.yml`) runs lint + mypy (non-blocking), Python 3.11/3.12 unit/e2e/smoke with coverage, Postgres/Redis integration tests, and a `pip-audit` security gate. `tests/unit/test_readme.py`, `test_pages_site.py` and `test_docker_compose.py` keep documentation, Pages config and Compose structure in sync.

## Project Structure

```
OryaAgent/
├── app/
│   ├── main.py                  # FastAPI app + `orya` CLI entry point
│   ├── api/                     # routers + middleware (sessions, memory, batch, experiments, health…)
│   ├── acp/                     # Agent Client Protocol server (stdio)
│   ├── batch/                   # BatchRunner, comparator, jobs, loader
│   ├── cli/                     # `orya acp` etc.
│   ├── core/
│   │   ├── agent.py / graph.py  # agent runtime, LangGraph state machine
│   │   ├── prompt.py / context.py / system_prompt_builder.py
│   │   ├── permissions.py / security.py / workspace.py
│   │   ├── auth/                # bearer-JWT, rate limiting
│   │   ├── agents_md/           # AGENTS.md discovery, parsing, references, confinement
│   │   ├── capability/          # per-language capability programs
│   │   ├── dfc/                 # HEAT/HOT/WARM/COLD/ICE context + compactor
│   │   ├── language/            # multi-language capability layer (B-30)
│   │   ├── lsp/                 # LSP bus, 19 language configs, watcher, registry
│   │   ├── memory/              # MDStore, SQLiteStore, outbox, extractor, learn_eval, compactor
│   │   ├── observability/       # spans, Langfuse exporter, SDK bridge, PII
│   │   ├── retrieval/           # RetrievalOrchestrator, heuristics, rerank policy
│   │   ├── tools/               # CapabilityRegistry + triggers
│   │   ├── ukb/                 # Unified Knowledge Bus router/config
│   │   ├── workflow/            # tri-model, tournament, best-of-N, predictive planner, symbolic classifier
│   │   ├── llm/                 # single seam: factory, routers, prompt cache, pool, YAML
│   │   └── db/                  # schema.sql, migrate.py, checkpoints
│   ├── hooks/                   # pre/post-tool hooks + auto-format/lint per language
│   ├── mcp/                     # OriaHS/judge/LSP/UKB MCP servers + MCP v2 client/bridge
│   ├── skills/                  # declarative skill bundles + code-review skill
│   ├── tools/                   # 35 tool modules (file, git, pkg, web, LSP, OriaHS, memory, retrieval…)
│   ├── ui/                      # Chainlit app + legacy UI routers
│   ├── web/                     # Next.js app/static helper, WebSocket manager, memory UI
│   └── db/                      # schema.sql, migrations, checkpoints
├── alembic/                     # 6 versioned migration wrappers
├── deploy/                      # Dockerfiles, prometheus, clickhouse configs
├── grafana/provisioning/        # datasource + 5 dashboard JSONs
├── scripts/                     # start/stop + audit gate
├── tests/                       # unit / integration / e2e / smoke
├── analytics/                   # design docs, roadmaps, ADRs, this guide
├── docs/                        # full-guide mirror, DR.md, topic notes
├── eval/                        # nightly offline eval scripts + datasets
├── ENV.md                       # environment-variable reference
├── docker-compose.yml           # profiles: default, app, observability, backup, lsp-full
├── Makefile
└── pyproject.toml
```

## Roadmap & Phases

| Phase | Status | Tickets |
| --- | --- | --- |
| **MVP** | ✅ done | `M-00` (bootstrap) → `M-28` (failure recovery) + `MVP-POLISH` |
| **ALPHA** | ✅ done | `A-00` auth · `A-01` rate-limit · `A-02` LLM trace · `A-03` perm audit · `A-04` health · `A-05` session-log encryption · `A-06` JSONL span cross-link · `A-07` cache LRU+Redis · `A-08` smoke v2 · `A-09` README v2 · `A-10` compose v2 · `A-11` Alembic · `A-12` Settings v2 + `orya config` · `A-13` CostAwareRouter · `A-14` cost spans · `A-15` Langfuse OTLP · `A-16` OryaObs SDK + PII · `A-17` sampler-proxy · `A-18` TieredModelRouter · `A-19` prompt cache · `A-20` connection pool |
| **BETA (v7)** | ✅ done | `B-00` removed · `B-01` OriaHS MCP · `B-02` search · `B-03` index · `B-04/B-05` hooks + auto-format · `B-06/B-07` skills + code-review · `B-08` merged into `M-20` · `B-09/B-10` fork/merge · `B-11`…`B-20` Next.js UI + memory/branch/skills/hooks screens · `B-21` SQLite L1 + outbox · `B-22` memory extractor · `B-23` memory CRUD/export/import · `B-24` DFC · `B-25` Tri-Model · `B-26` LSP-native · `B-27` UKB · `B-28` RetrievalOrchestrator · `B-29` CapabilityRegistry · `B-30` multi-language capabilities |
| **PROD (v7)** | ✅ done | `P-00`…`P-16` OriaHS/RLS/A-B/sandbox/epoch/migration/shadow/chaos/DR/Grafana/prefetch done · `P-17` streaming partial results · `P-18` memory_search · `P-19` W3C/MCP tracing + `/learn` offline-eval · `P-20`…`P-26` batch/symbolic/predictive/tournament/concurrent-tester/rerank/best-of-N done · `P-27` AGENTS.md · `P-28/P-29` MCP client + hardening · `P-30` ACP · `P-31/P-32` LSP transport + expansion · `P-33` web tools · `P-34` planning/todo + generic subagents · `P-35`…`P-38` file-ops/git/pkg/slash commands done |

Known source-wiring gaps are called out in [Built-in Tools](#built-in-tools) and [Hooks, Skills & Branching](#hooks-skills--branching): the tool modules and router files exist, but a few registry/mount entries are still missing from `get_tools()`/`app/main.py`.

Design docs live in `analytics/` (architecture, roadmaps, backlogs per phase) plus ADRs in `analytics/adr/` and `analytics/orya-architect2/adr/`.

## Contributing

- **Conventions**: module docstrings open with the ticket id; commits follow `<ticket>: <summary> (...)`.
- **Tools**: `@tool` + async + `Annotated[str, "..."]` params; blocking work via `asyncio.to_thread`; failures raise `ToolException` (chain with `from exc`).
- **Windows**: the agent tool shell is PowerShell 5.1 (no `&&`; use `; if ($?) { ... }`).
- **Ruff**: line-length 88, double quotes, isort on; fix with `make format`.
- **External binary deps**: `rg` (ripgrep) on PATH.

See [`CONTRIBUTING.md`](../CONTRIBUTING.md) for the long-form guide and `AGENTS.md` for agent-pair-programming conventions.

## License

[MIT](../LICENSE) © OryaAgent Team.

OryaAgent integrates with (but does not bundle) the sibling `OryaObservability` SDK for advanced PII masking and the sampler proxy; that integration is opt-in via `uv pip install -e ../OryaObservability`.
