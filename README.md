# OryaAgent

[![CI](https://github.com/Reider85/OryaAgent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Reider85/OryaAgent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Reider85/OryaAgent?include_prereleases=false&sort=semver)](https://github.com/Reider85/OryaAgent/releases)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/badge/Code%20style-Ruff-000.svg)](https://docs.astral.sh/ruff/)
[![GitHub stars](https://img.shields.io/github/stars/Reider85/OryaAgent?style=social)](https://github.com/Reider85/OryaAgent/stargazers)
[![GitHub last commit](https://img.shields.io/github/last-commit/Reider85/OryaAgent)](https://github.com/Reider85/OryaAgent/commits/main)
[![GitHub commits since latest release](https://img.shields.io/github/commits-since/Reider85/OryaAgent/latest)](https://github.com/Reider85/OryaAgent/releases)
[![Codecov](https://img.shields.io/codecov/c/github/Reider85/OryaAgent)](https://codecov.io/gh/Reider85/OryaAgent)
[![GitHub commit activity](https://img.shields.io/github/commit-activity/w/Reider85/OryaAgent)](https://github.com/Reider85/OryaAgent/graphs/commit-activity)
[![GitHub repo size](https://img.shields.io/github/repo-size/Reider85/OryaAgent)](https://github.com/Reider85/OryaAgent)
[![Phase: ALPHA](https://img.shields.io/badge/Phase-ALPHA-orange.svg)](#roadmap--phases)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.104+-009688.svg)](https://fastapi.tiangolo.com/)
[![LangGraph](https://img.shields.io/badge/LangGraph-0.2+-blueviolet.svg)](https://github.com/langchain-ai/langgraph)
[![Chainlit](https://img.shields.io/badge/Chainlit-2.0+-orange.svg)](https://chainlit.io/)

**Senior Python coding agent with UI and long-term memory. FastAPI + LangGraph + Chainlit. Self-hosted, 30+ LLM providers, production-grade observability.**

> **TL;DR** — OryaAgent is a self-hosted, production-minded coding agent: a LangGraph
> state machine with six filesystem/shell tools, an interrupt-driven permission
> gate, durable long-term memory across six Markdown files, a single declarative
> LLM seam covering 30+ providers and 45+ model aliases, bearer-JWT auth, per-identity
> cost-aware routing, OTLP-grade observability (Langfuse + OryaObservability SDK +
> sampler-proxy + Prometheus + ClickHouse), Alembic migrations, and a one-command
> Docker Compose stack. MVP (`M-00…M-28` + `MVP-POLISH`) and ALPHA (`A-00…A-20`)
> are implemented.

## Why OryaAgent?

| Feature | OryaAgent | aider | continue | cline | opencode |
|---|---|---|---|---|---|
| Self-hosted, no telemetry | ✅ | ✅ | ❌ | ❌ | ❌ |
| Long-term memory (MD files) | ✅ 6 files | ❌ | ⚠️ | ❌ | ❌ |
| UI (Chainlit) | ✅ | ❌ | ✅ (VSCode) | ✅ (VSCode) | ❌ |
| Permission gate on destructive ops | ✅ | ❌ | ⚠️ | ✅ | ❌ |
| 30+ LLM providers | ✅ | ✅ | ✅ | ✅ | ✅ |
| Cost-aware routing | ✅ | ❌ | ❌ | ❌ | ❌ |
| Tiered model routing | ✅ | ❌ | ❌ | ❌ | ❌ |
| Connection pooling per provider | ✅ | ❌ | ❌ | ❌ | ❌ |

---

---

> **TL;DR** — OryaAgent is a self-hosted, production-minded coding agent: a LangGraph
> state machine with six filesystem/shell tools, an interrupt-driven permission
> gate, durable long-term memory across six Markdown files, a single declarative
> LLM seam covering 30+ providers and 45+ model aliases, bearer-JWT auth, per-identity
> cost-aware routing, OTLP-grade observability (Langfuse + OryaObservability SDK +
> sampler-proxy + Prometheus + ClickHouse), Alembic migrations, and a one-command
> Docker Compose stack. MVP (`M-00…M-28` + `MVP-POLISH`) and ALPHA (`A-00…A-20`)
> are implemented.

---

## Table of Contents

- [✨ Features](#-features)
- [🚀 Quick Start](#-quick-start)
- [🏗️ Architecture](#-architecture)
- [🤖 The Agent Loop](#-the-agent-loop)
- [🔧 Built-in Tools](#-built-in-tools)
- [🧠 Long-term Memory](#-long-term-memory)
- [🔌 LLM Provider Seam](#-llm-provider-seam)
- [🛡️ Permissions & Security](#-permissions-security)
- [📊 Observability](#-observability)
- [💰 Cost-aware Routing](#-cost-aware-routing)
- [📦 Tool-result Cache](#-tool-result-cache)
- [🌐 API Reference](#-api-reference)
- [🖥️ Chainlit UI](#-chainlit-ui)
- [💻 CLI](#-cli)
- [🗄️ Database & Migrations](#-database-migrations)
- [🐳 Deployment](#-deployment)
- [⚙️ Configuration](#-configuration)
- [📁 Project Structure](#-project-structure)
- [🧪 Testing](#-testing)
- [🗺 Roadmap & Phases](#-roadmap-phases)
- [🤝 Contributing](#-contributing)
- [📄 License](#-license)

---

## ✨ Features

### Agent core

- **LangGraph state machine** with deterministic node ordering: `agent → human → tools → assess → (agent | recover → human)`.
- **Failure-recovery loop (M-28)** — every `ToolMessage(status="error")` is triaged by the `assess` node and routed to `recover`, which asks the model for alternative plans (`recovery_max_rounds` / `recovery_variants` budgets; recover-node tokens are dropped from the streamed reply).
- **Interrupt-driven permission gate (M-13)** — destructive tool calls (`write` / `edit` / `bash` with `rm`/`mv`/`sudo`) pause via LangGraph `interrupt()` and resume with `approve | deny | always`. Batch semantics are all-or-nothing.
- **Token-efficient output (M-23)** — system prompt cache-first layout, deterministic section ordering, dynamic git/memory blocks last.
- **Streaming-first** — turns stream as SSE: `token`, `tool_start`, `tool_end`, `interrupt`, `budget`, `done`, `error`.

### Six built-in tools (locked order)

| Tool | What it does | Notable |
| --- | --- | --- |
| `read` | Read a file (path-validated, cached) | `validate_path()` before I/O |
| `write` | Atomic file writer (`mkstemp` → `fsync` → `os.replace`) | Never cached; invalidates path |
| `edit` | Atomic find-and-replace / line edit | Same atomic-write contract |
| `bash` | Shell execution (Git Bash → `cmd.exe` on Windows; skips the WSL shim) | Untrusted-output wrapped |
| `grep` | ripgrep-backed content search via shared `_rg.py` seam | Returns single JSON doc |
| `glob` | ripgrep-backed file globbing | Returns single JSON doc |

> Allowed roots for FS tools are `cwd`, `~/.orya`, and `settings.memory_dir`.

### Long-term memory (L0)

- **Six Markdown files** with per-file byte budgets and atomic appends (`O_APPEND` + `fsync` + per-file `threading.Lock`, `fcntl.flock` where available):

  | File | Budget | Purpose |
  | --- | --- | --- |
  | `PROJECT.md` | 8 192 | Project context (mission / stack) |
  | `LEARNED.md` | 4 096 | Things the agent learned |
  | `PREFERENCES.md` | 2 048 | User preferences |
  | `FACTS.md` | 2 048 | Hard facts about the codebase |
  | `DECISIONS.md` | 2 048 | Short ADR-style decisions |
  | `MEMORY_INDEX.md` | default | BETA placeholder index |

- **`/learn` endpoint (M-26)** — turn a free-form note into structured `MemoryItem` records appended to the right file.
- **Background Compactor (M-27)** — strategies partition raw blocks (headers and free text are always kept), **archive to `memory/archive/{stem}_{UTCdate}.md` first**, then `MDStore.rewrite()` under the lock. Never deletes, never rewrites without the lock.

### LLM provider seam (YAML-driven)

- **30+ providers** in `app/core/llm/providers.yaml` across four tiers:
  - **Western**: Anthropic, OpenAI, Google Gemini, xAI Grok.
  - **Chinese**: DeepSeek, Qwen, GLM/Z.AI, Xiaomi MiMo, Moonshot/Kimi, Baichuan, Minimax, StepFun, Yi, iFlyTek, SenseNova, ByteDance Doubao, Tencent Hunyuan, Baidu ERNIE.
  - **Aggregators**: OpenRouter, Together, Groq, Fireworks, SiliconFlow, NVIDIA NIM, Cerebras, SambaNova, OpenCode Zen, OpenCode Go.
  - **Local**: Ollama, LM Studio, vLLM, llama.cpp, TGI, LocalAI, Jan, GPT4All.
- **45+ model aliases** in `models.yaml` (stable names mapped to `(provider, model_id, capabilities)`).
- **Per-model capability matrix** (`capabilities.yaml`) — reasoning models without reliable tool-calling (DeepSeek-R1, `o1`, Qwen-QwQ, GLM-Zero, MiMo) are detected and fail-fast unless `require_tools=False` (plain-chat fallback).
- **`pricing.yaml`** drives per-token USD accounting; **`/llm/models/remote/{provider}`** discovers models live from the provider's `/v1/models`.
- **Importers** — `orya import --from opencode | continue | aider | cline` ingests an existing agent's provider config and writes the local YAML.
- **Single seam rule**: `langchain_anthropic` / `langchain_openai` are never imported outside `app/core/llm/`. Adding an OpenAI-compatible provider is YAML-only.

### Production-safe baseline (ALPHA `A-00…A-20`)

- **Bearer-JWT auth (A-00)** — `orya auth token --user <sub>` mints a token; `/health` stays public, every other endpoint requires `Authorization: Bearer <jwt>` when `AUTH_ENABLED=true`.
- **Rate limiting (A-01)** — Redis-backed, per-identity RPM, kill-switch `ORYA_RATE_LIMIT_ENABLED` (default off, zero-cost startup).
- **LLM tracing (A-02)** — `TracedChatModel` wraps every model and emits one `llm.call` span per invocation via the `emit_span` seam (`ORYA_LLM_TRACE_ENABLED=false` returns the raw adapter).
- **Permission audit spans (A-03)** — every `ask` / `deny` / `allow` decision is recorded as a span.
- **Health endpoints (A-04)** — `GET /health`, `GET /health/observability`, `GET /health/sampler-proxy`.
- **Session-log encryption at rest (A-05)** — `ORYA_SESSION_LOG_ENCRYPTION_ENABLED=true` + a 32-byte key.
- **JSONL span cross-link (A-06)** — `ToolMessage.metadata.span_id` ties tool calls back to their span row.
- **Cache LRU + Redis tuning (A-07)** — `ORYA_CACHE_MAX_ENTRIES`, `ORYA_CACHE_TTL_SECONDS`, `allkeys-lru` on the Redis side.
- **Smoke tests v2 (A-08)** — canonical M-18 tasks driven by a scripted fake model, always run.
- **README v2 deploy guide (A-09)** — env-var reference + README-anchor test in `tests/unit/test_readme.py`.
- **Docker Compose v2 (A-10)** — profile-driven stack (`app` = api+chainlit, `observability` = Langfuse + sampler-proxy).
- **Alembic migrations (A-11)** — `alembic/versions/NNNN_name.py` wrappers over `app/db/migrations/*.sql`; `orya db migrate | downgrade | current`.
- **Settings v2 (A-12)** — `ORYA_ENV=prod` fail-fast requires auth + rate-limit + non-wildcard CORS; `orya config show | check` prints redacted effective settings with per-field source.
- **CostAwareRouter (A-13)** — per-identity daily USD budget, **degrade at 70 %, warn at 90 %, 429 at 100 %**; emits a `budget` SSE frame; kill-switch `ORYA_COST_ROUTER_ENABLED`; fallback model `ORYA_COST_ROUTER_FALLBACK_MODEL`.
- **Cost-tracking spans (A-14)** — `cost.input_tokens` / `cost.output_tokens` / `cost.usd` attributes on every `llm.call` span; `orya_llm_cost_usd_total{model}` metric.
- **Langfuse OTLP/HTTP JSON export (A-15)** — hand-rolled exporter, auto-on when `LANGFUSE_HOST` + both keys are set, `gen_ai.*` enrichment, fail-open to `LANGFUSE_DIRECT_URL` when the sampler-proxy is unreachable.
- **OryaObservability SDK bridge (A-16)** — `agent.loop` / `tool.call` / `memory.write` custom spans, `timed_span` duration context manager, PII masking via the opt-in `agent_obs` PIIDetector (fail-closed `[REDACTED:guardrail_unavailable]` without the SDK).
- **Sampler-proxy mode (A-17)** — `cost.over_budget=true` at 90 % budget, `security.incident=true` on injection; Prometheus + ClickHouse audit sink for always-keep traces.
- **TieredModelRouter (A-18)** — tier-based model selection (`small` / `large` / `tournament`) layered over the CostAwareRouter: the tier picks the model, the budget only *lowers* it to `small` at 90 %; stages `agent.execute.tier` / `agent.execute.degraded` span attributes; `tier=` keyword on `resolve_turn_model` (the planner that emits tiers arrives in BETA).
- **PromptCacheLayout (A-19)** — provider-native prompt caching of the stable system-prompt prefix (Anthropic `cache_control: ephemeral`, OpenAI automatic, Gemini context-caching), `llm.call.cache_hit` span attribute, Redis-backed prefix-hash invalidation; kill-switch `LLM_PROMPT_CACHE_ENABLED`.
- **ConnectionPool (A-20)** — per-provider keepalive clients for the LLM seam (up to `LLM_POOL_SIZE`=4, LRU-evicted, 30 s async health-check worker): warm TCP+TLS instead of a per-turn cold-start, `tcp.pool_hit` / `tcp.connect_duration_ms` span attributes, `orya_llm_pool_*` metrics; kill-switch `CONNECTION_POOL_ENABLED=false`.

### Tooling & UX

- **Chainlit UI** on `:8001`, a pure `httpx` client of the FastAPI API — never builds or drives a graph.
- **`orya` CLI** — `import`, `db migrate|downgrade|current`, `auth token`, `config show|check`.
- **One-command start** (`scripts/start.sh` / `start.ps1`) — `uv sync` → `docker compose up -d postgres redis` → `orya db migrate` → API on `:8000` → oriahs-mcp on `:8765` (best-effort) → Chainlit on `:8001`, with health-gated waits and log files in `logs/` (plus `logs/mcp.log`); auto-starts a down Docker daemon, falls back to a free DB/Redis host port when the default is taken, and `--stack`/`-Stack` brings up the full containerized stack (app + observability) instead.
- **Ruff** lint+format gate (`make lint` / `make format`), `asyncio_mode=auto` pytest.

---

## 🚀 Quick Start

### Prerequisites

- **Python 3.11+** (3.12 is the repo venv; 3.13/3.14 supported — pin 3.12 with `uv python pin 3.12` if langchain compatibility complains).
- **Docker & Docker Compose** (for PostgreSQL 16 and Redis 8).
- **ripgrep** binary on PATH (hard dependency of `grep` / `glob` tools).
- **[uv](https://docs.astral.sh/uv/)** for dependency management.

### Setup

```bash
git clone https://github.com/Reider85/OryaAgent.git
cd OryaAgent
uv sync                                    # install deps (Python 3.12 venv)
docker compose up -d                       # postgres + redis (stateful infra only)
make dev                                   # FastAPI on :8000 (--reload, selector event loop)
make ui                                    # Chainlit UI on :8001 (separate terminal)
curl http://localhost:8000/health          # → {"status":"ok", ...}
```

Open **http://localhost:8001**, create a session, start a turn.

### One-command start

```bash
scripts/start.sh                                  # Linux / macOS / Git Bash
powershell -ExecutionPolicy Bypass -File scripts\start.ps1   # native Windows
```

### Pull pre-built image

Alternatively, you can use the pre-built Docker image from GitHub Container Registry:

```bash
docker pull ghcr.io/reider85/orya-agent:latest
docker run --rm -p 8000:8000 -p 8001:8001 ghcr.io/reider85/orya-agent:latest
```

For a specific version:
```bash
docker pull ghcr.io/reider85/orya-agent:v7.0.0
docker run --rm -p 8000:8000 -p 8001:8001 ghcr.io/reider85/orya-agent:v7.0.0
```

The script runs the full bring-up (`uv sync` → `docker compose up -d postgres redis` → `orya db migrate` → API → oriahs-mcp → Chainlit), waits on `/health` at each stage, and writes `logs/runtime.env`, `logs/api.log`, `logs/mcp.log`, `logs/ui.log` (plus `.err.log` twins). Flags: `--skip-sync`, `--reload`, `--stack`, `--no-docker-start` (PowerShell: `-SkipSync`, `-Reload`, `-Stack`, `-NoDockerStart`).

- **Auto-start Docker** — if the daemon is down, the script launches Docker Desktop (Windows/macOS) or `systemctl start docker` (Linux) and waits up to 120 s; disable with `--no-docker-start`.
- **DB/Redis port fallback** — a busy `POSTGRES_PORT`/`REDIS_PORT` that is *not* explicitly configured picks a free port from `+3` and records it in `logs/runtime.env`; an explicitly configured busy port fails fast with the owning process named.
- **`--stack`** (`-Stack`) — full containerized stack instead of local processes: `docker compose --profile app --profile observability up -d --build` (degrades to the `app` profile when `../OryaObservability` is absent), then health-waits API/UI strictly and Langfuse best-effort. `uv sync`, migrations and PID files are skipped — the `api` container runs `orya db migrate` itself.

Stop with `scripts/stop.sh` / `stop.ps1`: kills local API/UI/oriahs-mcp by PID tree (`logs/api.pid`, `logs/ui.pid`, `logs/mcp.pid`), then `docker compose --profile app --profile observability down` (the **whole** stack — postgres/redis + api/chainlit + langfuse/observability, volume kept; parity with `make stack-down`), sweeps leftover port listeners, and removes stale `start.*.lock` files. `--skip-docker` (`-SkipDocker`) leaves containers alone.

### Make targets

| Target | Effect |
| --- | --- |
| `make dev` | `uv run uvicorn app.main:app --reload --port 8000 --loop app.core.loop_factory:selector_loop_factory` |
| `make ui` | `uv run chainlit run app/ui/chainlit_app.py --port 8001` |
| `make test` | `uv run pytest` (~60 s; many conditional skips without infra) |
| `make lint` | `ruff check .` + `ruff format --check .` |
| `make format` | `ruff format .` |
| `make db-up` / `db-down` | postgres container |
| `make db-migrate` | `python -m app.db.migrate` (Alembic `upgrade head`) |
| `make db-downgrade REV=base` | roll back to a revision |
| `make db-current` | print current revision |
| `make redis-up` / `redis-down` | redis container |
| `make stack-up` / `stack-down` | full compose stack (postgres + redis + app + observability) |
| `make stack-infra` | infrastructure only (postgres + redis) |
| `make stack-app` | application only (requires infrastructure) |
| `make stack-obs` | observability only (requires infrastructure + app) |
| `make stack-full` | alias for `make stack-up` |
| `make stack-lsp` | optional `lsp-full` language-server sidecar (P-32) |

### Stack Management

OryaAgent provides flexible stack management through Docker Compose profiles:

- **`make stack-up` / `make stack-down`**: Full stack with all services (recommended for development)
- **`make stack-infra`**: Infrastructure only (PostgreSQL + Redis) - useful for database-only work
- **`make stack-app`**: Application services (API + Chainlit + MCP) - requires infrastructure
- **`make stack-obs`**: Observability stack (Langfuse + ClickHouse + Prometheus) - requires infrastructure + app

The stack commands use Docker Compose profiles to ensure symmetric startup and shutdown behavior.

---

## 🏗️ Architecture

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
   │             exporter · OryaObs SDK · projection worker ·      │
   │             compaction worker                                 │
   │                                                               │
   │   routers: llm · sessions · learn · memory · metrics ·        │
   │             workspace · health                                │
   │   middleware: auth · rate-limit · CORS · X-Request-ID         │
   └───────────────┬──────────────────────────┬────────────────────┘
                   │                          │
                   ▼                          ▼
   ┌───────────────────────────┐   ┌──────────────────────────────┐
   │   LangGraph build_graph    │   │   LLM seam (app/core/llm)     │
   │   app/core/graph.py        │   │   factory.get_llm()           │
   │                            │   │   TracedChatModel (A-02)      │
   │  agent → human → tools →   │   │   cost_router.resolve_* (A-13)│
   │  assess → (agent|recover)  │   │                               │
   │                            │   │   YAML: providers / models /  │
   │  injected: system_prompt_  │   │   capabilities / pricing      │
   │  fn · trim_fn · policy     │   └───────────────┬──────────────┘
   └─────┬───────────────┬──────┘                   │
         │               │                          ▼
         ▼               ▼              ┌────────────────────────┐
  ┌─────────────┐  ┌──────────────┐    │  Observability seam     │
  │   Tools     │  │ Permissions  │    │  app/core/observability │
  │ read/write/ │  │  Permission  │    │  spans → emit_span      │
  │ edit/bash/  │  │   Policy     │    │  langfuse exporter      │
  │ grep/glob   │  │  deny→allow→ │    │  sdk (OryaObs bridge)   │
  │             │  │  allowlist→  │    │  pii (PIIDetector)      │
  │ _validators │  │  mode        │    └────────────────────────┘
  │ _rg seam    │  │  interrupt() │
  │ cache hook  │  │  resume()    │
  └──────┬──────┘  └──────────────┘
         │
         ▼
   ┌─────────────────────────────────────────────────────────────┐
   │  Long-term memory (app/core/memory)                          │
   │  MDStore: 6 MD files (PROJECT/LEARNED/PREFERENCES/FACTS/     │
   │           DECISIONS/MEMORY_INDEX) + memory/archive/          │
   │  Compactor (M-27): archive → MDStore.rewrite under lock      │
   │  /learn (M-26): MemoryItem.create() → MDStore.append()       │
   └─────────────────────────────────────────────────────────────┘

   ┌──────────────────────────────────────────────────────────────┐
   │  Persistence                                                  │
   │  asyncpg pool (sessions) · psycopg pool (LangGraph            │
   │  checkpoints) · Redis (cache + rate-limit + cost-store) ·     │
   │  Alembic migrations (app/db/migrations/*.sql)                 │
   └──────────────────────────────────────────────────────────────┘
```

**Dependency direction matters (enforced by tests)**:

- `app/main.py` — FastAPI app + `orya` CLI.
- `app/core/llm/` — the **only** place `langchain_anthropic` / `langchain_openai` may be imported.
- `app/core/graph.py` — `build_graph(tools, model, checkpointer, policy, *, system_prompt_fn, trim_fn)`; **must not import `prompt.py` / `context.py`** (they are injected callables — cacheable-prefix ordering depends on it).
- `app/core/tools.py` — `get_tools()` returns exactly `[read, write, edit, bash, grep, glob]` in that order; the graph, prompt builder and tests assert this.
- `app/core/permissions.py` — precedence `deny → session allowlist → allowlist → mode`; fail-closed.
- `app/core/memory/` — `MDStore` is the only entry point for the six MD files.
- `app/db/` — only `migrate.py` + `alembic/` may import SQLAlchemy/Alembic; app code stays asyncpg-only.

---

## 🤖 The Agent Loop

`app/core/graph.py :: build_graph(...)` assembles a LangGraph state machine with five nodes:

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

- **`agent`** — invokes the model (selected by the CostAwareRouter between turns). Streams tokens back to the SSE channel.
- **`human`** — consumes `PermissionPolicy.check()`; turns `ask` decisions into `interrupt()` pauses. The UI answers with `resume_command("approve" | "deny" | "always")` (the last whitelists the tool for the session).
- **`tools`** — runs the batch. A cache hit returns `ToolMessage(metadata={"from_cache": True})`.
- **`assess`** (M-28) — triages `ToolMessage(status="error")` results. Success → back to `agent`. Error → `recover`.
- **`recover`** (M-28) — asks the model for alternative plans (`recovery_max_rounds`, `recovery_variants` from settings). Recover-node tokens are **dropped from the streamed reply** so the user only sees the final answer.

**Batch semantics** — if any call in one AI message is refused (by a rule or by the user), the whole batch is refused. Providers require exactly one `ToolMessage` per tool-call id; partial execution would desync the conversation history.

---

## 🔧 Built-in Tools

All tools live in `app/tools/`, are async, take `Annotated[str, "..."]` params, raise `ToolException` on failure, and shell out to ripgrep through the shared `app/tools/_rg.py` seam.

| # | Tool | Source | Mode | Cached | Notes |
| --- | --- | --- | --- | --- | --- |
| 1 | `read` | `app/tools/read.py` | read-only | yes | `validate_path()` before I/O |
| 2 | `write` | `app/tools/write.py` | destructive | never | `mkstemp` (same dir) → `fsync` → `os.replace`; calls `invalidate_cache_for_path()` |
| 3 | `edit` | `app/tools/edit.py` | destructive | never | atomic find-and-replace / line edit |
| 4 | `bash` | `app/tools/bash.py` | destructive | never | prefers Git Bash, skips the WSL `System32\bash.exe` shim, falls back to `cmd.exe` |
| 5 | `grep` | `app/tools/grep.py` | read-only | yes | ripgrep-backed content search; single JSON doc result |
| 6 | `glob` | `app/tools/glob.py` | read-only | yes | ripgrep-backed file globbing; single JSON doc result |

**Untrusted-output handling** — every user-visible file/shell output goes through `wrap_untrusted()` / `detect_injection()` in `app/core/security.py`. `bash`, `grep`, and `glob` return a single JSON document.

**Adding a tool = 5 steps** (enforced by `tests/integration/test_tools_integration.py`):

1. `app/tools/<name>.py`
2. re-export from `app/tools/__init__.py`
3. add to `get_tools()` (preserve the locked order)
4. add `EXPECTED_NAMES` / `EXPECTED_REQUIRED_ARGS` to the integration test
5. unit tests; if read-only, add to the permission allowlist

---

## 🧠 Long-term Memory

The L0 memory layer is a **Markdown-first**, durable, append-only store with background compaction.

### The six files (`app/core/memory/md_store.py`)

| File | Budget (bytes) | Append type | Used by |
| --- | --- | --- | --- |
| `PROJECT.md` | 8 192 | manual / agent-edited | `project_context_block()` in the prompt |
| `LEARNED.md` | 4 096 | `MemoryItem` (`learned`) | prompt + `/learn` |
| `PREFERENCES.md` | 2 048 | `MemoryItem` (`preference`) | prompt + `/learn` |
| `FACTS.md` | 2 048 | `MemoryItem` (`fact`) | prompt + `/learn` |
| `DECISIONS.md` | 2 048 | `MemoryItem` (`decision`) | prompt + `/learn` |
| `MEMORY_INDEX.md` | default | BETA placeholder | reserved for v7 |

### The seam

- **`MDStore`** — `append(file, content)` / `read(file)` / `read_all()` / `mtime(file)` / `stats()` / `compact_if_needed(file)` / `rewrite(file, transform)`.
- **Atomic appends** — one `os.write` into `O_APPEND` + `fsync`, under a per-file `threading.Lock`; `fcntl.flock` where available (POSIX). On Windows: `O_BINARY` + atomic append.
- **Rewrites (Compactor)** — locked read-modify-write ending in `tmp` + `fsync` + `os.replace`. A concurrent `append` can neither interleave nor be lost.
- **`record_memory_op()`** — best-effort `memory_audit_log` row (JSONL fallback if Postgres is down).
- **`get_md_store(memory_dir=...)`** — cached entry point. **Never** open the MD files directly.

### `/learn` (M-26)

`POST /learn` or `POST /sessions/{id}/learn` — turn a free-form note into one or more structured `MemoryItem` records and append them to the right file. Explicit user commands (`/learn`, `/memory/*`) **never** interrupt the permission flow.

### Background Compactor (M-27)

`compaction_worker(interval)` runs on the FastAPI lifespan (`ORYA_MEMORY_COMPACT_INTERVAL_SECONDS`, `0` disables it). A failed pass never kills the loop. Strategy:

1. Partition **raw blocks** (headers and free text are always kept).
2. **Append** the candidates to `memory/archive/{stem}_{UTCdate}.md` first.
3. **`MDStore.rewrite(file, transform)`** under the lock.

> Never hand-roll a rewrite — always archive first, then `MDStore.rewrite`.

### `/memory*` endpoints (M-25 / M-27)

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/memory` | All six files' contents |
| `GET` | `/sessions/{id}/memory` | Same, scoped |
| `GET` | `/memory/stats` | Per-file size, mtime, % of budget |
| `GET` | `/sessions/{id}/memory/stats` | Same, scoped |
| `POST` | `/memory/compact` | Force a compaction pass |
| `POST` | `/sessions/{id}/memory/compact` | Same, scoped |

---

## 🔌 LLM Provider Seam

`app/core/llm/factory.py :: get_llm(provider, model)` is the **single** place a chat model is constructed. Everything else is declarative YAML:

| File | Purpose |
| --- | --- |
| `providers.yaml` | One entry per provider: `adapter` (`anthropic` / `openai` / `google_genai` / `openai_compat`), `base_url`, `env_var`, `default_model`, `tier`, optional `extra_headers`, `health_path`. |
| `models.yaml` | 45+ aliases mapped to `(provider, model_id, context_window, supports_tools, supports_streaming, suggests)`. |
| `capabilities.yaml` | Per-provider → `model_id` capability matrix (`supports_tools` / `supports_streaming` / `supports_system_prompt` / `context_window`). Reasoning models without reliable tool-calling get `supports_tools: false` and a `suggests:` replacement. |
| `pricing.yaml` | Per-model per-token USD pricing; consumed by `cost_tracker.price_usd()`. |

### Four provider tiers (30+ entries)

| Tier | Providers |
| --- | --- |
| **Western** | Anthropic · OpenAI · Google Gemini · xAI Grok |
| **Chinese** | DeepSeek · Qwen · GLM / Z.AI · Xiaomi MiMo · Moonshot / Kimi · Baichuan · Minimax · StepFun · Yi · iFlyTek · SenseNova · ByteDance Doubao · Tencent Hunyuan · Baidu ERNIE |
| **Aggregator** | OpenRouter · Together · Groq · Fireworks · SiliconFlow · NVIDIA NIM · Cerebras · SambaNova · OpenCode Zen · OpenCode Go |
| **Local** | Ollama · LM Studio · vLLM · llama.cpp · TGI · LocalAI · Jan · GPT4All |

### Adapters (`app/core/llm/adapters/`)

- `anthropic.py` — `langchain_anthropic` (native).
- `gemini.py` — `langchain_google_genai` (native).
- `openai_compat.py` — `ChatOpenAI(base_url=...)` for everything else.
- `local.py` — local-server discovery + dummy API keys.

### Tracing wrapper (A-02)

`TracedChatModel` wraps every model and emits **one `llm.call` span per invocation** via the `emit_span` seam (buffered through `get_span_buffer()`). `ORYA_LLM_TRACE_ENABLED=false` returns the raw adapter. Since A-14 the same wrapper stamps `cost.input_tokens` / `cost.output_tokens` / `cost.usd` on every span and accumulates `orya_llm_cost_usd_total{model}` (identity-independent — emitted even with the router kill-switch off).

### Cost-aware router (A-13)

`app/core/llm/cost_router.py :: resolve_turn_model(identity, requested_alias)` runs **between turns only**. Per-identity daily USD counters live in `app/core/cost_tracker.py` (contextvar identity, Redis-or-memory seam). Thresholds:

| Budget % | Action |
| --- | --- |
| `< 70 %` | requested model |
| `70 – 90 %` | degrade to `ORYA_COST_ROUTER_FALLBACK_MODEL` |
| `90 – 100 %` | degrade + `budget` SSE warning frame |
| `≥ 100 %` | `429` (budget exhausted) |

Kill-switch: `ORYA_COST_ROUTER_ENABLED=false`. `ModelSelection.as_dict()` feeds the `budget` SSE frame and the session payload.

### Importers

```bash
orya import --from opencode      # opencode.json → providers.yaml + models.yaml
orya import --from continue      # ~/.continue/config.json
orya import --from aider         # .aider.conf.yml
orya import --from cline          # VS Code Cline settings
```

Each importer prints found providers, the chosen default, and any missing env vars you need to set to activate the providers.

### LLM HTTP API

| Method | Path | Effect |
| --- | --- | --- |
| `GET` | `/providers` | All providers from `providers.yaml` |
| `GET` | `/models` | All aliases from `models.yaml` |
| `GET` | `/models/remote/{provider}` | Live `GET /v1/models` from the provider |
| `GET` | `/health/{provider}` | Probe `health_path` for the provider |

---

## 🛡️ Permissions & Security

### Permission policy (M-13)

`app/core/permissions.py :: PermissionPolicy` — the decision layer between the agent loop and tool execution. Decision tree:

```
ToolCall → deny-list          → DENY   (always, wins over everything)
         → session allowlist  → ALLOW  ("always" answer this session)
         → allow-list         → ALLOW  (bypasses the mode)
         → mode               → strict:     ask on write/edit/bash
                               permissive:  ask on bash with rm/mv/sudo
                               otherwise    ALLOW
```

- **Modes**: `strict` (default), `permissive`, `auto` (sandbox-only — P-08). Override per-user via `~/.orya/permissions.yml` (`ORYA_PERMISSIONS_PATH`).
- **Fail-closed**: no checkpointer ⇒ `ask` = `deny`; unknown resume answer = `deny`; a mixed approve/refuse batch is wholly refused.
- **Explicit user commands** (`/learn`, `/memory/*`) never interrupt — the user asked for them on purpose.
- **Batch semantics**: all-or-nothing (one `ToolMessage` per tool-call id).

### Auth (A-00)

- **Bearer-JWT middleware** (`app/core/auth/`). `/health` and `ORYA_AUTH_PUBLIC_PATHS` stay public; everything else requires `Authorization: Bearer <jwt>` when `AUTH_ENABLED=true`.
- **`orya auth token --user <sub> [--ttl <s>]`** mints a JWT (HS256 by default, `AUTH_ALGORITHM`, `AUTH_SECRET_KEY`, `AUTH_TOKEN_TTL_S`).
- **`ORYA_ENV=prod` fail-fast** requires `AUTH_ENABLED=true` (validator in `Settings`).

```bash
# server-side
AUTH_ENABLED=true AUTH_SECRET_KEY=$(openssl rand -hex 32)

# mint a token — raw JWT to stdout
orya auth token --user alice --ttl 3600

# use it
curl -H "Authorization: Bearer $TOKEN" http://localhost:8000/sessions

# without it → 401
```

### Rate limiting (A-01)

Redis-backed, per-identity RPM + a separate `learn` RPM. Kill-switch `ORYA_RATE_LIMIT_ENABLED` (default off — zero-cost startup). `ORYA_ENV=prod` requires it on.

### Tenant isolation (P-06)

`ORYA_RLS_ENABLED=true` enables row-level security on all seven app tables (`tenant_id` + fail-closed `app.current_tenant` policy, applied per pooled connection with `SET LOCAL`). Requests send `X-Tenant-ID: <uuid>`; a missing header uses the default tenant `00000000-0000-0000-0000-000000000001`, an invalid UUID gets 400. Rate-limit buckets, daily budgets and allowed model aliases are tenant-scoped; per-tenant overrides come from `ORYA_TENANT_POLICIES` (JSON) or the `tenants:` block in `~/.orya/config.yaml`. Migration `0004_multi_tenant_rls` backfills existing rows with the default tenant. LangGraph checkpoint tables (separate psycopg pool) and process-local L0 memory are **not** covered by RLS.

```bash
curl -H "X-Tenant-ID: 11111111-1111-1111-1111-111111111111" \
     -H "Authorization: Bearer $TOKEN" http://localhost:8000/sessions
```

### Untrusted-output & injection detection

`app/core/security.py`:

- **`wrap_untrusted(text)`** — wraps file/shell output for the model.
- **`detect_injection(text)`** — flags prompt-injection attempts; on hit, A-17 stamps `security.incident=true` on the span (always-keep in the sampler-proxy).
- **`validate_path(path)`** (`app/tools/_validators.py`) — every FS tool calls this before any I/O. Allowed roots: `cwd`, `~/.orya`, `settings.memory_dir`.

### Session-log encryption at rest (A-05)

`ORYA_SESSION_LOG_ENCRYPTION_ENABLED=true` + `ORYA_SESSION_LOG_ENCRYPTION_KEY` (32 bytes). Migrated via `app/db/migrations/0002_session_log_encryption.sql`. The background projection worker polls every `ORYA_SESSION_LOG_PROJECTION_INTERVAL_S` seconds (default `30`; `0` disables it — tests pin `0`).

### Path & workspace safety

`app/core/workspace.py` + `app/api/workspace.py :: GET /workspace/browse` — the folder picker the UI uses to open a project from the chat.

---

## 📊 Observability

A layered span pipeline on the `emit_span` seam (`app/core/observability/spans.py`):

```
TracedChatModel ─┐
PermissionPolicy ─┤── emit_span() ── buffer ──► Langfuse exporter (A-15)
MDStore          ─┤                              (OTLP/HTTP JSON, gen_ai.*)
agent_obs bridge ─┘                                      │
                                                         ▼
                                              sampler-proxy (A-17)
                                              cost.over_budget, security.incident
                                                         │
                              ┌──────────────────────────┤
                              ▼                          ▼
                      Langfuse v3 (ClickHouse)    Prometheus + ClickHouse audit
```

### Spans emitted

| Span | Source | Key attributes |
| --- | --- | --- |
| `llm.call` | `TracedChatModel` (A-02) | `gen_ai.*`, `cost.input_tokens`, `cost.output_tokens`, `cost.usd` (A-14) |
| `agent.loop` | OryaObs SDK bridge (A-16) | turn id, model alias |
| `tool.call` | OryaObs SDK bridge (A-16) | tool name, args (PII-masked), `from_cache` |
| `memory.write` | OryaObs SDK bridge (A-16) | file, bytes (PII-masked) |
| `permission.audit` | A-03 | tool, decision (`allow`/`ask`/`deny`), reason |
| `recovery.*` | M-28 | round, variants tried |

### PII masking (A-16)

Opt-in via the sibling `OryaObservability` SDK (`uv pip install -e ../OryaObservability`). When the SDK's `agent_obs.eval.PIIDetector` is available, span content is masked; **fail-closed** to `[REDACTED:guardrail_unavailable]` without it. Kill-switches: `ORYA_AGENT_OBS_ENABLED`, `ORYA_AGENT_OBS_GUARDRAIL_ENABLED`.

### Langfuse OTLP/HTTP JSON export (A-15)

`app/core/observability/langfuse.py` — a hand-rolled exporter (no `langfuse` SDK dep). Auto-on when `LANGFUSE_HOST` + `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY` are set. `_finalize` → `export_span`: span batches are POSTed to `{LANGFUSE_HOST}/api/public/otel/v1/traces` with Basic auth. Fail-open to `LANGFUSE_DIRECT_URL` when the sampler-proxy is unreachable. `ORYA_LANGFUSE_EXPORT_ENABLED=false` forces off.

### Sampler-proxy mode (A-17)

A sidecar container (built from the sibling `../OryaObservability`) that fronts Langfuse and decides which traces to keep:

- `cost.over_budget=true` at 90 % budget ⇒ always keep.
- `security.incident=true` on injection ⇒ always keep.
- Audit sink: `observability.audit_events_hot` in ClickHouse (`deploy/clickhouse/01_audit_events_hot.sql`).
- `GET /sampler/status` and `GET /metrics` (Prometheus scrape).

### Health endpoints (A-04)

| Method | Path | Returns |
| --- | --- | --- |
| `GET` | `/health` | `{"status":"ok","message":"OryaAgent API is running"}` (+ component probes) |
| `GET` | `/health/observability` | Langfuse exporter + OryaObs SDK + sampler-proxy status |
| `GET` | `/health/sampler-proxy` | `GET /sampler/status` proxied |

### Metrics (A-14 / A-17 / P-15)

`GET /metrics` exposes:

- `orya_llm_cost_usd_total{model}` — cumulative spend per model.
- `orya_cost_aware_switch_total` — router degrade/warn/refuse counts.
- `orya_langfuse_export_*` — exporter queue / drop / success.
- `orya_agent_obs_*` — SDK bridge availability.
- `orya_tool_cache_*` — hits / misses / evictions.
- `orya_agent_spans_total{span_type,status}` — finished spans: throughput and error rate.
- `orya_agent_span_duration_ms_avg/max{span_type}` — average/max span latency.
- `orya_predictive_planner_accuracy` / `orya_predictive_planner_miss_total` — P-22 prediction quality.
- `orya_dfc_heat_hit_rate` — warmed Heat Cache hit rate (P-22).
- `orya_best_of_n_total{verdict}` / `orya_best_of_n_tie_break_total` — P-26 low-budget fan-out outcomes and deterministic ties.

`GET /tools/cache-stats` — per-tool cache stats (M-21).

### Grafana dashboards (P-15)

The `observability` profile starts Grafana on `${GRAFANA_PORT:-3001}` (default login `admin`/`admin` — override via `GRAFANA_ADMIN_USER`/`GRAFANA_ADMIN_PASSWORD`). Datasources and dashboards are **file-provisioned only** from `grafana/provisioning/` — no manual import:

- `orya-throughput` — LLM/tool/agent span rates, cache lookups, A/B assignments.
- `orya-latency` — average/max span duration, shadow-traffic duration.
- `orya-cost` — USD/s and cumulative spend per model, budget switches, A/B spend.
- `orya-errors` — error spans, Langfuse export drops, injection warnings, backup failures, shadow degradations.

Prometheus scrapes both `sampler-proxy:9095` and the API's `api:8000/metrics` (`deploy/prometheus/prometheus.yml`).

---

## 💰 Cost-aware Routing

Per-identity daily USD budget with three thresholds and a kill-switch. Lives entirely in `app/core/cost_tracker.py` (counters + `price_usd()`) and `app/core/llm/cost_router.py` (selection logic — between turns only).

```
   turn requested ──► resolve_turn_model(identity, alias)
                          │
                          ▼
            ┌─────────────────────────────┐
            │ spend_usd_today(identity)    │
            └────────────┬────────────────┘
                         │
   < 70 %  ─────────────┼──────────────► requested alias
   70–90 % ─────────────┼──────────────► fallback alias  (silent)
   90–100% ─────────────┼──────────────► fallback + budget SSE warning
   ≥ 100 % ─────────────┼──────────────► 429 Budget Exhausted
```

| Setting | Default | Effect |
| --- | --- | --- |
| `ORYA_COST_ROUTER_ENABLED` | `false` | Kill-switch |
| `ORYA_COST_BUDGET_DEFAULT_USD` | — | Per-identity daily budget |
| `ORYA_COST_ROUTER_FALLBACK_MODEL` | — | Degrade target (e.g. `glm-4.5-flash`) |
| `ORYA_COST_BACKEND` | `auto` | `auto` / `memory` / `redis` |

`budget` SSE frame shape: `ModelSelection.as_dict()` → `{"type":"budget","spend_usd":...,"budget_usd":...,"model":...,"degraded":bool}` (tiered selections add `"tier"`).

### Tiered model router (A-18)

`app/core/llm/tiered_router.py` adds **complexity routing** on top of the budget router (composition, not replacement): the caller's `tier` decides the model — `small` → `claude-haiku-3.5`, `large` → `claude-sonnet-3.5` (default) — independently of the budget; at `budget_ratio ≥ 90 %` the tier is *lowered* to `small` (never raised) and at ≥ 100 % the turn still answers `429`. `tier=tournament` degrades to `large` in ALPHA (TournamentExecutor is PROD). Every selection stages `agent.execute.tier` / `agent.execute.degraded` (plus `cost.over_budget` at ≥ 90 %) on the `agent.loop` span **before** the model is returned. Entry point: `resolve_turn_model(..., tier=...)` — `tier=None`, the only mode until the BETA planner, is the untouched v6 path. Config precedence: `ORYA_TIERED_ROUTER_*_MODEL` env > `tiered_router.models.*` in `~/.orya/config.yaml` > defaults (aliases must exist in `models.yaml`).

---

## 📦 Tool-result Cache

Read-only tools (`read`, `grep`, `glob`) may use `get_cache()`; `write`, `edit`, `bash` **never** cache and always call `invalidate_cache_for_path()` (M-21).

| Setting | Default | Effect |
| --- | --- | --- |
| `ORYA_CACHE_BACKEND` | `auto` | `auto` (probe Redis, fall back to in-memory) / `memory` / `redis` |
| `ORYA_CACHE_MAX_ENTRIES` | — | In-memory LRU cap (A-07) |
| `ORYA_CACHE_TTL_SECONDS` | — | Per-entry TTL |

A cache hit through the ToolNode returns `ToolMessage(metadata={"from_cache": True})` via `from_cache_result()` in `app/core/cache.py`. Redis is configured `maxmemory-policy allkeys-lru`.

---

## 🌐 API Reference

All routers are mounted under `/` (sessions router is `/sessions`). Health is always public; everything else requires the Bearer header when `AUTH_ENABLED=true`.

### Sessions (M-20 / M-24)

| Method | Path | Effect |
| --- | --- | --- |
| `POST` | `/sessions` | Create a session (provider, model, system-prompt overrides, workspace) |
| `GET` | `/sessions` | List sessions |
| `GET` | `/sessions/{id}` | Session metadata + state |
| `POST` | `/sessions/{id}/messages?stream=true` | Send a turn → SSE stream (`token` / `tool_start` / `tool_end` / `interrupt` / `budget` / `done` / `error`) |
| `POST` | `/sessions/{id}/resume?stream=true` | Answer an `interrupt` with `approve` / `deny` / `always` → SSE stream |
| `PATCH` | `/sessions/{id}` | Update session metadata |
| `DELETE` | `/sessions/{id}` | Delete session |

### LLM endpoints

| Method | Path |
| --- | --- |
| `GET` | `/providers` |
| `GET` | `/models` |
| `GET` | `/models/remote/{provider}` |
| `GET` | `/health/{provider}` |

### Memory & Learn

| Method | Path |
| --- | --- |
| `GET` | `/memory` · `/sessions/{id}/memory` |
| `GET` | `/memory/stats` · `/sessions/{id}/memory/stats` |
| `POST` | `/memory/compact` · `/sessions/{id}/memory/compact` |
| `POST` | `/learn` · `/sessions/{id}/learn` |

### Observability & workspace

| Method | Path |
| --- | --- |
| `GET` | `/health` · `/health/observability` · `/health/sampler-proxy` |
| `GET` | `/metrics` |
| `GET` | `/tools/cache-stats` |
| `GET` | `/workspace/browse` |

### SSE frame contract (M-24)

```
event: token
data: {"text": "import "}

event: tool_start
data: {"name": "bash", "args": {"command": "pytest -q"}, "span_id": "..."}

event: tool_end
data: {"name": "bash", "from_cache": false, "span_id": "..."}

event: interrupt
data: {"calls": [{"name": "edit", "args": {...}}], "message": "Approve edit?"}

event: budget
data: {"spend_usd": 0.42, "budget_usd": 1.0, "model": "glm-4.5-flash", "degraded": true}

event: done
data: {"turn_id": "...", "tokens_in": 1234, "tokens_out": 567, "cost_usd": 0.012}

event: error
data: {"message": "...", "code": "..."}
```

---

## 🖥️ Chainlit UI

`app/ui/chainlit_app.py` is a **pure `httpx` client** of the FastAPI API since M-24 — it never builds or drives a graph.

- **Endpoint**: `ORYA_API_URL` (default `http://127.0.0.1:8000`).
- **Sessions**: `POST /sessions`, turns via `POST /sessions/{id}/messages?stream=true`, interrupts via `/resume?stream=true`.
- **Port**: `ORYA_CHAINLIT_PORT` / `CHAINLIT_PORT` (default `8001`).
- **Settings UI**: `ORYA_UI_SETTINGS_PATH` — pick provider/model/system-prompt overrides.
- **Folder picker**: opens a workspace from the chat via `GET /workspace/browse`.
- **Interrupt UI**: `app/ui/interrupt.py` — approve / deny / always buttons.

Start it with `make ui` (separate terminal from `make dev`) or as part of `scripts/start.sh`.

### Slash commands (P-38)

Both UIs resolve commands through the server — `GET /slash/commands` feeds the Chainlit settings list and the Next.js autocomplete menu; clients send only the command text (`command` on turn/resume), never prompt text. All eight are ordinary chat turns, so tool calls still pass the normal `PermissionPolicy`.

| Command | Effect |
| --- | --- |
| `/review [path\|diff]` | Findings with severity, missing tests and security issues |
| `/explain [path\|symbol]` | Structured explanation via `read` + LSP |
| `/audit` | `pkg audit` dependency vulnerability report |
| `/plan [task]` | Plan only (`tier=small`, first hop `tool_choice=none`) |
| `/compare [a b]` | File/ref comparison via `git diff` |
| `/check [focus]` | Diagnostics + focused test run |
| `/history [n]` | Commit summary via `git log` |
| `/component [name]` | Scaffold via the existing `write` tool (permission-gated) |

The Next.js client streams turns from `POST /sessions/{id}/messages?stream=true` (`NEXT_PUBLIC_API_URL`, default `http://localhost:8000`); in production add the UI origin to `ORYA_CORS_ORIGINS`.

---

## 💻 CLI

`orya` is the console entry point (`pyproject.toml :: [project.scripts] orya = "app.main:main"`).

```bash
orya --help
```

| Command | Effect |
| --- | --- |
| `orya import --from opencode\|continue\|aider\|cline` | Ingest provider config from another agent into local YAML |
| `orya db migrate` | Apply pending Alembic migrations (A-11) |
| `orya db downgrade <rev>` | Roll back to a revision (e.g. `base`) |
| `orya db current` | Print the current database revision |
| `orya auth token --user <sub> [--ttl <s>]` | Mint a Bearer JWT (A-00) |
| `orya config show` | Print redacted effective settings with per-field source (A-12) |
| `orya config check` | Validate `ORYA_ENV=prod` guardrails (exit 1 on violations) |
| `orya batch run --input prompts.yml --output results.jsonl` | Start the async batch benchmark over HTTP and poll until results are written (P-20) |
| `orya batch compare --current results.jsonl --baseline main/results.jsonl` | Diff two benchmark runs by status, latency and cost (P-20) |

`orya config check` runs **before** logging setup, so a prod-guard violation is reported as a readable message, not a traceback.

---

## 🗄️ Database & Migrations

- **Runtime**: asyncpg pool (`app/db/__init__.py`) — sessions, session-log, memory audit log.
- **Checkpoints**: a **separate psycopg pool** (`app/db/checkpoints.py`, `AsyncPostgresSaver.setup()`) — loop-bound singleton, dropped without close on loop change. Checkpoint tables are **not** in `schema.sql` and **not** in Alembic.
- **Schema**: `app/db/schema.sql` is canonical.
- **Migrations (A-11)**: Alembic-orchestrated. `alembic/versions/NNNN_name.py` reads the matching `app/db/migrations/NNNN_name.sql` on upgrade (inline DDL on downgrade); bookkeeping in `alembic_version` (legacy `schema_migrations` dropped on first run). All entry points funnel through `app/db/migrate.py`.

> **A schema change requires THREE edits**: `schema.sql` + a new `app/db/migrations/NNNN_name.sql` + an `alembic/versions/NNNN_name.py` wrapper. `tests/unit/test_db_schema.py` (SQL drift) and `tests/unit/test_alembic.py` (1:1 wrapper) fail otherwise.

Current migrations:

| Revision | File | Effect |
| --- | --- | --- |
| `0001` | `migrations/0001_init.sql` | Initial schema (sessions, session_log, memory_audit_log) |
| `0002` | `migrations/0002_session_log_encryption.sql` | Session-log encryption at rest (A-05) |

---

## 🐳 Deployment

### Docker Compose v2 (A-10)

`docker-compose.yml` ships five profiles:

| Profile | Services |
| --- | --- |
| *(default)* | `postgres` (16) · `redis` (8, `allkeys-lru`) |
| `app` | `api` (`deploy/Dockerfile`) · `chainlit` |
| `observability` | `langfuse` (4.80.0) · `langfuse-worker` · `clickhouse` (26.9) · `minio` · `prometheus` (v3.16.0) · `grafana` (12.2.0, P-15 dashboards) · `sampler-proxy` (builds from sibling `../OryaObservability`) · `db-init` · `clickhouse-obs-init` |
| `backup` | `backup-worker` (daily wal-g base backups, `deploy/Dockerfile.postgres`); postgres itself archives WAL continuously |
| `lsp-full` | `lsp-full` (P-32 optional language-server toolchain, `deploy/Dockerfile.lsp-full`; `make stack-lsp`) |

```bash
# 1. stateful infra only (default Quick Start)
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
# sampler:    http://localhost:4321/sampler/status

# 4. optional P-32 language servers (never part of the default stack)
make stack-lsp   # docker compose --profile lsp-full up -d --build
```

The `api` container runs `orya db migrate` before `uvicorn` (idempotent); both containers have health checks and `restart: unless-stopped`. Bare `docker compose up -d` stays postgres+redis only — locked by `tests/unit/test_docker_compose.py`.

### Dockerfile (`deploy/Dockerfile`)

One image, two commands:

- `api` → `uvicorn app.main:app` (default `CMD`).
- `chainlit` → `chainlit run app/ui/chainlit_app.py` (compose overrides `command`).

Multi-stage build on `ghcr.io/astral-sh/uv:python3.12-bookworm-slim`. Installs **ripgrep** (hard dep of `grep`/`glob`) and **libpq5** (for `psycopg`). `alembic.ini` + `alembic/` are copied in or `orya db migrate` fails. `postgresql-client` is installed for `pg_dump`/`pg_restore` (P-13). `deploy/Dockerfile.lsp-full` (`lsp-full` profile) adds clangd, TypeScript/pyright, CSS/HTML/JSON, bash, YAML, PHP and Ruby servers; missing Swift/Kotlin/Java toolchains simply degrade to read+grep.

### Backup & DR (P-13)

`orya backup create|list|verify|restore|prune|archive` writes a checksummed archive (PostgreSQL custom dump + L0/L1 memory + session JSONL) into `ORYA_BACKUP_DIR`. `restore` unpacks to a staging directory and requires `--force` to overwrite live data. WAL archiving/PITR uses wal-g in `deploy/Dockerfile.postgres`; Redis uses AOF + RDB on a persistent volume. Recovery procedures and RTO/RPO targets are in [`docs/DR.md`](docs/DR.md).

### Production checklist (A-09 / A-12)

- [ ] `ORYA_ENV=prod` (`orya config check` passes)
- [ ] `AUTH_ENABLED=true`, `AUTH_SECRET_KEY` set (32-byte hex)
- [ ] `ORYA_RATE_LIMIT_ENABLED=true`
- [ ] `CORS_ORIGINS` non-wildcard
- [ ] `ORYA_SESSION_LOG_ENCRYPTION_ENABLED=true`, `ORYA_SESSION_LOG_ENCRYPTION_KEY` set (32 bytes)
- [ ] `ORYA_COST_ROUTER_ENABLED=true`, `ORYA_COST_BUDGET_DEFAULT_USD`, `ORYA_COST_ROUTER_FALLBACK_MODEL`
- [ ] `LANGFUSE_HOST` + `LANGFUSE_PUBLIC_KEY` + `LANGFUSE_SECRET_KEY` set (or sampler-proxy in front)
- [ ] `ORYA_LLM_TRACE_ENABLED=true` (default)
- [ ] Postgres / Redis persistence volumes (Redis AOF + RDB since P-13)
- [x] Backups for `~/.orya` (sessions JSONL, permissions) and `ORYA_MEMORY_DIR` — `orya backup create`, see `docs/DR.md` (P-13)
- [ ] `ORYA_BACKUP_S3_ENABLED=true` + `AWS_*` credentials for off-site archive (P-13)

---

## ⚙️ Configuration

**Precedence**: env vars → `.env` (cwd) → `~/.orya/config.yaml` → defaults. YAML fallback applies to ~10 fields in `_YAML_FALLBACKS` only when env/.env don't set them; `${ENV_VAR}` substitution, unresolved keys treated as missing. `get_settings()` is a process-wide cached singleton — never bind `settings` at import time. `ORYA_CONFIG_PATH` relocates the user config.

### LLM settings

| Var | Effect |
| --- | --- |
| `ORYA_LLM_PROVIDER` / `ORYA_LLM_MODEL` | Default provider / alias |
| `ORYA_LLM_API_KEY` / `ORYA_LLM_BASE_URL` | Override key / base URL |
| `ORYA_LLM_TEMPERATURE` / `ORYA_LLM_MAX_TOKENS` | Sampling / output cap |
| `ORYA_LLM_TIMEOUT_S` / `ORYA_LLM_RETRY_ATTEMPTS` / `ORYA_LLM_RETRY_BACKOFF_SECONDS` | Timeout + retry |
| `ORYA_LLM_TRACE_ENABLED` | `TracedChatModel` on/off (A-02) |
| `ORYA_LLM_TRACE_EXPORTER` | Exporter selection |

### Cost router (A-13 / A-14)

| Var | Effect |
| --- | --- |
| `ORYA_COST_ROUTER_ENABLED` | Kill-switch |
| `ORYA_COST_BUDGET_DEFAULT_USD` | Per-identity daily budget |
| `ORYA_COST_ROUTER_FALLBACK_MODEL` | Degrade target |
| `ORYA_COST_BACKEND` | `auto` / `memory` / `redis` |

### Tiered router (A-18)

| Var | Effect |
| --- | --- |
| `ORYA_TIERED_ROUTER_SMALL_MODEL` | `tier=small` alias (default `claude-haiku-3.5`) |
| `ORYA_TIERED_ROUTER_LARGE_MODEL` | `tier=large` alias (default `claude-sonnet-3.5`) |
| `ORYA_TIERED_ROUTER_TOURNAMENT_MODEL` | `tier=tournament` alias (ALPHA degrades tournament → `large`) |

Env wins over YAML, YAML over defaults — `~/.orya/config.yaml`:

```yaml
tiered_router:
  models:
    small: ["claude-haiku-3.5"]
    large: ["claude-sonnet-3.5"]
    tournament: ["claude-sonnet-3.5", "deepseek-chat"]
```

### Prompt cache (A-19)

| Var | Effect |
| --- | --- |
| `LLM_PROMPT_CACHE_ENABLED` | Provider-native prompt caching on/off (default on) |
| `LLM_PROMPT_CACHE_TTL` | Prefix-cache TTL in seconds (default `300`) |
| `LLM_PROMPT_CACHE_MAX_SIZE` | Max cached prefixes (default `1000`) |

### Context Epoch (P-09)

The stable prefix (identity, tools, project summary, L0 memory, rules) is
cached per epoch; git status stays in a dynamic tail. Changing the prompt
version, tool/skill set or L0 files bumps the epoch and invalidates the old
prefixes. `/metrics` exposes `orya_context_epoch_total{reason}` and
`orya_prompt_cache_hit_rate`.

| Var | Effect |
| --- | --- |
| `ORYA_CONTEXT_EPOCH_ENABLED` | Epoch-scoped prompt cache kill-switch (default on; `false` = original prompt path) |
| `ORYA_CONTEXT_EPOCH_PROMPT_VERSION` | Prompt version in the epoch fingerprint (default `v1`) |

### Connection pool (A-20)

| Var | Effect |
| --- | --- |
| `CONNECTION_POOL_ENABLED` | Keepalive pool kill-switch (default on; `false` = stock per-model clients) |
| `LLM_POOL_SIZE` | Hot connections per provider — default `4`, max `16` |
| `LLM_POOL_HEALTH_INTERVAL` | Health-check period in seconds (default `30`, `0` disables the lifespan worker) |

The pool hands `get_llm()` a warm async client per provider (httpx; the
anthropic SDK gets its vendored `httpx2` fork), stamps `tcp.pool_hit` /
`tcp.connect_duration_ms` on the turn's `llm.call` spans and exposes
`orya_llm_pool_size` / `orya_llm_pool_hit_rate` /
`orya_llm_pool_unhealthy_total` on `/metrics`.

### LSP transport (P-31)

| Var | Effect |
| --- | --- |
| `LSP_REDIS_REUSE` | Cross-process LSP server reuse via Redis — FUTURE+ no-op (default `false`) |
| `LSP_MAX_SERVERS` | Max simultaneously running LSP servers; LRU eviction above the cap (default `6`, P-32) |
| `LSP_IDLE_TIMEOUT_S` | Shut down an unused server after this many seconds (`0` disables, default `600`, P-32) |
| `LSP_SERVER_CHECK_ENABLED` | Detect server binaries in PATH and degrade missing languages to read+grep (default `true`, P-32) |
| `LSP_DISABLED_LANGUAGES` | Comma-separated language keys to disable explicitly (default empty, P-32) |

P-32 adds 9 language servers (C/C++, C#, Ruby, PHP, Kotlin, Swift, Bash,
YAML, JSON) plus `lsp_format` / `lsp_organize_imports` (write, permission-gated)
and read-only `lsp_call_hierarchy`. Servers start on first request, idle ones
are reaped, and `orya_lsp_tool_total{tool,language,status}` /
`orya_lsp_server_uptime_seconds{language}` /
`orya_lsp_language_disabled{language}` are on `/metrics`. `ORYA_*` aliases are
accepted for every P-32 variable.

The LSP client speaks the real `Content-Length` JSON-RPC framing, answers
server→client requests (`workspace/applyEdit`, `workspace/configuration`,
`client/registerCapability`, `window/workDoneProgress/create`) and listens for
push `textDocument/publishDiagnostics`, so `rust-analyzer` and other pull-less
servers work. `ORYA_LSP_REDIS_REUSE` is accepted as an alias.

### Symbolic shortcut (P-21)

| Var | Effect |
| --- | --- |
| `SYMBOLIC_SHORTCUT_ENABLED` | Deterministic rename/format/imports bypass kill-switch (default `false`) |
| `SYMBOLIC_CLASSIFIER_MODEL` | `models.yaml` alias for the LLM-mini fallback classifier (default `claude-haiku-3.5`) |
| `SYMBOLIC_RENAME_MAX_FILES` | Rename touching more files than this needs human confirmation (default `100`) |

The classifier recognizes four deterministic intents via `SYMBOLIC_PATTERNS` and
runs the matching LSP tool directly in both the tri-model and the interactive
agent loop, skipping the executor LLM. `agent.symbolic_shortcut` spans carry
`tool.name` / `tool.args` / `bypass_executor`; `/metrics` exposes
`orya_symbolic_shortcut_usage` and `orya_symbolic_shortcut_fallback_total`.
Intents whose LSP tool is unavailable (e.g. a missing server binary) or whose
tester verdict fails fall back to the regular executor path; since P-32 the
`format`/`organize_imports` tools exist and pass `file_path` to the LSP seam.

### Predictive planner (P-22)

| Var | Effect |
| --- | --- |
| `PREDICTIVE_PLANNER_ENABLED` | Background planner + Heat Cache warming kill-switch (default `false`) |
| `PREDICTIVE_PLANNER_MODEL` | `models.yaml` alias for the background small model (default `qwen-3b`) |
| `PREDICTIVE_PLANNER_TICK_S` | Seconds between prediction ticks (default `1`, `0` disables) |
| `PREDICTIVE_CONFIDENCE_THRESHOLD` | Minimum confidence to warm Heat Cache (default `0.6`) |
| `PREDICTIVE_HEAT_TTL_S` | Heat Cache entry TTL in seconds (default `300`) |
| `PREDICTIVE_FALSE_POSITIVE_PENALTY` | Confidence multiplier after a MISS (default `0.8`) |
| `PREDICTIVE_DPO_INTERVAL` | Feedback pairs between in-process DPO updates (default `100`) |

The planner predicts the next prompt from the last five turns in a detached
asyncio task, prefetches LSP/UKB/memory hints into `dfc.heat` only above the
confidence threshold and collects `(predicted, actual)` pairs for DPO.
`predictive_planner.predict` spans carry `prediction.confidence` /
`prediction.expected_tier` / post-hoc `prediction.match`; `/metrics` exposes
`orya_predictive_planner_accuracy`, `orya_predictive_planner_miss_total` and
`orya_dfc_heat_hit_rate`. LoRA fine-tuning remains a future extension.

### Tournament + judge-mcp (P-23)

When the planner emits `tier=tournament`, the tri-model graph runs
`TournamentExecutor` instead of one executor: N parallel executors (each with
its own `dfc.snapshot()`) plus `judge.select_winner` from the separate
judge-mcp server. Latency is `max(N)`; an estimated cost above the budget
degrades to a single executor **before** any model starts. Judge disagreement
replans at most twice, then returns `verdict=fail`.

| Var | Effect |
| --- | --- |
| `ORYA_TOURNAMENT_ENABLED` | Kill-switch — default on; `false` restores degrade-to-large |
| `ORYA_TOURNAMENT_N` | Parallel executor count (default `3`, max `8`) |
| `ORYA_TOURNAMENT_MODELS` | Comma-separated `models.yaml` aliases (default `claude-sonnet-3.5,deepseek-chat,claude-haiku-3.5`) |
| `ORYA_TOURNAMENT_TEMPERATURES` | Comma-separated temperatures aligned with the aliases (default `0.3,0.7,1.0`) |
| `ORYA_TOURNAMENT_MAX_COST_USD` | Estimated per-turn budget (default `0.10`) |
| `ORYA_TOURNAMENT_MAX_REPLANS` | Bounded replans on disagreement (default `2`, max `2`) |
| `ORYA_TOURNAMENT_JUDGE_MODEL` | Judge alias (default `claude-sonnet-3.5`) |
| `ORYA_JUDGE_MCP_ENABLED` | Call judge over MCP (default `false` = in-process judge) |
| `ORYA_JUDGE_MCP_URL` | judge-mcp facade URL (default `http://localhost:8766`) |

Env wins over YAML, YAML over defaults — `~/.orya/config.yaml`:

```yaml
tournament:
  models: ["claude-sonnet-3.5", "deepseek-chat", "claude-haiku-3.5"]
```

`agent.tournament` spans carry `tournament.n` / `tournament.models` /
`tournament.degraded` / `winner_idx` / `judge.model` / `judge.cost`;
`judge.call` spans carry `judge.model` / `judge.cost`. `/metrics` exposes
`orya_tournament_total{verdict}`, `orya_tournament_cost_usd`,
`orya_tournament_win_rate`, `orya_tournament_replan_total` and
`orya_tournament_degraded_total`. In the `app` compose profile the
`judge-mcp` service (HTTP facade on `8766`) is started alongside `oriahs-mcp`;
bare `docker compose up -d` stays postgres+redis only.

### Best-of-N (P-26)

When `tier=tournament` but the turn budget is below the P-26 threshold, the
tri-model graph runs `BestOfNExecutor` instead of the judge-backed tournament:
N executors of the same alias at different temperatures, each with its own
`dfc.snapshot()`. The winner is picked by a deterministic criteria-token match
(no judge model) and an exact tie goes to `models[0]`. A cost estimate above
the P-26 cap degrades to one executor before launch; failed executors stay in
the result as error candidates instead of surfacing in the UI.

| Var | Effect |
| --- | --- |
| `ORYA_BEST_OF_N_ENABLED` | Kill-switch — default on; `false` keeps the full tournament |
| `ORYA_BEST_OF_N_BUDGET_THRESHOLD_USD` | Activate below this budget (default `0.05`) and cap the fan-out |
| `ORYA_BEST_OF_N_N` | Parallel executors (default `2`, max `8`) |
| `ORYA_BEST_OF_N_MODEL` | Shared `models.yaml` alias (default `claude-sonnet-3.5`) |
| `ORYA_BEST_OF_N_TEMPERATURES` | Comma-separated temperatures (default `0.3,0.7`) |

`agent.best_of_n` spans carry `best_of_n.n` / `best_of_n.models` /
`best_of_n.winner_idx` / `best_of_n.verdict` / `best_of_n.degraded` and
`agent.execute.parallel`. `/metrics` exposes `orya_best_of_n_total{verdict}`,
`orya_best_of_n_tie_break_total`, `orya_best_of_n_cost_usd` and
`orya_best_of_n_win_rate`.

### Concurrent tester (P-24)

With the kill-switch on, the executor streams v2 model events; every accumulated
candidate diff is validated by an AST-aware parser (`python` uses `ast.parse`,
other languages go through `code_chunker`/tree-sitter). A tester starts on the
first valid snapshot and checks only criteria observable without a final diff
(e.g. "endpoint exists at /health"). An early fail stops the executor within
100 ms and reuses the partial verdict; a malformed closed block aborts the
tester and restarts verification on the final diff. Snapshots are frozen and
per-run, never shared.

| Var | Effect |
| --- | --- |
| `CONCURRENT_TESTER_ENABLED` | Kill-switch — default `false` (sequential tester) |
| `CONCURRENT_TESTER_MAX_DIFF_CHARS` | Maximum characters in a partial-diff snapshot (default `8000`) |
| `CONCURRENT_TESTER_ABORT_MS` | Deadline for stopping the executor after an early fail (default `100`) |
| `CONCURRENT_TESTER_MIN_CONFIDENCE` | Minimum partial-verdict confidence for early abort (default `0.8`) |

`agent.test.concurrent` / `agent.test.early_abort` spans carry
`concurrent`, `partial_diff.sha256`, `verdict` and `is_early_fail`;
`astream_turn()` forwards the graph's v2 events plus an `on_turn_end` result.
`/metrics` exposes `orya_tri_model_early_abort_total`,
`orya_tri_model_concurrent_total` and `orya_tri_model_partial_restart_total`.

### Auth / CORS (A-00)

| Var | Effect |
| --- | --- |
| `AUTH_ENABLED` | Toggle bearer-JWT middleware |
| `AUTH_SECRET_KEY` / `AUTH_ALGORITHM` | JWT signing |
| `AUTH_TOKEN_TTL_S` | Default token lifetime |
| `AUTH_PUBLIC_PATHS` | Public paths (always includes `/health`) |
| `ORYA_TRUSTED_CLIENTS` | Trusted-IP short-circuit |
| `ORYA_CORS_ORIGINS` | Allowed origins (non-wildcard in prod) |

### Rate limit (A-01)

| Var | Effect |
| --- | --- |
| `ORYA_RATE_LIMIT_ENABLED` | Kill-switch (default off) |
| `ORYA_RATE_LIMIT_RPM` | Per-identity RPM |
| `ORYA_RATE_LIMIT_LEARN_RPM` | Separate `/learn` RPM |
| `ORYA_RATE_LIMIT_BACKEND` | `auto` / `memory` / `redis` |

### Multi-tenant RLS (P-06)

| Var | Effect |
| --- | --- |
| `RLS_ENABLED` / `ORYA_RLS_ENABLED` | Kill-switch (default off); validates `X-Tenant-ID` and scopes DB rows, rate limits, budgets and model aliases |
| `TENANT_POLICIES` / `ORYA_TENANT_POLICIES` | JSON object of per-tenant `rate_limit_rpm`, `rate_limit_learn_rpm`, `daily_budget_usd`, `allowed_models` overrides |

### A/B framework (P-07)

| Var | Effect |
| --- | --- |
| `EXPERIMENTS_ENABLED` / `ORYA_EXPERIMENTS_ENABLED` | Kill-switch (default off): sticky per-user variant assignment, per-variant metrics, sequential testing |
| `EXPERIMENTS_CONFIG` / `ORYA_EXPERIMENTS_CONFIG` | JSON object of experiment definitions keyed by id (`variants`, `sequential_config`, `sticky_salt`); overrides the `experiments:` block in `~/.orya/config.yaml` |

Experiments are persisted in the `experiments` / `experiment_events` tables
(migration `0005_ab_framework`, tenant-isolated like P-06) and can be created
via `POST /experiments` or the Next.js admin page at `/admin/experiments`.
Assignment is a deterministic SHA-256 bucket of the JWT user id, so it is
sticky; variants may override the model alias, provider and prompt version.
Daily success-rate / avg-cost / avg-steps / satisfaction metrics are exposed
by `GET /experiments/{id}/metrics` and a sequential z-test verdict by
`GET /experiments/{id}`. Feedback comes from
`POST /sessions/{id}/experiment/feedback` (`rating: -1 | 1`).

### LLM migration (P-10)

| Var | Effect |
| --- | --- |
| `LLM_MIGRATION_ENABLED` / `ORYA_LLM_MIGRATION_ENABLED` | Kill-switch (default off): sticky canary ramp 1/5/25/50/100%, session snapshots and rollback |
| `LLM_MIGRATION_CONFIG` / `ORYA_LLM_MIGRATION_CONFIG` | JSON object of rollouts keyed by id (`old_model`, `new_model`, `old_provider`, `new_provider`, `sticky_salt`, `config`); overrides the `llm_migration:` block in `~/.orya/config.yaml` |

Rollouts are persisted in the tenant-isolated `llm_migrations` /
`llm_migration_snapshots` tables (migration `0006_llm_migration_framework`).
Create one with `POST /llm-migrations`, advance it with `POST
/llm-migrations/{id}/ramp` (body `phase_pct`), inspect state/statistics with
`GET /llm-migrations/{id}` and stop it with `POST /llm-migrations/{id}/rollback`.
Canary bucketing is a deterministic SHA-256 hash of the migration salt, id and
tenant-scoped user key; the first canary turn of each session stores a snapshot
of its original model/provider before switching. Rollback is automatic when
the canary's error-rate or average cost regresses beyond the configured
thresholds (manual rollback is always available). `GET /metrics` exposes
`orya_llm_migration_*` series. Explicit `model`/`provider` overrides and
A-13/A-18 budget decisions always win over the canary.

### Shadow traffic (P-11)

| Var | Effect |
| --- | --- |
| `SHADOW_TRAFFIC_ENABLED` / `ORYA_SHADOW_TRAFFIC_ENABLED` | Kill-switch (default off): also run the non-assigned P-07 prompt variant |
| `SHADOW_MAX_COST_USD` / `ORYA_SHADOW_MAX_COST_USD` | Pre-flight USD cap for one shadow run (default `0.10`); over the cap degrades silently |

Requires P-07: the first variant that is *not* the session's sticky assignment
supplies the shadow `prompt_version` (and optional model/provider). The second
graph has its own thread id and trace, no checkpointer, no cost identity and a
deny-all tool policy, so it cannot write files, checkpoint state or bill the
user. Only the primary reply reaches the client. Both variants are logged as
two correlated rows in `<ORYA_MEMORY_DIR>/shadow_events.jsonl`; `shadow.call`
spans and `orya_shadow_*` series on `GET /metrics` report outcome and silent
degrades. `POST /sessions/{id}/resume` is not shadowed (no new prompt version).

### Chaos engineering (P-12)

| Var | Effect |
| --- | --- |
| `ORYA_CHAOS_ENABLED` | Kill-switch (default off): allow deterministic fault injection; enable for non-prod drills only |
| `ORYA_CHAOS_FAULTS` | CSV of faults pre-activated at startup: `oriahs_down`, `postgres_down`, `llm_delay`, `redis_full` |
| `ORYA_CHAOS_LLM_DELAY_SECONDS` | Delay injected into each LLM attempt while `llm_delay` is active (default `5.0`) |

Faults are injected in-process at existing resilience seams, never by killing
real infrastructure. Each one degrades through the path that already ships:
OriaHS → `service unavailable, use grep` + `degraded` readiness, PostgreSQL →
`MemorySaver` (`degraded=True`) and pool recreation, LLM delay → retry plus
budget degrade, full Redis → cache miss. No error banner reaches the UI;
every injection emits a `chaos.injection` span and an
`orya_chaos_injection_total{fault}` series on `GET /metrics`. The weekly
`.github/workflows/chaos.yml` gate (Sunday 06:00 UTC, also manually
dispatchable) runs `pytest tests/chaos` as the postcondition check.

### Speculative prefetch (P-16)

| Var | Effect |
| --- | --- |
| `ORYA_PREFETCH_ENABLED` | Kill-switch (default off): warm the read cache from partial model tool-call chunks |
| `ORYA_PREFETCH_MAX_CONCURRENT` | Max concurrent prefetch reads (default `5`); extra calls are skipped without blocking |

Only `read` calls are ever pre-fetched; the result goes through the M-21 tool
cache, so the tool node's real `read` call is served immediately when the args
match. Pre-fetch tasks are detached and bounded, path validation and failures
are silent (UI unaffected, `prefetch.degraded=true` span), and
`orya_prefetch_hit_total` / `orya_prefetch_miss_total` /
`orya_prefetch_skip_total{reason}` are exposed on `GET /metrics`.

### Batch pipeline (P-20)

| Var | Effect |
| --- | --- |
| `BATCH_ENABLED` / `ORYA_BATCH_ENABLED` | Kill-switch (default off): enable `/batch/*` endpoints and `orya batch` |
| `BATCH_PARALLEL` / `ORYA_BATCH_PARALLEL` | Default parallel prompts (default `4`, max `32`) |
| `BATCH_TIMEOUT_S` / `ORYA_BATCH_TIMEOUT_S` | Max duration of one batch run (default `3600` s) |
| `BATCH_OUTPUT_DIR` / `ORYA_BATCH_OUTPUT_DIR` | Directory for async job artifacts (default `~/.orya/batch`) |

`prompts.yml` in the repository root ships 20 benchmark tasks (5 simple, 5
medium, 5 hard, 5 cross-project). `POST /sessions/{id}/batch/run/async` returns
a `job_id` immediately; poll `GET /batch/status/{job_id}`, then fetch
`GET /batch/results/{job_id}` for the JSONL file. Each task runs the B-25
tri-model pipeline with its own DFC snapshot, trace and cost identity; a failed
task cannot fail the batch. `orya batch` uses these endpoints over HTTP
(`ORYA_API_URL`, optional `ORYA_API_TOKEN`) and prints progress. The runner
emits `batch.run` spans and `orya_batch_{run_total,run_duration_ms,pass_rate}`
metrics on `GET /metrics`.

### Permissions & recovery

| Var | Effect |
| --- | --- |
| `ORYA_PERMISSION_POLICY` | `strict` / `permissive` / `auto` (`auto` requires sandbox — P-08) |
| `ORYA_PERMISSIONS_PATH` | Override rules file (`~/.orya/permissions.yml`) |
| `ORYA_PERMISSION_AUDIT_ENABLED` | A-03 spans |
| `ORYA_RECOVERY_MAX_ROUNDS` | M-28 recover rounds |
| `ORYA_RECOVERY_VARIANTS` | M-28 variants per round |
| `ORYA_RECURSION_LIMIT` | LangGraph recursion cap |

### AGENTS.md instructions (P-27)

The loader merges repository instructions into the stable part of the system
prompt once per turn (before the dynamic git block, so the A-19 cacheable
prefix is preserved). Files named `AGENTS.md`, `AGENT.md` or `CLAUDE.md` are
protected: changing one requires explicit confirmation in the permission
dialog; "always" does not grant a persistent bypass.

Source priority: global directory (`trusted`) → nearest file found while
walking from the session workspace up to the worktree root (`untrusted`,
confined to that root) → configured globs (`~/…`, absolute or relative).
Files are deduplicated by resolved path, read with a 256 KB per-file / 1 MB
total budget, and re-read when `mtime` changes. `@file` references are
confined to the source root for untrusted files; `` !`shell` `` substitutions
run only for trusted sources, are time-boxed and framed as untrusted output.
Frontmatter must be a YAML mapping — a scalar such as `skill:true` is
sanitized and retried; unrecoverable errors appear in the turn's `errors`
and `agents_md.error` spans, never as an exception to the user.

| Var | Effect |
| --- | --- |
| `ORYA_AGENTS_MD_ENABLED` | Kill-switch for instruction loading (default `true`) |
| `ORYA_AGENTS_MD_GLOBAL_DIR` | Trusted global instruction dir (`~/.orya/agents`) |
| `ORYA_AGENTS_MD_FILENAMES` | CSV/JSON list of instruction filenames |
| `ORYA_AGENTS_MD_INSTRUCTION_GLOBS` | CSV/JSON list of extra source globs |
| `ORYA_AGENTS_MD_MAX_FILE_BYTES` | Per-file read budget (262144) |
| `ORYA_AGENTS_MD_MAX_TOTAL_BYTES` | Total injected budget (1048576) |
| `ORYA_AGENTS_MD_REFERENCE_MAX_DEPTH` | Max `@file` nesting depth (5) |
| `ORYA_AGENTS_MD_SHELL_TIMEOUT_S` | Trusted shell substitution timeout (5s) |
| `ORYA_AGENTS_MD_SHELL_OUTPUT_MAX_BYTES` | Trusted shell output cap (4096) |

### Sandbox (P-08)

`ORYA_SANDBOX_ENABLED=true` isolates bash commands: bwrap on Linux,
`sandbox-exec` on macOS, a Job Object on Windows (memory/process/CPU limits,
kill-on-close). Egress is forced through a proxy: `HTTP(S)_PROXY` /
`ALL_PROXY` point at `ORYA_SANDBOX_PROXY_URL` when a domain allowlist is
set, or at a black-hole address when it is empty. Credential paths still
require approval in `auto` mode; the deny-list is always enforced.

| Var | Effect |
| --- | --- |
| `ORYA_SANDBOX_ENABLED` | Enable bash sandbox (`orya --sandbox` sets it at startup) |
| `ORYA_SANDBOX_EGRESS_DOMAINS` | Comma-separated domain allowlist (empty = network denied) |
| `ORYA_SANDBOX_PROXY_URL` | Local egress-filter proxy URL (default `http://127.0.0.1:8899`) |
| `ORYA_SANDBOX_MEMORY_MB` | Memory cap (default 2048) |
| `ORYA_SANDBOX_CPU_SECONDS` | CPU-time limit (default 300) |
| `ORYA_SANDBOX_MAX_PROCESSES` | Max processes in the job (default 10) |
| `ORYA_SANDBOX_TMP_DIR` | Sandbox temp dir (default `~/.orya/sandbox`) |

### Web tools (P-33)

`web_search` and `web_fetch` give the agent read-only internet access. Both
results are framed as untrusted content, scanned for prompt injection and
cached for 15 minutes. `web_fetch` rejects private/loopback/link-local URLs
and redirects (SSRF), caps the body at 2 MB and the timeout at 15 s.

| Var | Effect |
| --- | --- |
| `ORYA_WEB_SEARCH_PROVIDER` | `tavily` / `brave` / `serper` / `duckduckgo` (default); missing key falls back to duckduckgo |
| `ORYA_TAVILY_API_KEY` / `TAVILY_API_KEY` | Tavily API key |
| `ORYA_BRAVE_API_KEY` / `BRAVE_API_KEY` | Brave Search API key |
| `ORYA_SERPER_API_KEY` / `SERPER_API_KEY` | Serper API key |
| `ORYA_WEB_FETCH_ALLOWLIST` | CSV/JSON of hosts fetchable without approval (empty = unrestricted); others go through the human node |

### Package managers (P-37)

The `pkg` tool wraps npm/pip/uv/cargo/go with a fixed command matrix. Model-supplied
`--index-url`/`--registry` options are rejected; trusted sources come only from:

| Var | Effect |
| --- | --- |
| `ORYA_PKG_PIP_INDEX_URLS` | CSV/JSON of https indexes for `pip`/`uv install` (empty = ecosystem default) |
| `ORYA_PKG_NPM_REGISTRIES` | CSV/JSON of https npm registries (empty = ecosystem default) |

Install and audit commands always require approval; run/build/test require approval
in strict mode. Output is truncated, deduplicated and framed as untrusted content.

### Database & Redis

| Var | Effect |
| --- | --- |
| `ORYA_DATABASE_URL` / `DATABASE_URL` | Postgres DSN (asyncpg) |
| `ORYA_DATABASE_POOL_SIZE` / `ORYA_DATABASE_MAX_OVERFLOW` | Pool sizing |
| `ORYA_REDIS_URL` / `REDIS_URL` | Redis DSN |
| `ORYA_REDIS_POOL_MAX_CONNECTIONS` / `ORYA_REDIS_SOCKET_TIMEOUT_SECONDS` | Pool tuning |
| `POSTGRES_PORT` | Host-side port override |

### Cache (M-21 / A-07)

| Var | Effect |
| --- | --- |
| `ORYA_CACHE_BACKEND` | `auto` / `memory` / `redis` |
| `ORYA_CACHE_MAX_ENTRIES` | In-memory LRU cap |
| `ORYA_CACHE_TTL_SECONDS` | Per-entry TTL |

### Memory (M-25 / M-27)

| Var | Effect |
| --- | --- |
| `ORYA_MEMORY_DIR` | Directory for the six MD files |
| `ORYA_MEMORY_COMPACT_INTERVAL_SECONDS` | Compactor pass interval (`0` = off) |

### L2 memory / `memory_search` (P-18)

| Var | Effect |
| --- | --- |
| `ORYA_MEMORY_SEARCH_ENABLED` | Kill-switch for the semantic (L2) leg; `false` degrades to L1-only |
| `ORYA_MEMORY_SEARCH_COLLECTION` | OriaHS/Qdrant collection name (default `agent_memory`, 1024-dim Cosine) |
| `ORYA_MEMORY_SEARCH_PROJECT` | Project tag override (defaults to the current workspace name) |
| `ORYA_MEMORY_SEARCH_GLOBAL_PROJECT` | Tag shared by globally visible memories (default `__global__`) |
| `ORYA_MEMORY_SEARCH_TOP_K_MAX` | Upper bound for `memory_search(top_k=…)` (default `20`) |
| `ORYA_MEMORY_SEARCH_LEXICAL_WEIGHT` | L1 FTS5 weight in the hybrid merge (default `0.4`) |
| `ORYA_MEMORY_SEARCH_SEMANTIC_WEIGHT` | L2 semantic weight in the hybrid merge (default `0.6`) |
| `ORYA_MEMORY_L2_INDEX_ENABLED` | Outbox → L2 indexing via OriaHS (default `false`; needs an embedding endpoint) |
| `ORYA_MEMORY_L2_DRAIN_INTERVAL_SECONDS` | Drain-worker poll interval (default `1.0`) |
| `ORYA_MEMORY_EMBEDDING_URL` | Optional bge-m3 HTTP embedding endpoint; unset = skip L2 indexing |

### Distributed tracing & `/learn` offline-eval (P-19)

Every MCP call injects a W3C `traceparent` plus `MCP-Trace-Id`/`MCP-Span-Id`/
`MCP-Parent-Span-Id` via the OpenTelemetry propagator (`orya-memory` Grafana
dashboard is provisioned). The nightly job reads only synthetic fixtures:

```bash
python -m eval.nightly_agent_learn_eval          # writes ~/.orya/eval/agent_learn_quality.json
```

`orya_learn_reuse_rate` (share of learned patterns reused at least once in
30 days, target > 30%) is exposed on `/metrics`; the snapshot is read at
scrape time and computed lazily when absent.

| Var | Effect |
| --- | --- |
| `ORYA_MCP_TRACE_PROPAGATION_ENABLED` | Kill-switch for W3C/MCP trace headers at the MCP boundary (default `true`) |
| `ORYA_LEARN_EVAL_SNAPSHOT` | Nightly learn-eval snapshot path (default `~/.orya/eval/agent_learn_quality.json`) |
| `ORYA_LEARN_EVAL_WINDOW_DAYS` | Look-back window for `learn_reuse_rate` (default `30`) |

### Backup & DR (P-13)

| Var | Effect |
| --- | --- |
| `ORYA_BACKUP_DIR` | Local archive directory (default `~/.orya/backups`) |
| `ORYA_BACKUP_ENABLED` | Kill-switch for backup creation (`false` disables it) |
| `ORYA_BACKUP_RETENTION_DAYS` | Daily snapshot retention (default 30) |
| `ORYA_BACKUP_ARCHIVE_RETENTION_DAYS` | S3 cold-archive retention (default 90) |
| `ORYA_BACKUP_S3_ENABLED` | Off-site archive upload (default `false`; needs `AWS_*` credentials) |
| `ORYA_BACKUP_S3_BUCKET` | S3 bucket (default `orya-backups`) |
| `ORYA_BACKUP_S3_PREFIX` | Key prefix inside the bucket (default `orya`) |
| `ORYA_MEMORY_L1_DB` | L1 SQLite FTS5 file (`memory_l1.db` by default; compose pins it to `/data/memory/`) |

### GitHub Actions hybrid runner (M-31) & memory extractor (B-22)

| Variable | Default | Notes |
|---|---|---|
| `GITHUB_ACTIONS_ENABLED` | `false` | Master switch for the hybrid-runner monitor (same kill-switch stance as A-00/A-01: off keeps startup zero-cost). |
| `GITHUB_ACTIONS_DEFAULT_MINUTES` | `2000` | Monthly minute budget assumed for workflows without an explicit budget. |
| `GITHUB_ACTIONS_SWITCH_THRESHOLD` | `0.9` | Usage ratio at which a workflow switches runners. |
| `GITHUB_ACTIONS_HEALTH_INTERVAL` | `30` | Seconds between workflow health/budget probes. |
| `GITHUB_ACTIONS_WORKFLOWS` | - | Workflow budget entries consumed by `GitHubActionsCostStore` (JSON list). |
| `LOCAL_RUNNERS_ENABLED` | `false` | Allow self-hosted (local) runners as the hybrid-routing target. |
| `ORYA_LLM_MEMORY_EXTRACTOR_MODEL` | `claude-haiku` | Model used by the B-22 batch memory extractor. |
| `ORYA_MEMORY_EXTRACTOR_BATCH_SIZE` | `10` | Messages buffered before a batch extraction runs. |
| `ORYA_MEMORY_EXTRACTOR_CONFIDENCE_THRESHOLD` | `0.7` | Minimum confidence for an extracted memory to be persisted. |
| `ORYA_MEMORY_EXTRACTOR_INTERVAL_MINUTES` | `10` | Fallback interval for flushing the extractor batch. |
### Sessions / session-log (M-14 / A-05 / A-06)

| Var | Effect |
| --- | --- |
| `ORYA_SESSIONS_DIR` | JSONL session store |
| `ORYA_SESSION_LOG_ENCRYPTION_ENABLED` | A-05 toggle |
| `ORYA_SESSION_LOG_ENCRYPTION_KEY` | A-05 key (32 bytes) |

### Observability (A-02 / A-03 / A-15 / A-16 / A-17)

| Var | Effect |
| --- | --- |
| `ORYA_LLM_TRACE_ENABLED` | `llm.call` spans |
| `ORYA_PERMISSION_AUDIT_ENABLED` | Permission audit spans |
| `ORYA_LANGFUSE_HOST` | Langfuse OTLP endpoint (or sampler-proxy URL) |
| `ORYA_LANGFUSE_PUBLIC_KEY` / `ORYA_LANGFUSE_SECRET_KEY` | Langfuse project keys |
| `ORYA_LANGFUSE_DIRECT_URL` | Fail-open direct Langfuse URL |
| `ORYA_LANGFUSE_EXPORT_ENABLED` | Exporter kill-switch |
| `ORYA_AGENT_OBS_ENABLED` | OryaObservability SDK bridge (A-16) |
| `ORYA_AGENT_OBS_GUARDRAIL_ENABLED` | PII masking (A-16) |
| `ORYA_OTEL_EXPORTER_OTLP_ENDPOINT` | Generic OTLP endpoint |
| `ORYA_LANGSMITH_API_KEY` | LangSmith (planned) |
| `ORYA_SAMPLER_PROXY_URL` | Sampler-proxy address (A-17) |
| `ORYA_ORIAHS_URL` / `ORYA_ORIAHS_TIMEOUT_S` | OriaHS backend URL/timeout (P-00; aliases `ORIAHS_URL`, `ORIAHS_BASE_URL`, `ORIAHS_TIMEOUT`) |

### OriaHS connection (P-00)

| Var | Effect |
| --- | --- |
| `ORIAHS_BASE_URL` / `ORIAHS_URL` / `ORYA_ORIAHS_URL` | Backend base URL (default `http://localhost:8000`) |
| `ORIAHS_TIMEOUT` / `ORYA_ORIAHS_TIMEOUT_S` | Backend request timeout (default 30 s) |
| `ORIAHS_TOKEN` | Bearer token for the OriaHS backend (optional) |
| `ORYA_ORIAHS_TENANT_ID` | Tenant UUID sent with `/search` and `/index` (must exist in OriaHS) |
| `ORYA_ORIAHS_ENABLED` | Kill-switch for the readiness probe (default true) |
| `MCP_SERVER_URL` | `oriahs-mcp` facade URL (default `http://localhost:8765`) |
| `MCP_AUTH_TOKEN` | Bearer token for the facade (optional) |
| `MCP_TIMEOUT` / `MCP_MAX_RETRIES` | Facade timeout and retry budget |

### External MCP servers (P-28)

| Var | Effect |
| --- | --- |
| `ORYA_MCP_CLIENT_V2` / `MCP_CLIENT_V2` | External MCP client kill-switch (default `true`; the legacy facade is unaffected) |
| `ORYA_MCP_SERVERS` | JSON registry override (`{"mcpServers": {...}}`), takes precedence over the file |
| `ORYA_MCP_CONFIG_PATH` | Registry file path (default `~/.orya/mcp.json`) |

### MCP hardening (P-29)

| Var | Effect |
| --- | --- |
| `ORYA_MCP_OAUTH_ENABLED` | OAuth 2.1 kill-switch for HTTP MCP servers (default `true`) |
| `ORYA_MCP_OAUTH_TOKEN_STORE` | Token file path (default `~/.orya/mcp_tokens.json`, mode 0600) |
| `ORYA_MCP_OAUTH_REDIRECT_PORT` | Loopback PKCE callback port (default `8765`) |
| `ORYA_MCP_OAUTH_TIMEOUT_S` | OAuth flow timeout (default `300`) |
| `ORYA_MCP_TOOL_TIMEOUT_S` | Per-tool call timeout (default `30`) |
| `ORYA_MCP_CALL_MAX_ATTEMPTS` | Attempts for retryable network errors only (default `2`) |
| `ORYA_MCP_CIRCUIT_BREAKER_ENABLED` | Per-server circuit breaker kill-switch (default `true`) |
| `ORYA_MCP_CIRCUIT_FAILURES` | Consecutive failures before open (default `5`) |
| `ORYA_MCP_CIRCUIT_OPEN_S` | Open duration before a half-open probe (default `60`) |
| `ORYA_MCP_MAX_PAYLOAD_BYTES` | Max tool-result payload (default `5242880`) |
| `ORYA_MCP_MAX_TOOLS` | Max tools accepted per server (default `200`) |

HTTP servers can declare `"auth": {"mode": "oauth", "client_id": "${VAR}", "access_token": "${VAR}"}` in `mcp.json`; stdio servers need no auth. W3C trace headers are injected only through the P-19 propagator and are also sent as JSON-RPC `_meta`.

### oriahs_search contract (P-01)

| Var | Effect |
| --- | --- |
| `ORYA_ORIAHS_SEARCH_ENABLED` / `ORIAHS_SEARCH_ENABLED` | Tool kill-switch (default true; disabled degrades to the grep hint) |
| `ORYA_ORIAHS_SEARCH_TOP_K_DEFAULT` / `ORIAHS_SEARCH_DEFAULT_TOP_K` | Default result count (20) |
| `ORYA_ORIAHS_SEARCH_TOP_K_MAX` / `ORIAHS_SEARCH_MAX_RESULTS` | Maximum result count (100) |
| `ORYA_ORIAHS_SEARCH_CACHE_TTL_S` / `ORIAHS_SEARCH_CACHE_TTL` | Cache TTL in seconds (3600) |
| `ORYA_ORIAHS_SEARCH_RERANK` | Cross-encoder reranking (default true) |
| `ORYA_ORIAHS_SEARCH_FUSION` | Hybrid fusion: `rrf` or `weighted` (default `rrf`) |
| `ORYA_ORIAHS_SEARCH_EXPLAIN` | Request backend score explanations (default false) |

### RerankPolicy (P-25)

| Var | Effect |
| --- | --- |
| `ORYA_RERANK_POLICY_ENABLED` | Kill-switch for policy-driven rerank skip + fallback chain (default true; `false` keeps the legacy always-on OriaHS rerank path) |
| `ORYA_RERANK_SHORT_QUERY_MAX_WORDS` | Queries with fewer words skip rerank as `short_query` (default 3) |
| `ORYA_RERANK_TOP_K_PRE` | Candidate depth before cross-encoder rerank (default 20) |
| `ORYA_RERANK_TOP_K_POST` | Result depth after cross-encoder rerank (default 8) |
| `ORYA_RERANK_CACHE_MAX_ENTRIES` | Thread-safe decision LRU capacity (default 1000) |
| `ORYA_RERANK_CACHE_TTL_SECONDS` | Decision cache TTL in seconds (default 300; invalidated on L0 memory updates) |

### oriahs_index contract (P-02)

| Var | Effect |
| --- | --- |
| `ORYA_ORIAHS_INDEX_ENABLED` / `ORIAHS_INDEX_ENABLED` | Tool kill-switch (default true; disabled degrades to the grep hint) |
| `ORYA_ORIAHS_INDEX_DEBOUNCE_S` | Debounce for automatic reindexing after `write`/`edit` (default 5 s; 0 disables the wait) |
| `ORYA_ORIAHS_INDEX_CACHE_TTL_S` / `ORIAHS_INDEX_CACHE_TTL` | Index result cache TTL in seconds (3600) |

### Code chunker (P-03)

| Var | Effect |
| --- | --- |
| `ORYA_CODE_CHUNKER_ENABLED` | AST-aware chunking kill-switch (default true; disabled keeps one document per file) |
| `ORYA_CODE_CHUNKER_CACHE_TTL_S` | Chunk tool result cache TTL in seconds (3600) |

Python, JS/TS, Go and Rust files are split into function/class/top-level-statement
chunks. Each chunk is indexed as a separate OriaHS document with
`external_ref = <path>::<symbol_name>` and `symbol_name`, `symbol_type`,
`start_line`, `end_line` attributes; other files keep the P-02
`<path>:<git blob sha>` reference. Post-write reindexing is debounced per
file and never fails a write.

The sibling `C:\projects\OriaHS` is a **REST-only** service: readiness is
`GET /health/ready`, search returns `hits` and requires `tenant_id`, and
indexing requires `tenant_id`/`external_ref`/`title`/`content`. OryaAgent
owns the MCP wrapper (`app/mcp/oriahs_mcp.py`) and the shared client
(`app/core/oriahs_client.py`). Unavailability degrades to
`service unavailable, use grep` and is reported by `GET /health/ready`.

### Wait-for-index and delete (P-04)

| Var | Effect |
| --- | --- |
| `ORYA_ORIAHS_WAIT_INDEX_ENABLED` | `oriahs_wait_index` kill-switch (default true; disabled degrades to the grep hint) |
| `ORYA_ORIAHS_WAIT_POLL_INTERVAL_S` | Poll interval for `GET /index/status/{token}` in seconds (default 0.5) |
| `ORYA_ORIAHS_WAIT_TIMEOUT_S` | Overall wait timeout in seconds (default 60; timeout returns a plain text result) |
| `ORYA_ORIAHS_DELETE_ENABLED` | `oriahs_delete` kill-switch (default true) |
| `ORYA_ORIAHS_DELETE_ON_RM_ENABLED` | Automatic index cleanup after a successful bash `rm` (default true) |
| `ORYA_ORIAHS_DOCID_CACHE_TTL_S` | TTL for the `path → doc_id` cache in seconds (default 3600) |

Indexing records `path → doc_ids` in the shared tool cache so a deleted file can
be removed from OriaHS. `oriahs_wait_index` polls until `done`/`dead` (or the
timeout) and `oriahs_delete` removes one document; the bash post-hook removes
cached documents only for successful `rm` commands with literal paths. Both
degrade to plain text — never a UI error (PROD priority postulate).

### Git-aware reindex (P-05)

| Var | Effect |
| --- | --- |
| `ORYA_REINDEX_CODEBASE_ENABLED` | Tool kill-switch (default true; disabled degrades to the grep hint) |
| `ORYA_REINDEX_BATCH_SIZE` | Parallel indexing window / progress checkpoint granularity (default 10) |
| `ORYA_REINDEX_HISTORY_DEPTH` | Default `HEAD~N..HEAD` commit range (default 1) |
| `ORYA_REINDEX_RESUME_ENABLED` | Resume an interrupted run from cached checkpoints (default true) |
| `ORYA_REINDEX_STATE_CACHE_TTL_S` | Checkpoint TTL in seconds (default 86400) |

`reindex_codebase` indexes files changed in the configured commit range plus
unstaged and untracked (non-ignored) files, deletes cached documents for files
removed by git, and can index every tracked file with `full=true`. Files are
indexed in parallel batches through the `oriahs-mcp` facade; progress is
streamed as `tool_progress` SSE frames and rendered as a step-bar in Chainlit.
Interrupted runs resume from a cached `files_done` checkpoint.

### Context & UI

| Var | Effect |
| --- | --- |
| `ORYA_CONTEXT_MAX_TOKENS` / `CONTEXT_MAX_TOKENS` | Context window cap (`trim_messages`) |
| `ORYA_API_URL` | Chainlit → FastAPI URL |
| `ORYA_CHAINLIT_PORT` / `CHAINLIT_PORT` | UI port (default 8001) |
| `ORYA_UI_SETTINGS_PATH` | UI settings file |
| `ORYA_NEXTJS_PORT` | Reserved Next.js UI port |
| `ORYA_ENV` | `dev` (default) / `prod` (A-12 prod-guard) |
| `ORYA_CONFIG_PATH` | Relocate `~/.orya/config.yaml` |
| `ORYA_LOG_LEVEL` / `LOG_LEVEL` | Root log level |

---

## 📁 Project Structure

```
OryaAgent/
├── app/
│   ├── main.py                  # FastAPI app + `orya` CLI entry point
│   ├── api/                     # routers: llm, sessions, learn, memory, metrics, workspace, health, middleware
│   ├── core/
│   │   ├── agent.py             # agent runtime (streaming, recover-node token drop)
│   │   ├── graph.py             # build_graph(): agent → human → tools → assess → (agent | recover)
│   │   ├── tools.py             # get_tools() → [read, write, edit, bash, grep, glob] (locked order)
│   │   ├── prompt.py            # system-prompt builder (cache-first layout)
│   │   ├── context.py           # trim_messages(messages, max_tokens, *, model)
│   │   ├── permissions.py       # PermissionPolicy (deny → allowlist → mode)
│   │   ├── security.py          # wrap_untrusted, detect_injection, validate_path
│   │   ├── cache.py             # tool-result cache (M-21)
│   │   ├── cost_tracker.py      # per-identity budget + price_usd() (A-13/A-14)
│   │   ├── config.py            # Settings (pydantic-settings, cached singleton)
│   │   ├── config_cli.py        # `orya config show|check` (A-12)
│   │   ├── workspace.py         # workspace / folder picker
│   │   ├── logging_setup.py     # file logger + uvicorn routing
│   │   ├── auth/                # bearer-JWT middleware + rate_limit (A-00/A-01)
│   │   ├── agents_md/           # AGENTS.md loader (P-27: discovery, reader, references, write-protection)
│   │   ├── llm/
│   │   │   ├── factory.py       # get_llm(provider, model) — single seam
│   │   │   ├── tracing.py       # TracedChatModel (A-02)
│   │   │   ├── cost_router.py   # resolve_turn_model (A-13)
│   │   │   ├── registry.py      # YAML loaders (lru_cache)
│   │   │   ├── remote.py        # /v1/models discovery
│   │   │   ├── importers.py     # opencode / continue / aider / cline
│   │   │   ├── adapters/        # anthropic, gemini, openai_compat, local
│   │   │   └── providers.yaml · models.yaml · capabilities.yaml · pricing.yaml
│   │   ├── memory/
│   │   │   ├── md_store.py      # MDStore: 6 MD files, atomic append, rewrite
│   │   │   ├── compactor.py     # M-27 background compaction
│   │   │   ├── models.py        # MemoryItem
│   │   │   └── audit.py         # memory_audit_log (JSONL fallback)
│   │   └── observability/
│   │       ├── spans.py         # emit_span / timed_span seam
│   │       ├── langfuse.py      # OTLP/HTTP JSON exporter (A-15)
│   │       ├── sdk.py           # OryaObservability bridge (A-16)
│   │       └── pii.py           # PIIDetector (A-16, fail-closed)
│   ├── tools/                   # read, write, edit, bash, grep, glob, _rg, _validators
│   ├── hooks/                   # cache_invalidation
│   ├── ui/                      # chainlit_app, sessions, settings, interrupt
│   └── db/                      # schema.sql, migrate.py (Alembic), session_log.py, checkpoints.py
│       └── migrations/          # 0001_init.sql, 0002_session_log_encryption.sql
├── alembic/                     # versions/NNNN_name.py wrappers (A-11)
├── alembic.ini
├── deploy/
│   ├── Dockerfile               # multi-stage uv:python3.12-bookworm-slim
│   ├── prometheus/prometheus.yml
│   └── clickhouse/01_audit_events_hot.sql
├── grafana/provisioning/        # P-15 datasource + 4 dashboard JSONs
├── scripts/                     # start.sh / start.ps1 / stop.sh / stop.ps1
├── tests/
│   ├── unit/                    # ~40 modules, always run
│   ├── integration/             # infra-conditional (Postgres, live providers, rg)
│   ├── e2e/                     # fake-model HTTP/UI round trips
│   └── smoke/                   # M-18 canonical tasks, scripted fake model
├── analytics/                   # ARCHITECT.md … ARCHITECT7.md, ROADMAP*, BACKLOG*, ADRs, spec/
├── docker-compose.yml           # profiles: default, app, observability, backup, lsp-full
├── Makefile
├── pyproject.toml
├── uv.lock
├── AGENTS.md                    # agent-pair-programming conventions
├── chainlit.md                  # Chainlit project config
└── README.md                    # ← this file
```

---

## 🧪 Testing

| Suite | Path | When |
| --- | --- | --- |
| **unit** | `tests/unit/` (~40 modules) | Always — no infra |
| **integration** | `tests/integration/` | Postgres / live providers / `rg` (conditional self-skip) |
| **e2e** | `tests/e2e/` | Always — fake-model HTTP/UI round trips |
| **smoke** | `tests/smoke/` | Always — M-18 canonical tasks with a scripted fake model (A-08) |

```bash
uv run pytest                                  # ~60 s; expect conditional skips
uv run pytest tests/unit/test_config.py::test_defaults
uv run pytest tests/unit/test_llm_providers_yaml.py
```

- `asyncio_mode = auto` — no `@pytest.mark.asyncio` needed.
- **Skips are conditional, not marker-based**: Postgres tests probe asyncpg (2 s) and self-skip unless `make db-up`; live-provider tests use `require_env("DEEPSEEK_API_KEY")`; 3 grep tests skip if `rg` is missing.
- **Config-touching tests MUST sandbox**: `monkeypatch.chdir(tmp_path)`, delete `ORYA_*` env vars, `clear_settings_cache()` (and `clear_registry_cache()` for LLM YAML) before and after. Pattern: `tests/unit/test_config.py::isolated_config`.
- **Lint gate** (no typechecker exists): `make lint` = `ruff check .` + `ruff format --check .`; fix with `make format`. Order before finishing: **format → lint → test**.
- **CI runs without `-x`** (`.github/workflows/ci.yml` surfaces all failures per run, capped by `--maxfail=20`); locally you may pass `-x` for fast fail: `uv run pytest -x`.

---

## 🗺 Roadmap & Phases

| Phase | Status | Tickets |
| --- | --- | --- |
| **MVP** | ✅ done | `M-00` (bootstrap) → `M-28` (failure recovery) + `MVP-POLISH` |
| **ALPHA** | ✅ done | `A-00` auth · `A-01` rate-limit · `A-02` LLM trace · `A-03` perm audit · `A-04` health · `A-05` session-log encryption · `A-06` JSONL span cross-link · `A-07` cache LRU+Redis · `A-08` smoke v2 · `A-09` README v2 · `A-10` compose v2 · `A-11` Alembic · `A-12` Settings v2 + `orya config` · `A-13` CostAwareRouter · `A-14` cost spans · `A-15` Langfuse OTLP · `A-16` OryaObs SDK + PII · `A-17` sampler-proxy · `A-18` TieredModelRouter · `A-19` prompt cache · `A-20` connection pool |
| **PROD (v6 baseline)** | 🔄 in progress | `P-00` OriaHS bootstrap · `P-01` search · `P-02` index · `P-03` chunker · `P-04` wait/delete · `P-05` reindex · `P-06` multi-tenant RLS · `P-07` A/B framework · `P-08` sandbox · `P-09` context epoch · `P-10`…`P-17` pending · `P-18` memory_search · `P-19` W3C/MCP tracing + `/learn` offline-eval · `P-27` AGENTS.md loader |
| **BETA (v7)** | 📋 designed | see `analytics/ARCHITECT7.md`, `analytics/ROADMAP7.md`, `analytics/BACKLOG7.md` |

Design docs live in `analytics/` (`ARCHITECT.md` → `ARCHITECT7.md`, `ROADMAP4` → `ROADMAP7`, `BACKLOG4` → `BACKLOG7`, `MVP-POLISH.md`, `PROMPT_MVP.md` / `PROMPT_ALPHA.md` / `PROMPT_BETA.md`) plus 15 v0.1 ADRs in `analytics/adr/` and 10 v0.2 ADRs in `analytics/orya-architect2/adr/`.

---

## 🤝 Contributing

- **Spec file is only `analytics/PROMPT_MVP.md`** (underscore). Files `PROMPT-MVP.md` / `MVP-PROMPTS.md` at repo root **never existed** — do not glob or read them.
- **For ticket M-NN / A-NN**: `grep` `analytics/` for the ticket id first. Full-file reads of `ARCHITECT*.md` / `BACKLOG*.md` / `ROADMAP*.md` (50–120 KB each) are almost never needed.
- **Executed-ticket plans** in `.opencode/plans/M-*.md` override older analytics specs on conflict (deliberate deviations).
- **Module docstrings** open with the ticket id: `"""Tool: write - atomic file writer (M-08)."""`. **Commits**: `M-13: permissions (...)`.
- **Tools**: `@tool` + async + `Annotated[str, "..."]` params; blocking work via `asyncio.to_thread`; failures raise `ToolException` (chain with `from exc`).
- **Adding a prompt section** = `*_block()` → append in `build_system_prompt` (stable sections first, dynamic git/memory last) + test in `tests/unit/test_prompt.py`.
- **Windows / agent shell**: agent tool shell is **PowerShell 5.1** (no `&&`; use `; if ($?) { ... }`). `bash.py` prefers Git Bash, skips the WSL `System32\bash.exe` shim, falls back to `cmd.exe`. Makefile uses `rm`/`find` — use the `uv run ...` equivalents directly if no Git Bash.
- **Ruff**: line-length 88, double quotes, isort on, `E501`/`B904` ignored (formatter owns length).
- **External deps not in `pyproject.toml`**: `rg` (ripgrep) binary; `psycopg_pool` arrives transitively via `langgraph-checkpoint-postgres`.

See `analytics/CONTRIBUTING.md` for the long-form guide.

---

## 📄 License

[MIT](LICENSE) © OryaAgent Team.

OryaAgent integrates with (but does not bundle) the sibling `OryaObservability` SDK for advanced PII masking and the sampler-proxy; that integration is opt-in via `uv pip install -e ../OryaObservability`.
