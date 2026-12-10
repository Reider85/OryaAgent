# OryaAgent — Full Guide

**Self-hosted senior Python coding agent with a web UI and long-term memory.** FastAPI + LangGraph + Chainlit, 30+ LLM providers, permission-gated tool execution, per-user budgets and production-grade observability — all in one Docker-Compose-friendly stack.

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
- [Built-in Tools](#built-in-tools)
- [Long-term Memory](#long-term-memory)
- [LLM Providers](#llm-providers)
- [Security](#security)
- [Observability](#observability)
- [Cost Management](#cost-management)
- [Performance](#performance)
- [API Reference](#api-reference)
- [Chainlit UI](#chainlit-ui)
- [CLI](#cli)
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

- **A LangGraph state machine** drives every turn: `agent → human → tools → assess → (agent | recover)`, with streaming SSE output, an interrupt-driven permission gate on destructive operations and automatic failure recovery.
- **Durable long-term memory** across six Markdown files (project context, learned facts, preferences, hard facts, decisions) with atomic appends, background compaction and a hybrid lexical + semantic search layer.
- **One declarative LLM seam** covers 30+ providers and 45+ model aliases — Western, Chinese, aggregators and local servers — configured entirely in YAML.
- **Production-grade safety**: bearer-JWT auth, rate limiting, row-level multi-tenancy, prompt-injection detection, session-log encryption at rest and an OS-level bash sandbox.
- **Cost control**: per-user daily USD budgets with automatic model degrade, tiered complexity routing, tournament / best-of-N fan-outs and provider-native prompt caching.
- **Full observability**: OpenTelemetry-style spans exported to Langfuse, Grafana dashboards, Prometheus metrics and a ClickHouse audit trail.

MVP and ALPHA phases are fully implemented; the PROD phase is in active development (see [Roadmap & Phases](#roadmap--phases)).

## Feature Tour

### The agent

- **Deterministic state machine** — `agent → human → tools → assess → (agent | recover)` node ordering, enforced by tests.
- **Interrupt-driven permission gate** — destructive tool calls (`write` / `edit` / `bash` with `rm`/`mv`/`sudo`) pause the run and wait for `approve | deny | always` from the UI. Batches are all-or-nothing.
- **Failure recovery** — every tool error is triaged; the model is asked for alternative plans (bounded rounds) and recovery tokens are dropped from the streamed reply.
- **Streaming-first** — turns stream as SSE: `token`, `tool_start`, `tool_end`, `interrupt`, `budget`, `done`, `error`.
- **Token-efficient prompts** — cache-first layout: stable sections first, dynamic git/memory blocks last.

### Tools

Six filesystem/shell tools in a locked order — `read`, `write`, `edit`, `bash`, `grep`, `glob` — plus optional LSP tools (format, organize imports, call hierarchy), web tools (`web_search`, `web_fetch`), package-manager tooling and the OriaHS semantic search/index tools. Every path is validated before I/O; every output is wrapped as untrusted content and scanned for prompt injection. See [Built-in Tools](#built-in-tools).

### Memory

Six Markdown files with per-file byte budgets, atomic appends (`O_APPEND` + `fsync` under a lock), archive-first background compaction, a `/learn` endpoint that turns free-form notes into structured records, and a hybrid FTS5 + semantic `memory_search` layer. See [Long-term Memory](#long-term-memory).

### Providers

30+ providers across four tiers — Western (Anthropic, OpenAI, Gemini, Grok), Chinese (DeepSeek, Qwen, GLM/Z.AI, MiMo, Kimi, Baichuan…), aggregators (OpenRouter, Together, Groq, SiliconFlow…) and local (Ollama, LM Studio, vLLM, llama.cpp…). Adding an OpenAI-compatible provider is YAML-only. Import your existing config from opencode, continue, aider or cline with one command. See [LLM Providers](#llm-providers).

### Safety

Bearer-JWT auth, per-user rate limiting, row-level multi-tenancy, strict/permissive/auto permission modes, session-log encryption at rest, prompt-injection detection, path-validated tools, a bash sandbox (bwrap / sandbox-exec / Job Object) and protected instruction files. See [Security](#security).

### Observability

One span seam feeds Langfuse (OTLP/HTTP JSON export), the OryaObservability SDK with PII masking, a sampling proxy with an always-keep audit trail, Prometheus metrics and four file-provisioned Grafana dashboards. See [Observability](#observability).

### Cost control

Per-identity daily USD budgets (degrade at 70%, warn at 90%, refuse at 100%), tiered small/large/tournament model routing, cheap best-of-N fan-out under low budgets and provider-native prompt caching. See [Cost Management](#cost-management).

### UI

A Chainlit web UI on `:8001` — session management, provider/model settings, interrupt approval dialogs, folder picker and slash commands (`/review`, `/explain`, `/plan`, `/audit`, `/compare`, `/check`, `/history`, `/component`). See [Chainlit UI](#chainlit-ui).

---

## Requirements

- **Python 3.11+** (3.12 is the repo venv; 3.13/3.14 supported — pin with `uv python pin 3.12` if langchain compatibility complains).
- **[uv](https://docs.astral.sh/uv/)** for dependency management.
- **Docker & Docker Compose** (for PostgreSQL 16 and Redis 8).
- **ripgrep** binary on `PATH` (a hard dependency of the `grep`/`glob` tools).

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
| `app` | `api` · `chainlit` |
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
| Observability status | `GET /health/observability` |
| Sampler proxy | `GET /health/sampler-proxy` |
| Prometheus metrics | `GET /metrics` |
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
                         ┌─────────────────────────────┐
                         │         Chainlit UI          │
                         │   app/ui/chainlit_app.py     │  (port 8001)
                         │   pure httpx + SSE client    │
                         └───────────────┬─────────────┘
                                         │  HTTP/SSE
                                         ▼
   ┌──────────────────────────────────────────────────────────────┐
   │                         FastAPI app                           │
   │                       app/main.py                             │  (port 8000)
   │   lifespan: cache · rate-limit · cost-store · Langfuse        │
   │             exporter · observability SDK · projection ·       │
   │             compaction workers                                 │
   │                                                               │
   │   routers: llm · sessions · learn · memory · metrics ·        │
   │             workspace · health                                 │
   │   middleware: auth · rate-limit · CORS · X-Request-ID         │
   └───────────────┬──────────────────────────┬────────────────────┘
                   │                          │
                   ▼                          ▼
   ┌───────────────────────────┐   ┌──────────────────────────────┐
   │   LangGraph build_graph    │   │   LLM seam (app/core/llm)     │
   │   app/core/graph.py        │   │   factory.get_llm()           │
   │                            │   │   cost/tiered routers         │
   │  agent → human → tools →   │   │                               │
   │  assess → (agent|recover)  │   │   YAML: providers / models /  │
   │                            │   │   capabilities / pricing      │
   └─────┬───────────────┬──────┘   └───────────────┬──────────────┘
         │               │                          │
         ▼               ▼                          ▼
  ┌─────────────┐  ┌──────────────┐    ┌────────────────────────┐
  │   Tools     │  │ Permissions  │    │  Observability seam     │
  │ read/write/ │  │  Permission  │    │  spans → emit_span      │
  │ edit/bash/  │  │   Policy →   │    │  langfuse exporter      │
  │ grep/glob   │  │  interrupt() │    │  PII masking            │
  │ + LSP/web/  │  │  resume()    │    └────────────────────────┘
  │   search    │  └──────────────┘
  └──────┬──────┘
         ▼
   ┌─────────────────────────────────────────────────────────────┐
   │  Long-term memory (app/core/memory)                          │
   │  MDStore: 6 MD files + memory/archive/ · background          │
   │  compactor · /learn · hybrid memory_search                   │
   └─────────────────────────────────────────────────────────────┘

   ┌─────────────────────────────────────────────────────────────┐
   │  Persistence                                                  │
   │  asyncpg pool (sessions) · psycopg pool (LangGraph            │
   │  checkpoints) · Redis (cache + rate-limit + cost-store) ·     │
   │  Alembic migrations                                           │
   └─────────────────────────────────────────────────────────────┘
```

**Dependency direction matters (enforced by tests):**

- `app/core/llm/` — the **only** place `langchain_anthropic` / `langchain_openai` may be imported.
- `app/core/graph.py` — `build_graph(tools, model, checkpointer, policy, *, system_prompt_fn, trim_fn)`; must not import `prompt.py` / `context.py` (they are injected callables — cacheable-prefix ordering depends on it).
- `app/core/tools.py` — `get_tools()` returns exactly `[read, write, edit, bash, grep, glob]` in that order.
- `app/core/permissions.py` — precedence `deny → session allowlist → allowlist → mode`; fail-closed.
- `app/core/memory/` — `MDStore` is the only entry point for the six MD files.
- `app/db/` — only `migrate.py` + `alembic/` may import SQLAlchemy/Alembic; app code stays asyncpg-only.

## The Agent Loop

`app/core/graph.py :: build_graph(...)` assembles a LangGraph state machine with the core loop nodes:

```
   ┌───────┐    ┌────────┐    ┌───────┐    ┌────────┐
   │ agent │───▶│ human  │───▶│ tools │───▶│ assess │
   └───────┘    └────────┘    └───────┘    └────┬───┘
       ▲            ▲                         │
       │            │                         ├── ok ─────▶ agent
       │            │                         │
       │            └──── recover ◀── error ──┘
       │                   │
       └───────────────────┘
```

- **`agent`** — invokes the model (selected by the cost router between turns). Streams tokens back to the SSE channel.
- **`human`** — consumes `PermissionPolicy.check()`; turns `ask` decisions into `interrupt()` pauses. The UI answers with `resume_command("approve" | "deny" | "always")` (the last whitelists the tool for the session).
- **`tools`** — runs the batch. A cache hit returns `ToolMessage(metadata={"from_cache": True})`.
- **`assess`** — triages tool results. Success → back to `agent`. Error → `recover`.
- **`recover`** — asks the model for alternative plans (bounded by `ORYA_RECOVERY_MAX_ROUNDS` / `ORYA_RECOVERY_VARIANTS`). Recover-node tokens are **dropped from the streamed reply** so the user only sees the final answer.
- **`finalize`** — soft stop. When a doom loop is detected, an injected `until(state)` condition fires, or LangGraph is close to `ORYA_RECURSION_LIMIT`, the turn ends with a text-only answer (`tool_choice="none"` + `MAX_STEPS_PROMPT`) instead of raising `GraphRecursionError`. The `done` payload carries `stop_reason` (`doom_loop` / `recursion_guard` / `condition`); this is an audit signal, not a UI error.

**Batch semantics** — if any call in one AI message is refused (by a rule or by the user), the whole batch is refused. Providers require exactly one `ToolMessage` per tool-call id; partial execution would desync the conversation history.

**Loop guards** — a repeated tool call with identical arguments is a doom loop (`ORYA_DOOM_LOOP_THRESHOLD`, default 3): the permission gate asks the user (or `ORYA_DOOM_LOOP_ACTION=finalize` stops immediately). `build_graph(..., until=...)` adds a caller-supplied stop condition for planners. The recursion limit is only an emergency backstop; `ORYA_AGENT_SOFT_STOP_ENABLED` turns it into a normal text answer.

## Built-in Tools

All tools live in `app/tools/`, are async, take `Annotated[str, "..."]` params, raise `ToolException` on failure, and shell out to ripgrep through the shared `_rg.py` seam.

| # | Tool | Mode | Cached | Notes |
| --- | --- | --- | --- | --- |
| 1 | `read` | read-only | yes | `validate_path()` before I/O |
| 2 | `write` | destructive | never | `mkstemp` (same dir) → `fsync` → `os.replace`; invalidates the path cache |
| 3 | `edit` | destructive | never | atomic find-and-replace / line edit |
| 4 | `bash` | destructive | never | prefers Git Bash, skips the WSL shim, falls back to `cmd.exe` |
| 5 | `grep` | read-only | yes | ripgrep-backed content search; single JSON doc result |
| 6 | `glob` | read-only | yes | ripgrep-backed file globbing; single JSON doc result |

Additional opt-in tools: LSP-based format / organize-imports (permission-gated) and read-only call hierarchy; `web_search` / `web_fetch` (injection-scanned, SSRF-guarded, 15-min cached); the `pkg` tool for npm/pip/uv/cargo/go with a fixed command matrix and trusted-source allowlists; and the OriaHS semantic tools (`oriahs_search`, `oriahs_index`, `reindex_codebase`, `oriahs_wait_index`, `oriahs_delete`).

**Untrusted-output handling** — every user-visible file/shell output goes through `wrap_untrusted()` / `detect_injection()` in `app/core/security.py`.

**Adding a core tool = 5 steps** (enforced by `tests/integration/test_tools_integration.py`): create `app/tools/<name>.py` → re-export from `__init__.py` → add to `get_tools()` (preserve the locked order) → add to the integration test's `EXPECTED_NAMES` → unit tests (read-only tools also join the permission allowlist).

## Long-term Memory

The L0 memory layer is a **Markdown-first**, durable, append-only store with background compaction.

### The six files

| File | Budget (bytes) | Purpose |
| --- | --- | --- |
| `PROJECT.md` | 8 192 | Project context (mission / stack) |
| `LEARNED.md` | 4 096 | Things the agent learned |
| `PREFERENCES.md` | 2 048 | User preferences |
| `FACTS.md` | 2 048 | Hard facts about the codebase |
| `DECISIONS.md` | 2 048 | Short ADR-style decisions |
| `MEMORY_INDEX.md` | default | BETA placeholder index |

### The seam

- **`MDStore`** — `append` / `read` / `read_all` / `mtime` / `stats` / `compact_if_needed` / `rewrite`. Atomic appends: one `os.write` into `O_APPEND` + `fsync` under a per-file lock; `fcntl.flock` where available. Rewrites are locked read-modify-write ending in `tmp` + `fsync` + `os.replace`. Never open the MD files directly — use `get_md_store()`.
- **Background Compactor** — runs on the FastAPI lifespan (`ORYA_MEMORY_COMPACT_INTERVAL_SECONDS`, `0` disables). Strategy: partition raw blocks (headers and free text are always kept), **append candidates to `memory/archive/{stem}_{UTCdate}.md` first**, then rewrite the file under the lock. A failed pass never kills the loop.
- **`/learn` endpoint** — turn a free-form note into structured `MemoryItem` records appended to the right file. Explicit user commands (`/learn`, `/memory/*`) never interrupt the permission flow.
- **`memory_search`** — hybrid recall over L1 (SQLite FTS5 lexical) and L2 (OriaHS/Qdrant semantic), merged with configurable weights, plus automatic memory extraction from recent turns by a small model.

### Memory endpoints

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/memory` · `/sessions/{id}/memory` | All six files' contents |
| `GET` | `/memory/stats` · `/sessions/{id}/memory/stats` | Per-file size, mtime, % of budget |
| `POST` | `/memory/compact` · `/sessions/{id}/memory/compact` | Force a compaction pass |
| `POST` | `/learn` · `/sessions/{id}/learn` | Append structured memories |

## LLM Providers

`app/core/llm/factory.py :: get_llm(provider, model)` is the **single** place a chat model is constructed. Everything else is declarative YAML:

| File | Purpose |
| --- | --- |
| `providers.yaml` | One entry per provider: adapter (`anthropic` / `openai` / `google_genai` / `openai_compat`), base URL, env var for the key, default model, tier |
| `models.yaml` | 45+ stable aliases mapped to `(provider, model_id, context_window, supports_tools, supports_streaming, suggests)` |
| `capabilities.yaml` | Per-model capability matrix; reasoning models without reliable tool-calling are detected and fail-fast with a `suggests:` replacement |
| `pricing.yaml` | Per-token USD pricing; consumed by the cost tracker |

### Four provider tiers (30+ entries)

| Tier | Providers |
| --- | --- |
| **Western** | Anthropic · OpenAI · Google Gemini · xAI Grok |
| **Chinese** | DeepSeek · Qwen · GLM / Z.AI · Xiaomi MiMo · Moonshot / Kimi · Baichuan · Minimax · StepFun · Yi · iFlytek · SenseNova · ByteDance Doubao · Tencent Hunyuan · Baidu ERNIE |
| **Aggregator** | OpenRouter · Together · Groq · Fireworks · SiliconFlow · NVIDIA NIM · Cerebras · SambaNova · OpenCode Zen · OpenCode Go |
| **Local** | Ollama · LM Studio · vLLM · llama.cpp · TGI · LocalAI · Jan · GPT4All |

### Importers

```bash
orya import --from opencode   # opencode.json
orya import --from continue   # ~/.continue/config.json
orya import --from aider      # .aider.conf.yml
orya import --from cline      # VS Code Cline settings
```

Each importer prints found providers, the chosen default and the missing env vars you need to activate.

### LLM HTTP API

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/providers` | All providers from `providers.yaml` |
| `GET` | `/models` | All aliases from `models.yaml` |
| `GET` | `/models/remote/{provider}` | Live `GET /v1/models` from the provider |
| `GET` | `/health/{provider}` | Probe the provider health path |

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
- **Fail-closed**: no checkpointer ⇒ `ask` = `deny`; unknown resume answer = `deny`; a mixed approve/refuse batch is wholly refused.
- **Protected files** — changing `AGENTS.md` / `AGENT.md` / `CLAUDE.md` always requires explicit confirmation; "always" does not grant a persistent bypass.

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
| `llm.call` | `gen_ai.*`, `cost.input_tokens`, `cost.output_tokens`, `cost.usd` |
| `agent.loop` | turn id, model alias, tier |
| `tool.call` | tool name, args (PII-masked), `from_cache` |
| `memory.write` | file, bytes (PII-masked) |
| `permission.audit` | tool, decision (`allow`/`ask`/`deny`), reason |
| `recovery.*` | round, variants tried |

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
| `GET` | `/health/observability` | Langfuse exporter + SDK + sampler-proxy status |
| `GET` | `/health/sampler-proxy` | `GET /sampler/status` proxied |

### Metrics

`GET /metrics` exposes spend (`orya_llm_cost_usd_total`), router switches, span throughput and error rates (`orya_agent_spans_total`, `orya_agent_span_duration_ms_*`), cache hits/misses/evictions, pool health, tournament and best-of-N outcomes, predictive-planner accuracy and more. Per-tool cache stats: `GET /tools/cache-stats`.

### Grafana dashboards

The `observability` profile starts Grafana on `:3001` (default login `admin`/`admin` — override it). Datasources and dashboards are **file-provisioned only** from `grafana/provisioning/` — no manual import:

- `orya-throughput` — LLM/tool/agent span rates, cache lookups, A/B assignments
- `orya-latency` — average/max span duration, shadow-traffic duration
- `orya-cost` — USD/s and cumulative spend per model, budget switches
- `orya-errors` — error spans, export drops, injection warnings, backup failures

Production note: configure Redis `maxmemory-policy allkeys-lru` server-side so the shared cache evicts cleanly.

## Cost Management

Per-identity daily USD budgets with graceful degradation:

```
   turn requested ──► resolve_turn_model(identity, alias)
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

**Tiered routing** adds complexity-based selection on top: `small` → cheap alias, `large` (default) → full alias, `tournament` → parallel fan-out. The tier picks the model; the budget can only *lower* it to `small` at 90%.

**Tournament / best-of-N** — when a turn is marked `tournament`, N executors run in parallel at different temperatures and a judge model picks the winner; when the remaining budget is small, the cheaper best-of-N fan-out (same model, deterministic criteria match) runs instead. Both degrade to a single executor when the estimated cost is over the cap.

## Performance

- **Prompt caching** — the stable system-prompt prefix is cached provider-natively (Anthropic `cache_control`, OpenAI automatic, Gemini context-caching); hit rate is exposed as `orya_prompt_cache_hit_rate`.
- **Context epochs** — the prefix cache is invalidated per epoch; changing the prompt version, tools or memory files bumps the epoch (`orya_context_epoch_total{reason}`).
- **Connection pool** — per-provider keepalive clients (warm TCP+TLS), async health checks, `tcp.pool_hit` / `tcp.connect_duration_ms` span attributes, pool metrics.
- **Speculative prefetch** — partial model tool-call chunks warm the read cache before the tool node asks (detached, bounded, silent on failure).
- **Predictive planner** — a small background model predicts the next prompt and pre-warms LSP/memory hints into a Heat Cache above a confidence threshold, with DPO feedback loop.
- **Concurrent tester** — AST-aware validation of partial candidate diffs while the executor streams; an early fail stops the executor within 100 ms.

## API Reference

All endpoints are mounted under `/`. Health is always public; everything else requires the Bearer header when `AUTH_ENABLED=true`. Interactive docs: `http://localhost:8000/docs`.

### Sessions

| Method | Path | Effect |
| --- | --- | --- |
| `POST` | `/sessions` | Create a session (provider, model, system-prompt overrides, workspace) |
| `GET` | `/sessions` | List sessions |
| `GET` | `/sessions/{id}` | Session metadata + state |
| `PATCH` | `/sessions/{id}` | Update session metadata |
| `DELETE` | `/sessions/{id}` | Delete session |
| `POST` | `/sessions/{id}/messages?stream=true` | Send a turn → SSE stream |
| `POST` | `/sessions/{id}/resume?stream=true` | Answer an `interrupt` with `approve` / `deny` / `always` → SSE stream |
| `POST` | `/sessions/{id}/batch/run/async` | Start an async batch benchmark (returns a `job_id`) |
| `GET` | `/batch/status/{job_id}` · `/batch/results/{job_id}` | Poll / fetch batch results |

### SSE frame contract

```
event: token          data: {"text": "import "}

event: tool_start     data: {"name": "bash", "args": {...}, "span_id": "..."}

event: tool_end       data: {"name": "bash", "from_cache": false, "span_id": "..."}

event: interrupt      data: {"calls": [...], "message": "Approve edit?"}

event: budget         data: {"spend_usd": 0.42, "budget_usd": 1.0, "model": "glm-4.5-flash", "degraded": true}

event: done           data: {"turn_id": "...", "tokens_in": 1234, "tokens_out": 567, "cost_usd": 0.012}

event: error          data: {"message": "...", "code": "..."}
```

### Other groups

| Group | Endpoints |
| --- | --- |
| LLM | `GET /providers` · `/models` · `/models/remote/{provider}` · `/health/{provider}` |
| Memory & Learn | `GET /memory` (+ `/stats`, scoped variants) · `POST /memory/compact` · `POST /learn` |
| Observability | `GET /health` · `/health/observability` · `/health/sampler-proxy` · `/metrics` · `/tools/cache-stats` |
| Workspace | `GET /workspace/browse` |
| Slash commands | `GET /slash/commands` |
| Experiments | `POST /experiments` · `GET /experiments/{id}` · `GET /experiments/{id}/metrics` · `POST /sessions/{id}/experiment/feedback` |
| LLM migrations | `POST /llm-migrations` · `POST /llm-migrations/{id}/ramp` · `POST /llm-migrations/{id}/rollback` · `GET /llm-migrations/{id}` |

## Chainlit UI

`app/ui/chainlit_app.py` is a **pure `httpx` client** of the FastAPI API — it never builds or drives a graph.

- **Endpoint**: `ORYA_API_URL` (default `http://127.0.0.1:8000`); **port**: `CHAINLIT_PORT` (default `8001`).
- **Settings UI**: pick provider/model/system-prompt overrides (`ORYA_UI_SETTINGS_PATH`).
- **Folder picker**: open a workspace from the chat via `GET /workspace/browse`.
- **Interrupt UI**: approve / deny / always buttons on permission dialogs.
- **A/B admin page**: `/admin/experiments`.

### Slash commands

Both UIs resolve commands through the server — `GET /slash/commands` feeds the autocomplete; clients send only the command text. All eight are ordinary chat turns, so tool calls still pass the normal permission policy:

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

## CLI

`orya` is the console entry point (`orya --help`):

| Command | Effect |
| --- | --- |
| `orya import --from opencode\|continue\|aider\|cline` | Ingest provider config from another agent into local YAML |
| `orya db migrate` | Apply pending Alembic migrations |
| `orya db downgrade <rev>` | Roll back to a revision (e.g. `base`) |
| `orya db current` | Print the current database revision |
| `orya auth token --user <sub> [--ttl <s>]` | Mint a Bearer JWT |
| `orya config show` | Redacted effective settings with per-field source |
| `orya config check` | Validate prod guardrails (exit 1 on violations) |
| `orya batch run --input prompts.yml --output results.jsonl` | Async batch benchmark over HTTP |
| `orya batch compare --current results.jsonl --baseline main/results.jsonl` | Diff two benchmark runs |
| `orya backup create\|list\|verify\|restore\|prune\|archive` | Backup & DR operations (see below) |

## Database & Migrations

- **Runtime**: asyncpg pool — sessions, session log, memory audit log.
- **Checkpoints**: a separate psycopg pool (`AsyncPostgresSaver`) — loop-bound singleton.
- **Schema**: `app/db/schema.sql` is canonical; Alembic orchestrates migrations (`alembic/versions/NNNN_name.py` wrap `app/db/migrations/NNNN_name.sql`).
- **All entry points** funnel through `app/db/migrate.py` (`make db-migrate`, `orya db migrate`, the compose `api` container).

> **A schema change requires THREE edits**: `schema.sql` + a new migration SQL + an Alembic wrapper. `tests/unit/test_db_schema.py` (SQL drift) and `tests/unit/test_alembic.py` (1:1 wrapper) fail otherwise.

## Deployment

### Docker Compose

Five profiles (see [Starting the full Docker stack](#starting-the-full-docker-stack)). Bare `docker compose up -d` stays postgres+redis only — locked by `tests/unit/test_docker_compose.py`. Set `COMPOSE_PROFILES` in `.env` to add the app and/or observability services.

### Dockerfile

One image, two commands: `api` → `uvicorn app.main:app` (default) and `chainlit` → `chainlit run app/ui/chainlit_app.py`. Multi-stage build on `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`; installs ripgrep and libpq5; `orya db migrate` runs before uvicorn.

### Backup & DR

`orya backup create|list|verify|restore|prune|archive` writes a checksummed archive (PostgreSQL custom dump + L0/L1 memory + session JSONL) into `ORYA_BACKUP_DIR`; `restore` requires `--force` to overwrite live data. WAL archiving / PITR uses wal-g (`backup` compose profile); Redis uses AOF + RDB on a persistent volume. Off-site archives go to S3/MinIO (`ORYA_BACKUP_S3_ENABLED`). Recovery procedures and RTO/RPO targets: [`docs/DR.md`](DR.md).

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
- [ ] Backups for `~/.orya` — `orya backup create` (see `docs/DR.md`)
- [ ] `ORYA_BACKUP_S3_ENABLED=true` + `AWS_*` credentials for off-site archive

## Testing

| Suite | Path | When |
| --- | --- | --- |
| **unit** | `tests/unit/` (~40 modules) | Always — no infra |
| **integration** | `tests/integration/` | Postgres / live providers / `rg` (conditional self-skip) |
| **e2e** | `tests/e2e/` | Always — fake-model HTTP/UI round trips |
| **smoke** | `tests/smoke/` | Always — canonical tasks with a scripted fake model |

```bash
uv run pytest                    # ~60 s; expect conditional skips
uv run pytest -x                 # fast-fail locally
make lint && make test           # the CI gate order: format → lint → test
```

## Project Structure

```
OryaAgent/
├── app/
│   ├── main.py                  # FastAPI app + `orya` CLI entry point
│   ├── api/                     # routers + middleware
│   ├── core/
│   │   ├── agent.py / graph.py  # agent runtime, LangGraph state machine
│   │   ├── prompt.py / context.py
│   │   ├── permissions.py / security.py
│   │   ├── auth/                # bearer-JWT + rate limiting
│   │   ├── llm/                 # single seam: factory, routers, YAML, adapters
│   │   ├── memory/              # MDStore, compactor, models, audit
│   │   ├── observability/       # spans, langfuse exporter, SDK bridge, PII
│   │   └── lsp/                 # language-server toolchain
│   ├── tools/                   # read, write, edit, bash, grep, glob, web, pkg…
│   ├── ui/                      # chainlit_app, sessions, settings, interrupt
│   └── db/                      # schema.sql, migrate.py, checkpoints
├── alembic/                     # versioned migration wrappers
├── deploy/                      # Dockerfiles, prometheus, clickhouse configs
├── grafana/provisioning/        # datasource + 4 dashboard JSONs
├── scripts/                     # start.sh / start.ps1 / stop.sh / stop.ps1
├── tests/                       # unit / integration / e2e / smoke
├── analytics/                   # design docs, roadmaps, ADRs
├── docs/                        # this guide, DR.md, topic notes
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
| **PROD (v6 baseline)** | 🔄 in progress | `P-00` OriaHS bootstrap · `P-01` search · `P-02` index · `P-03` chunker · `P-04` wait/delete · `P-05` reindex · `P-06` multi-tenant RLS · `P-07` A/B framework · `P-08` sandbox · `P-09` context epoch · `P-10`…`P-17` pending · `P-18` memory_search · `P-19` W3C/MCP tracing + `/learn` offline-eval · `P-27` AGENTS.md loader |
| **BETA (v7)** | 📋 designed | see `analytics/ARCHITECT7.md`, `analytics/ROADMAP7.md`, `analytics/BACKLOG7.md` |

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
