# ENV.md — Environment Variables Reference

Every environment variable OryaAgent understands, grouped by **what it is for** — not by internal ticket IDs. The canonical spelling always starts with `ORYA_`; most variables also accept a short legacy alias without the prefix (e.g. `DATABASE_URL` for `ORYA_DATABASE_URL`, `AUTH_ENABLED` for `ORYA_AUTH_ENABLED`, `LANGFUSE_HOST` for `ORYA_LANGFUSE_HOST`). Both spellings are shown where the short form is common.

- A commented template with ready-to-copy examples lives in [`.env.example`](.env.example).
- **Precedence**: environment variables → `.env` in the working directory → `~/.orya/config.yaml` (a ~10-field YAML fallback with `${VAR}` substitution) → defaults.
- Inspect the effective values (redacted) with `orya config show`; validate the production guardrails with `orya config check`.
- Almost every subsystem has a **kill-switch** that defaults to a zero-cost startup. You only pay for what you switch on.

---

## Table of Contents

- [Core LLM settings](#core-llm-settings)
- [Provider API keys](#provider-api-keys)
- [Local LLM providers](#local-llm-providers)
- [Database](#database)
- [Redis and the tool-result cache](#redis-and-the-tool-result-cache)
- [Long-term memory](#long-term-memory)
- [Sessions and the session log](#sessions-and-the-session-log)
- [Permissions, recovery and the sandbox](#permissions-recovery-and-the-sandbox)
- [Auth and CORS](#auth-and-cors)
- [Rate limiting](#rate-limiting)
- [Multi-tenancy (row-level security)](#multi-tenancy-row-level-security)
- [Cost management](#cost-management)
- [Performance](#performance)
- [Experiments, LLM migration, shadow traffic and chaos](#experiments-llm-migration-shadow-traffic-and-chaos)
- [Batch pipeline](#batch-pipeline)
- [LSP toolchain and symbolic shortcuts](#lsp-toolchain-and-symbolic-shortcuts)
- [Web tools](#web-tools)
- [Planning and subagents](#planning-and-subagents)
- [Package manager tool](#package-manager-tool)
- [AGENTS.md instructions](#agentsmd-instructions)
- [OriaHS backend integration](#oriahs-backend-integration)
- [MCP clients](#mcp-clients)
- [Observability](#observability)
- [Grafana](#grafana)
- [Backup and disaster recovery](#backup-and-disaster-recovery)
- [UI and ports](#ui-and-ports)
- [Deployment profile and logging](#deployment-profile-and-logging)
- [Docker Compose stack](#docker-compose-stack)
- [GitHub Actions hybrid runner](#github-actions-hybrid-runner)

---

## Core LLM settings

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_LLM_PROVIDER` | `anthropic` | Default provider key from `app/core/llm/providers.yaml` (37 providers across Western, Chinese, aggregator and local tiers). |
| `ORYA_LLM_MODEL` | `claude-sonnet-3.5` | Default model alias from `app/core/llm/models.yaml` (46 stable aliases). |
| `ORYA_LLM_API_KEY` | — | API key for the default provider. Individual providers also read their own `*_API_KEY` (see below). |
| `ORYA_LLM_BASE_URL` | — | Override the provider base URL (useful for proxies and self-hosted gateways). |
| `ORYA_LLM_TEMPERATURE` | `0.0` | Sampling temperature. |
| `ORYA_LLM_MAX_TOKENS` | `8192` | Max tokens per model reply. |
| `ORYA_LLM_TIMEOUT_S` | `120` | Per-request timeout in seconds. |
| `ORYA_LLM_RETRY_ATTEMPTS` (`LLM_RETRY_ATTEMPTS`) | `3` | Attempts for retryable provider errors. |
| `ORYA_LLM_RETRY_BACKOFF_SECONDS` (`LLM_RETRY_BACKOFF_SECONDS`) | `1.0` | Base backoff between retries. |
| `ORYA_LLM_TRACE_ENABLED` | `true` | Emit one `llm.call` span per model invocation. `false` returns the raw provider adapter. |
| `ORYA_LLM_TRACE_EXPORTER` | `off` | `off` or `stdout` (debug JSON per span). |

## Provider API keys

Read by the provider YAML seam (`env_var` in `app/core/llm/providers.yaml`) — set only the keys for the providers you use. Local providers (`ollama`, `lmstudio`, `vllm`, `llamacpp`, `tgi`, `localai`, `jan`, `gpt4all`) use a placeholder key and need no real credential.

| Variable | Provider |
| --- | --- |
| `ORYA_LLM_API_KEY` | Default-provider key |
| `ANTHROPIC_API_KEY` | Anthropic |
| `OPENAI_API_KEY` | OpenAI |
| `GOOGLE_API_KEY` | Google Gemini |
| `XAI_API_KEY` | xAI Grok |
| `DEEPSEEK_API_KEY` | DeepSeek |
| `DASHSCOPE_API_KEY` | Qwen / Alibaba DashScope |
| `ZHIPUAI_API_KEY` | GLM / Zhipu AI |
| `ZAI_API_KEY` | Z.AI |
| `MIMO_API_KEY` | Xiaomi MiMo |
| `MOONSHOT_API_KEY` | Moonshot / Kimi |
| `BAICHUAN_API_KEY` | Baichuan |
| `MINIMAX_API_KEY` | Minimax |
| `STEPFUN_API_KEY` | StepFun |
| `YI_API_KEY` | Yi / 01.AI |
| `IFLYTEK_API_KEY` | iFlytek Spark |
| `SENSENOVA_API_KEY` | SenseNova |
| `ARK_API_KEY` | ByteDance Doubao / Ark |
| `HUNYUAN_API_KEY` | Tencent Hunyuan |
| `ERNIE_API_KEY` | Baidu ERNIE |
| `OPENROUTER_API_KEY` | OpenRouter |
| `TOGETHER_API_KEY` | Together |
| `GROQ_API_KEY` | Groq |
| `FIREWORKS_API_KEY` | Fireworks |
| `SILICONFLOW_API_KEY` | SiliconFlow |
| `NVIDIA_API_KEY` | NVIDIA NIM |
| `CEREBRAS_API_KEY` | Cerebras |
| `SAMBANOVA_API_KEY` | SambaNova |
| `OPENCODE_ZEN_API_KEY` | OpenCode Zen |
| `OPENCODE_GO_API_KEY` | OpenCode Go |
| `ORYA_TAVILY_API_KEY` (`TAVILY_API_KEY`) | Tavily (web search) |
| `ORYA_BRAVE_API_KEY` (`BRAVE_API_KEY`) | Brave Search |
| `ORYA_SERPER_API_KEY` (`SERPER_API_KEY`) | Serper |

## Local LLM providers

Point the default provider at a local server — example values:

| Setup | `ORYA_LLM_PROVIDER` / `ORYA_LLM_BASE_URL` / `ORYA_LLM_MODEL` |
| --- | --- |
| Ollama | `ollama` / `http://localhost:11434/v1` / `qwen2.5-coder:14b` |
| LM Studio | `lmstudio` / `http://localhost:1234/v1` / `qwen2.5-coder-7b-instruct` |
| vLLM | `vllm` / `http://localhost:8000/v1` / `Qwen/Qwen2.5-7B-Instruct` |
| OpenRouter | `openrouter` / `https://openrouter.ai/api/v1` / `deepseek/deepseek-chat` |

## Database

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_DATABASE_URL` (`DATABASE_URL`) | `postgresql://orya:orya_password@localhost:5432/orya_sessions` | Postgres DSN (asyncpg) for sessions, session log and memory audit log. |
| `ORYA_DATABASE_POOL_SIZE` (`DATABASE_POOL_SIZE`) | `5` | asyncpg pool size. |
| `ORYA_DATABASE_MAX_OVERFLOW` (`DATABASE_MAX_OVERFLOW`) | `10` | asyncpg pool overflow. |
| `POSTGRES_PORT` | `5432` | Host-side port of the compose postgres service (start scripts / compose). |

## Redis and the tool-result cache

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_REDIS_URL` (`REDIS_URL`) | `redis://localhost:6379` | Redis DSN (cache, rate limits, cost counters). |
| `ORYA_CACHE_BACKEND` (`CACHE_BACKEND`) | `auto` | `auto` (probe Redis, fall back to in-memory) / `memory` / `redis`. |
| `ORYA_CACHE_TTL_SECONDS` (`CACHE_TTL_SECONDS`) | `300` | Per-entry TTL of the tool-result cache. |
| `ORYA_CACHE_MAX_ENTRIES` (`CACHE_MAX_ENTRIES`) | `1024` | In-memory LRU capacity (`0` = unlimited). |
| `ORYA_REDIS_POOL_MAX_CONNECTIONS` (`REDIS_POOL_MAX_CONNECTIONS`) | `10` | Redis client pool max connections. |
| `ORYA_REDIS_SOCKET_TIMEOUT_SECONDS` (`REDIS_SOCKET_TIMEOUT_SECONDS`) | `5.0` | Redis client socket timeout. |
| `REDIS_PORT` | `6379` | Host-side port of the compose redis service (start scripts / compose). |

Production note: configure Redis server-side `maxmemory-policy allkeys-lru` so the shared cache evicts cleanly under pressure.

## Long-term memory

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_MEMORY_DIR` | `~/.orya/memory` | Directory holding the six Markdown L0 files and `memory/archive/`. |
| `ORYA_MEMORY_COMPACT_INTERVAL_SECONDS` (`MEMORY_COMPACT_INTERVAL_SECONDS`) | `86400` | Interval of the background compaction pass; `0` disables the worker. |
| `ORYA_MEMORY_L1_DB` | `./memory_l1.db` | L1 SQLite FTS5 file used by `memory_search` (compose pins `/data/memory/memory_l1.db`). |
| `ORYA_SQLCIPHER_KEY` | — | Optional SQLCipher key for the L1 SQLite store; unset leaves the file unencrypted. |
| `ORYA_MEMORY_SEARCH_ENABLED` | `true` | Kill-switch for the hybrid (L1 lexical + L2 semantic) `memory_search` leg; `false` degrades to L1-only. |
| `ORYA_MEMORY_SEARCH_COLLECTION` | `agent_memory` | OriaHS/Qdrant collection for L2 semantic memory (1024-dim Cosine). |
| `ORYA_MEMORY_SEARCH_PROJECT` | — | Project tag override; defaults to the current workspace name. |
| `ORYA_MEMORY_SEARCH_GLOBAL_PROJECT` | `__global__` | Tag shared by globally visible memories. |
| `ORYA_MEMORY_SEARCH_TOP_K_MAX` | `20` | Upper bound for `memory_search(top_k=…)`. |
| `ORYA_MEMORY_SEARCH_LEXICAL_WEIGHT` | `0.4` | L1 FTS5 weight in the hybrid merge. |
| `ORYA_MEMORY_SEARCH_SEMANTIC_WEIGHT` | `0.6` | L2 semantic weight in the hybrid merge. |
| `ORYA_MEMORY_L2_INDEX_ENABLED` | `false` | Outbox → L2 indexing via OriaHS (needs an embedding endpoint). |
| `ORYA_MEMORY_L2_DRAIN_INTERVAL_SECONDS` | `1.0` | Drain-worker poll interval for L2 indexing. |
| `ORYA_MEMORY_EMBEDDING_URL` | — | Optional bge-m3 HTTP embedding endpoint; unset = skip L2 indexing. |
| `ORYA_LLM_MEMORY_EXTRACTOR_MODEL` | `claude-haiku` | Model used by the batch memory extractor. |
| `ORYA_MEMORY_EXTRACTOR_BATCH_SIZE` | `10` | Messages buffered before a batch extraction runs. |
| `ORYA_MEMORY_EXTRACTOR_CONFIDENCE_THRESHOLD` | `0.7` | Minimum confidence for an extracted memory to be persisted. |
| `ORYA_MEMORY_EXTRACTOR_INTERVAL_MINUTES` | `10` | Fallback flush interval for the extractor batch. |
| `ORYA_LEARN_EVAL_SNAPSHOT` | `~/.orya/eval/agent_learn_quality.json` | Nightly `/learn` offline-eval snapshot path. |
| `ORYA_LEARN_EVAL_WINDOW_DAYS` | `30` | Look-back window for the `learn_reuse_rate` metric. |

## Sessions and the session log

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_SESSIONS_DIR` | `~/.orya/sessions` | Directory of the JSONL session-log projection. |
| `ORYA_SESSION_LOG_ENCRYPTION_ENABLED` (`SESSION_LOG_ENCRYPTION_ENABLED`) | `false` | Encrypt `messages.content` / `messages.tool_calls` at rest with pgcrypto (key must be ≥ 16 chars, fail-fast otherwise). |
| `ORYA_SESSION_LOG_ENCRYPTION_KEY` (`SESSION_LOG_ENCRYPTION_KEY`) | — | Encryption key (32-byte hex recommended). |
| `ORYA_SESSION_LOG_PROJECTION_INTERVAL_S` (`SESSION_LOG_PROJECTION_INTERVAL_S`) | `30` | Projection worker poll interval; `0` disables the worker. |

## Permissions, recovery and the sandbox

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_PERMISSION_POLICY` (`PERMISSION_POLICY`) | `strict` | `strict` (ask on write/edit/bash), `permissive` (ask on `rm`/`mv`/`sudo`), `auto` (sandbox-only). |
| `ORYA_PERMISSIONS_PATH` (`PERMISSIONS_PATH`) | `~/.orya/permissions.yml` | Per-user permission rules file. |
| `ORYA_PERMISSION_AUDIT_ENABLED` (`PERMISSION_AUDIT_ENABLED`) | `true` | Emit `agent.permission` audit spans on every allow/ask/deny decision. |
| `ORYA_PERMISSION_PROMPT_TIMEOUT_S` | `3600` | How long the Chainlit permission prompt waits before leaving the run paused (a timeout is not an implicit deny). |
| `ORYA_RECOVERY_MAX_ROUNDS` (`RECOVERY_MAX_ROUNDS`) | `3` | Max failure-recovery rounds after a tool error. |
| `ORYA_RECOVERY_VARIANTS` (`RECOVERY_VARIANTS`) | `5` | Alternative plans requested per recovery round. |
| `ORYA_RECURSION_LIMIT` (`RECURSION_LIMIT`) | `100` | Emergency LangGraph recursion cap; the loop soft-finalizes a few steps before it instead of raising. |
| `ORYA_AGENT_SOFT_STOP_ENABLED` (`AGENT_SOFT_STOP_ENABLED`) | `true` | Produce a text-only final answer before the recursion cap is reached. |
| `ORYA_AGENT_FINALIZE_RESERVE` (`AGENT_FINALIZE_RESERVE`) | `4` | Node-steps reserved for the soft finalize call. |
| `ORYA_DOOM_LOOP_THRESHOLD` (`DOOM_LOOP_THRESHOLD`) | `3` | Detect the same tool call with identical arguments repeated N times (0 = disabled). |
| `ORYA_DOOM_LOOP_ACTION` (`DOOM_LOOP_ACTION`) | `ask` | Doom-loop reaction: `ask` through the permission gate or `finalize` immediately. |
| `ORYA_SANDBOX_ENABLED` (`SANDBOX_ENABLED`) | `false` | Isolate `bash` commands: bwrap (Linux), `sandbox-exec` (macOS), Job Object (Windows). |
| `ORYA_SANDBOX_EGRESS_DOMAINS` (`SANDBOX_EGRESS_DOMAINS`) | — | Comma-separated egress allowlist (empty = network denied inside the sandbox). |
| `ORYA_SANDBOX_PROXY_URL` (`SANDBOX_PROXY_URL`) | `http://127.0.0.1:8899` | Local egress-filter proxy URL. |
| `ORYA_SANDBOX_MEMORY_MB` (`SANDBOX_MEMORY_MB`) | `2048` | Sandbox memory cap. |
| `ORYA_SANDBOX_CPU_SECONDS` (`SANDBOX_CPU_SECONDS`) | `300` | Sandbox CPU-time limit. |
| `ORYA_SANDBOX_MAX_PROCESSES` (`SANDBOX_MAX_PROCESSES`) | `10` | Max processes in the sandbox job. |
| `ORYA_SANDBOX_TMP_DIR` (`SANDBOX_TMP_DIR`) | `~/.orya/sandbox` | Sandbox temp directory. |

## Auth and CORS

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_AUTH_ENABLED` (`AUTH_ENABLED`) | `false` | Require `Authorization: Bearer <jwt>` on every non-public endpoint. `ORYA_ENV=prod` refuses to boot without it. |
| `ORYA_AUTH_SECRET_KEY` (`AUTH_SECRET_KEY`) | — | JWT signing secret (≥ 32 chars, e.g. `openssl rand -hex 32`). |
| `ORYA_AUTH_ALGORITHM` (`AUTH_ALGORITHM`) | `HS256` | JWT signing algorithm. |
| `ORYA_AUTH_TOKEN_TTL_S` (`AUTH_TOKEN_TTL_S`) | `86400` | Lifetime of `orya auth token` output in seconds. |
| `ORYA_AUTH_PUBLIC_PATHS` (`AUTH_PUBLIC_PATHS`) | `/health,/docs,/redoc,/openapi.json,/metrics` | Paths that stay public when auth is on. |
| `ORYA_CORS_ORIGINS` (`CORS_ORIGINS`) | `*` | Comma-separated allowed origins; must be non-wildcard in `prod`. |
| `ORYA_TRUSTED_CLIENTS` (`RATE_LIMIT_TRUSTED_CLIENTS`) | — | User ids / client IPs exempt from rate limiting. |

## Rate limiting

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_RATE_LIMIT_ENABLED` (`RATE_LIMIT_ENABLED`) | `false` | Kill-switch; on = `429` + `Retry-After` above the budget. `ORYA_ENV=prod` requires it on. |
| `ORYA_RATE_LIMIT_RPM` (`RATE_LIMIT_RPM`) | `60` | Per-user requests-per-minute on every endpoint. |
| `ORYA_RATE_LIMIT_LEARN_RPM` (`RATE_LIMIT_LEARN_RPM`) | `10` | Tighter per-user RPM for `/learn` (anti-abuse). |
| `ORYA_RATE_LIMIT_BACKEND` (`RATE_LIMIT_BACKEND`) | `auto` | `auto` (falls back to memory without Redis) / `memory` / `redis`. |

## Multi-tenancy (row-level security)

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_RLS_ENABLED` (`RLS_ENABLED`) | `false` | Require `X-Tenant-ID`, scope DB rows, rate limits, budgets and model aliases per tenant. |
| `ORYA_TENANT_POLICIES` (`TENANT_POLICIES`) | — | JSON per-tenant overrides: `{"<uuid>": {"rate_limit_rpm": 30, "daily_budget_usd": 5, "allowed_models": ["claude-haiku-3.5"]}}` (wins over the `tenants:` block in `~/.orya/config.yaml`). |

## Cost management

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_COST_ROUTER_ENABLED` (`COST_ROUTER_ENABLED`) | `false` | Budget-based degrade between turns: 70% degrade, 90% warning, 100% `429`. |
| `ORYA_COST_BUDGET_DEFAULT_USD` (`COST_BUDGET_DEFAULT_USD`) | `50.0` | Daily per-identity USD budget. |
| `ORYA_COST_ROUTER_FALLBACK_MODEL` (`COST_ROUTER_FALLBACK_MODEL`) | `claude-haiku-3.5` | Cheaper `models.yaml` alias used when degraded. |
| `ORYA_COST_BACKEND` (`COST_BACKEND`) | `auto` | Spend-counter backend: `auto` / `memory` / `redis`. |
| `ORYA_TIERED_ROUTER_SMALL_MODEL` (`TIERED_ROUTER_SMALL_MODEL`) | `claude-haiku-3.5` | Model alias for the `small` complexity tier. |
| `ORYA_TIERED_ROUTER_LARGE_MODEL` (`TIERED_ROUTER_LARGE_MODEL`) | `claude-sonnet-3.5` | Model alias for the `large` tier (default). |
| `ORYA_TIERED_ROUTER_TOURNAMENT_MODEL` (`TIERED_ROUTER_TOURNAMENT_MODEL`) | `claude-sonnet-3.5` | Model alias for the `tournament` tier. |
| `ORYA_TOURNAMENT_ENABLED` (`TOURNAMENT_ENABLED`) | `true` | N parallel executors + judge; `false` degrades to the single `large` executor. |
| `ORYA_TOURNAMENT_N` (`TOURNAMENT_N`) | `3` | Parallel executors (max 8). |
| `ORYA_TOURNAMENT_MODELS` (`TOURNAMENT_MODELS`) | `claude-sonnet-3.5,deepseek-chat,claude-haiku-3.5` | Comma-separated `models.yaml` aliases. |
| `ORYA_TOURNAMENT_TEMPERATURES` (`TOURNAMENT_TEMPERATURES`) | `0.3,0.7,1.0` | Temperatures aligned with the aliases. |
| `ORYA_TOURNAMENT_MAX_COST_USD` (`TOURNAMENT_MAX_COST_USD`) | `0.10` | Estimated per-turn cost above which the tournament degrades before launch. |
| `ORYA_TOURNAMENT_MAX_REPLANS` (`TOURNAMENT_MAX_REPLANS`) | `2` | Bounded replans on judge disagreement (max 2). |
| `ORYA_TOURNAMENT_JUDGE_MODEL` (`TOURNAMENT_JUDGE_MODEL`) | `claude-sonnet-3.5` | Judge alias. |
| `ORYA_JUDGE_MCP_ENABLED` (`JUDGE_MCP_ENABLED`) | `false` | Call the judge over MCP instead of in-process. |
| `ORYA_JUDGE_MCP_URL` (`JUDGE_MCP_URL`) | `http://localhost:8766` | judge-mcp HTTP facade URL. |
| `ORYA_BEST_OF_N_ENABLED` (`BEST_OF_N_ENABLED`) | `true` | Use the cheaper Best-of-N fan-out when the turn budget is low; `false` = always full tournament. |
| `ORYA_BEST_OF_N_BUDGET_THRESHOLD_USD` (`BEST_OF_N_BUDGET_THRESHOLD_USD`) | `0.05` | Activate below this budget; also the fan-out cost cap. |
| `ORYA_BEST_OF_N_N` (`BEST_OF_N_N`) | `2` | Parallel executors (max 8). |
| `ORYA_BEST_OF_N_MODEL` (`BEST_OF_N_MODEL`) | `claude-sonnet-3.5` | Shared `models.yaml` alias. |
| `ORYA_BEST_OF_N_TEMPERATURES` (`BEST_OF_N_TEMPERATURES`) | `0.3,0.7` | Comma-separated temperatures. |

## Performance

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_CONTEXT_MAX_TOKENS` (`CONTEXT_MAX_TOKENS`) | `120000` | History is trimmed to this budget before each model call. |
| `ORYA_LLM_PROMPT_CACHE_ENABLED` (`LLM_PROMPT_CACHE_ENABLED`) | `true` | Provider-native caching of the stable system-prompt prefix (Anthropic `cache_control`, OpenAI automatic, Gemini context-caching). |
| `ORYA_LLM_PROMPT_CACHE_TTL` (`LLM_PROMPT_CACHE_TTL`) | `300` | Prefix-cache TTL in seconds. |
| `ORYA_LLM_PROMPT_CACHE_MAX_SIZE` (`LLM_PROMPT_CACHE_MAX_SIZE`) | `1000` | Max cached prefixes. |
| `ORYA_CONTEXT_EPOCH_ENABLED` (`CONTEXT_EPOCH_ENABLED`) | `true` | Epoch-scoped invalidation of the stable prompt prefix; `false` = original prompt path. |
| `ORYA_CONTEXT_EPOCH_PROMPT_VERSION` (`CONTEXT_EPOCH_PROMPT_VERSION`) | `v1` | Bump to force a new cache epoch. |
| `ORYA_CONNECTION_POOL_ENABLED` (`CONNECTION_POOL_ENABLED` / `ORYA_LLM_POOL_ENABLED`) | `true` | Per-provider keepalive clients for the LLM seam (warm TCP+TLS). |
| `ORYA_LLM_POOL_SIZE` (`LLM_POOL_SIZE`) | `4` | Hot connections per provider (max 16). |
| `ORYA_LLM_POOL_HEALTH_INTERVAL` (`LLM_POOL_HEALTH_INTERVAL`) | `30` | Health-check period in seconds (`0` disables the worker). |
| `ORYA_PREFETCH_ENABLED` (`PREFETCH_ENABLED`) | `false` | Warm the read cache from partial model tool-call chunks. |
| `ORYA_PREFETCH_MAX_CONCURRENT` (`PREFETCH_MAX_CONCURRENT`) | `5` | Max concurrent prefetch reads; extras are skipped, never awaited. |
| `ORYA_STREAMING_PARTIAL_MIN_DURATION_SECONDS` (`STREAMING_PARTIAL_MIN_DURATION_SECONDS`) | `0` | P-17: suppress partial `tool_progress` for tools finishing faster than this many seconds (`0` = rely on tool-side emission). |
| `ORYA_PREDICTIVE_PLANNER_ENABLED` (`PREDICTIVE_PLANNER_ENABLED`) | `false` | Background next-prompt prediction + Heat Cache warmup. |
| `ORYA_PREDICTIVE_PLANNER_MODEL` (`PREDICTIVE_PLANNER_MODEL`) | `qwen-3b` | `models.yaml` alias for the background small model. |
| `ORYA_PREDICTIVE_PLANNER_TICK_S` (`PREDICTIVE_PLANNER_TICK_S`) | `1` | Seconds between prediction ticks (`0` disables). |
| `ORYA_PREDICTIVE_CONFIDENCE_THRESHOLD` (`PREDICTIVE_CONFIDENCE_THRESHOLD`) | `0.6` | Minimum confidence for Heat Cache warming. |
| `ORYA_PREDICTIVE_HEAT_TTL_S` (`PREDICTIVE_HEAT_TTL_S`) | `300` | Heat Cache entry TTL. |
| `ORYA_PREDICTIVE_FALSE_POSITIVE_PENALTY` (`PREDICTIVE_FALSE_POSITIVE_PENALTY`) | `0.8` | Confidence multiplier after a miss. |
| `ORYA_PREDICTIVE_DPO_INTERVAL` (`PREDICTIVE_DPO_INTERVAL`) | `100` | Feedback pairs between in-process DPO weight updates. |
| `ORYA_CONCURRENT_TESTER_ENABLED` (`CONCURRENT_TESTER_ENABLED`) | `false` | Validate partial candidate diffs in parallel with the executor stream. |
| `ORYA_CONCURRENT_TESTER_MAX_DIFF_CHARS` (`CONCURRENT_TESTER_MAX_DIFF_CHARS`) | `8000` | Max characters in a partial-diff snapshot. |
| `ORYA_CONCURRENT_TESTER_ABORT_MS` (`CONCURRENT_TESTER_ABORT_MS`) | `100` | Deadline to stop the executor after an early fail. |
| `ORYA_CONCURRENT_TESTER_MIN_CONFIDENCE` (`CONCURRENT_TESTER_MIN_CONFIDENCE`) | `0.8` | Minimum partial-verdict confidence for early abort. |

## Experiments, LLM migration, shadow traffic and chaos

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_EXPERIMENTS_ENABLED` (`EXPERIMENTS_ENABLED`) | `false` | Sticky per-user A/B variant assignment, per-variant daily metrics, sequential testing. |
| `ORYA_EXPERIMENTS_CONFIG` (`EXPERIMENTS_CONFIG`) | — | JSON experiment definitions (overrides the `experiments:` block in `~/.orya/config.yaml`). |
| `ORYA_LLM_MIGRATION_ENABLED` (`LLM_MIGRATION_ENABLED`) | `false` | Sticky canary ramp 1/5/25/50/100% between two models, with snapshots and automatic rollback. |
| `ORYA_LLM_MIGRATION_CONFIG` (`LLM_MIGRATION_CONFIG`) | — | JSON rollout definitions (`old_model`, `new_model`, thresholds). |
| `ORYA_SHADOW_TRAFFIC_ENABLED` (`SHADOW_TRAFFIC_ENABLED`) | `false` | Also run the non-assigned A/B prompt variant in an isolated second graph (no writes, no checkpoint, no billing). |
| `ORYA_SHADOW_MAX_COST_USD` (`SHADOW_MAX_COST_USD`) | `0.10` | Pre-flight USD cap for one shadow run; over budget = silent degrade. |
| `ORYA_CHAOS_ENABLED` (`CHAOS_ENABLED`) | `false` | Allow deterministic fault injection (non-prod drills only). |
| `ORYA_CHAOS_FAULTS` (`CHAOS_FAULTS`) | — | CSV of faults active at startup: `oriahs_down, postgres_down, llm_delay, redis_full`. |
| `ORYA_CHAOS_LLM_DELAY_SECONDS` (`CHAOS_LLM_DELAY_SECONDS`) | `5.0` | Delay injected into each LLM attempt while `llm_delay` is active. |

## Batch pipeline

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_BATCH_ENABLED` (`BATCH_ENABLED`) | `false` | Enable the `/batch/*` endpoints and the `orya batch` CLI (benchmark `prompts.yml` over HTTP). |
| `ORYA_BATCH_PARALLEL` (`BATCH_PARALLEL`) | `4` | Concurrent prompts (max 32). |
| `ORYA_BATCH_TIMEOUT_S` (`BATCH_TIMEOUT_S`) | `3600` | Max duration of one batch run. |
| `ORYA_BATCH_OUTPUT_DIR` (`BATCH_OUTPUT_DIR`) | `~/.orya/batch` | Directory for `results.jsonl` / async job artifacts. |
| `ORYA_API_TOKEN` | — | Optional Bearer token used by `orya batch` against a protected API. |
| `ORYA_AUTH_TOKEN` | — | Fallback Bearer token for `orya batch` when `ORYA_API_TOKEN` is unset. |

## LSP toolchain and symbolic shortcuts

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_LSP_MAX_SERVERS` (`LSP_MAX_SERVERS`) | `6` | LRU cap for simultaneously running language servers. |
| `ORYA_LSP_IDLE_TIMEOUT_S` (`LSP_IDLE_TIMEOUT_S`) | `600` | Idle shutdown of unused servers (`0` disables reaping). |
| `ORYA_LSP_SERVER_CHECK_ENABLED` (`LSP_SERVER_CHECK_ENABLED`) | `true` | Detect server binaries in PATH; missing binary degrades to read+grep. |
| `ORYA_LSP_DISABLED_LANGUAGES` (`LSP_DISABLED_LANGUAGES`) | — | Comma-separated language keys to disable explicitly. |
| `ORYA_LSP_REDIS_REUSE` (`LSP_REDIS_REUSE`) | `false` | Cross-process LSP server reuse via Redis (reserved, currently a no-op). |
| `ORYA_SYMBOLIC_SHORTCUT_ENABLED` (`SYMBOLIC_SHORTCUT_ENABLED`) | `false` | Deterministic rename/format/imports intents bypass the executor LLM. |
| `ORYA_SYMBOLIC_CLASSIFIER_MODEL` (`SYMBOLIC_CLASSIFIER_MODEL`) | `claude-haiku-3.5` | LLM-mini fallback classifier alias. |
| `ORYA_SYMBOLIC_RENAME_MAX_FILES` (`SYMBOLIC_RENAME_MAX_FILES`) | `100` | Renames spanning more files need human confirmation. |

## Web tools

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_WEB_SEARCH_PROVIDER` | `duckduckgo` | `tavily` / `brave` / `serper` / `duckduckgo`; a missing key falls back to duckduckgo. |
| `ORYA_TAVILY_API_KEY` (`TAVILY_API_KEY`) | — | Tavily API key. |
| `ORYA_BRAVE_API_KEY` (`BRAVE_API_KEY`) | — | Brave Search API key. |
| `ORYA_SERPER_API_KEY` (`SERPER_API_KEY`) | — | Serper API key. |
| `ORYA_WEB_FETCH_ALLOWLIST` | — | CSV/JSON of hosts fetchable without approval (empty = unrestricted); other hosts go through the human node. |

## Planning and subagents

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_SUBAGENTS_ENABLED` | `true` | Kill-switch for `task` delegation to generic subagents. |
| `ORYA_SUBAGENT_MAX_COST_USD` | `0.05` | Per-subagent USD cap; over-budget degrades to a short report with a span attribute, never raises into the UI. |
| `ORYA_SUBAGENT_MAX_PARALLEL` | `4` | Max concurrent subagents (`asyncio.Semaphore`); extra calls wait. |
| `ORYA_SUBAGENT_ALLOWED_TOOLS` | — | CSV/JSON of extra tools permitted inside subagents (still permission-gated; default subset is read-only). |
| `ORYA_TODO_MAX_ITEMS` | `50` | Cap on `todo_write` entries retained per session. |

## Package manager tool

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_PKG_PIP_INDEX_URLS` | — | CSV/JSON of https indexes allowed for `pip`/`uv install` (empty = ecosystem default). Model-supplied `--index-url` is always rejected. |
| `ORYA_PKG_NPM_REGISTRIES` | — | CSV/JSON of https npm registries (empty = ecosystem default). |

## AGENTS.md instructions

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_AGENTS_MD_ENABLED` | `true` | Kill-switch for the AGENTS.md instruction loader. |
| `ORYA_AGENTS_MD_GLOBAL_DIR` | `~/.orya/agents` | Trusted global instruction directory. |
| `ORYA_AGENTS_MD_FILENAMES` | `AGENTS.md,AGENT.md,CLAUDE.md` | Instruction filenames recognized in the workspace. |
| `ORYA_AGENTS_MD_INSTRUCTION_GLOBS` | — | Extra source globs (`~/…`, absolute or relative). |
| `ORYA_AGENTS_MD_MAX_FILE_BYTES` | `262144` | Per-file read budget. |
| `ORYA_AGENTS_MD_MAX_TOTAL_BYTES` | `1048576` | Total injection budget per turn. |
| `ORYA_AGENTS_MD_REFERENCE_MAX_DEPTH` | `5` | Max `@file` nesting depth. |
| `ORYA_AGENTS_MD_SHELL_TIMEOUT_S` | `5` | Trusted `` !`shell` `` substitution timeout. |
| `ORYA_AGENTS_MD_SHELL_OUTPUT_MAX_BYTES` | `4096` | Trusted shell output cap. |

## OriaHS backend integration

`ORIAHS_*` legacy spellings are accepted in parentheses.

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_ORIAHS_URL` (`ORIAHS_BASE_URL` / `ORIAHS_URL`) | `http://localhost:8000` | OriaHS REST backend base URL. |
| `ORIAHS_FALLBACK_MESSAGE` | `service unavailable, use grep` | Message returned when OriaHS is unavailable and the tool degrades to grep. |
| `ORYA_ORIAHS_TIMEOUT_S` (`ORIAHS_TIMEOUT` / `ORIAHS_TIMEOUT_S`) | `30` | Backend request timeout. |
| `ORIAHS_MAX_RETRIES` | `3` | Retry budget used by the `oriahs-mcp` facade container. |
| `ORYA_ORIAHS_TOKEN` (`ORIAHS_TOKEN`) | — | Optional Bearer token for OriaHS. |
| `ORYA_ORIAHS_TENANT_ID` (`ORIAHS_TENANT_ID`) | `11111111-1111-1111-1111-111111111111` | Tenant UUID sent with `/search` and `/index`. |
| `ORYA_ORIAHS_ENABLED` (`ORIAHS_ENABLED`) | `true` | Readiness-probe kill-switch. |
| `ORYA_ORIAHS_SEARCH_ENABLED` (`ORIAHS_SEARCH_ENABLED`) | `true` | `oriahs_search` tool kill-switch; off degrades to the grep hint. |
| `ORYA_ORIAHS_SEARCH_TOP_K_DEFAULT` (`ORIAHS_SEARCH_DEFAULT_TOP_K`) | `20` | Default result count. |
| `ORYA_ORIAHS_SEARCH_TOP_K_MAX` (`ORIAHS_SEARCH_MAX_RESULTS`) | `100` | Maximum result count. |
| `ORYA_ORIAHS_SEARCH_CACHE_TTL_S` (`ORIAHS_SEARCH_CACHE_TTL`) | `3600` | Search result cache TTL. |
| `ORYA_ORIAHS_SEARCH_RERANK` (`ORIAHS_SEARCH_RERANK`) | `true` | Cross-encoder reranking. |
| `ORYA_ORIAHS_SEARCH_FUSION` (`ORIAHS_SEARCH_FUSION`) | `rrf` | Hybrid fusion mode: `rrf` or `weighted`. |
| `ORYA_ORIAHS_SEARCH_EXPLAIN` (`ORIAHS_SEARCH_EXPLAIN`) | `false` | Request backend score explanations. |
| `ORYA_RERANK_POLICY_ENABLED` | `true` | Skip rerank for short queries + fallback chain; `false` = legacy always-on rerank. |
| `ORYA_RERANK_SHORT_QUERY_MAX_WORDS` | `3` | Queries with fewer words skip rerank. |
| `ORYA_RERANK_TOP_K_PRE` | `20` | Candidate depth before rerank. |
| `ORYA_RERANK_TOP_K_POST` | `8` | Result depth after rerank. |
| `ORYA_RERANK_CACHE_MAX_ENTRIES` | `1000` | Decision LRU capacity. |
| `ORYA_RERANK_CACHE_TTL_SECONDS` | `300` | Decision cache TTL (invalidated on L0 memory updates). |
| `ORYA_ORIAHS_INDEX_ENABLED` (`ORIAHS_INDEX_ENABLED`) | `true` | `oriahs_index` tool kill-switch. |
| `ORYA_ORIAHS_INDEX_DEBOUNCE_S` | `5` | Debounce for automatic reindexing after `write`/`edit` (`0` disables the wait). |
| `ORYA_ORIAHS_INDEX_CACHE_TTL_S` (`ORIAHS_INDEX_CACHE_TTL`) | `3600` | Index result cache TTL. |
| `ORYA_CODE_CHUNKER_ENABLED` | `true` | AST-aware chunking (Python, JS/TS, Go, Rust split by symbol); `false` = one document per file. |
| `ORYA_CODE_CHUNKER_CACHE_TTL_S` | `3600` | Chunk tool result cache TTL. |
| `ORYA_ORIAHS_WAIT_INDEX_ENABLED` | `true` | `oriahs_wait_index` kill-switch. |
| `ORYA_ORIAHS_WAIT_POLL_INTERVAL_S` | `0.5` | `/index/status/{token}` poll interval. |
| `ORYA_ORIAHS_WAIT_TIMEOUT_S` | `60` | Overall wait timeout. |
| `ORYA_ORIAHS_DELETE_ENABLED` | `true` | `oriahs_delete` tool kill-switch. |
| `ORYA_ORIAHS_DELETE_ON_RM_ENABLED` | `true` | Automatic index cleanup after a successful bash `rm`. |
| `ORYA_ORIAHS_DOCID_CACHE_TTL_S` | `3600` | TTL of the `path → doc_id` cache. |
| `ORYA_REINDEX_CODEBASE_ENABLED` | `true` | `reindex_codebase` tool kill-switch. |
| `ORYA_REINDEX_BATCH_SIZE` | `10` | Parallel indexing window / checkpoint granularity. |
| `ORYA_REINDEX_HISTORY_DEPTH` | `1` | Default `HEAD~N..HEAD` commit range. |
| `ORYA_REINDEX_RESUME_ENABLED` | `true` | Resume an interrupted run from cached checkpoints. |
| `ORYA_REINDEX_STATE_CACHE_TTL_S` | `86400` | Checkpoint TTL. |

## MCP clients

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_MCP_SERVER_URL` (`MCP_SERVER_URL`) | `http://localhost:8765` | `oriahs-mcp` HTTP facade URL. |
| `ORYA_MCP_TIMEOUT_S` (`MCP_TIMEOUT`) | `10` | Facade timeout. |
| `ORYA_MCP_MAX_RETRIES` (`MCP_MAX_RETRIES`) | `3` | Facade retry budget. |
| `ORYA_MCP_AUTH_TOKEN` (`MCP_AUTH_TOKEN`) | — | Optional facade Bearer token. |
| `ORYA_MCP_CLIENT_V2` (`MCP_CLIENT_V2`) | `true` | External MCP client kill-switch (registry file/JSON below); the legacy oriahs facade is unaffected. |
| `ORYA_MCP_CONFIG_PATH` | `~/.orya/mcp.json` | External-server registry file (Claude Desktop format). Credentials belong in `${VAR}` placeholders, never inline. |
| `ORYA_MCP_SERVERS` | — | JSON registry override (`{"mcpServers": {...}}`); wins over the file. |
| `ORYA_MCP_OAUTH_ENABLED` | `true` | OAuth 2.1 for HTTP MCP servers (loopback PKCE). |
| `ORYA_MCP_OAUTH_TOKEN_STORE` | `~/.orya/mcp_tokens.json` | Token file (mode 0600). |
| `ORYA_MCP_OAUTH_REDIRECT_PORT` | `8765` | Loopback PKCE callback port. |
| `ORYA_MCP_OAUTH_TIMEOUT_S` | `300` | OAuth flow timeout. |
| `ORYA_MCP_TOOL_TIMEOUT_S` | `30` | Per-tool call timeout. |
| `ORYA_MCP_CALL_MAX_ATTEMPTS` | `2` | Attempts for retryable network errors only. |
| `ORYA_MCP_CIRCUIT_BREAKER_ENABLED` | `true` | Per-server circuit breaker. |
| `ORYA_MCP_CIRCUIT_FAILURES` | `5` | Consecutive failures before open. |
| `ORYA_MCP_CIRCUIT_OPEN_S` | `60` | Open duration before a half-open probe. |
| `ORYA_MCP_MAX_PAYLOAD_BYTES` | `5242880` | Max tool-result payload. |
| `ORYA_MCP_MAX_TOOLS` | `200` | Max tools accepted per server. |
| `ORYA_MCP_TRACE_PROPAGATION_ENABLED` | `true` | Inject W3C `traceparent` + MCP trace headers at the MCP boundary. |

## Observability

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_LANGFUSE_HOST` (`LANGFUSE_HOST`) | — | Langfuse endpoint (or sampler-proxy URL); part of the auto-on triple with both keys. |
| `ORYA_LANGFUSE_PUBLIC_KEY` (`LANGFUSE_PUBLIC_KEY`) | — | Langfuse project public key. |
| `ORYA_LANGFUSE_SECRET_KEY` (`LANGFUSE_SECRET_KEY`) | — | Langfuse project secret key. |
| `ORYA_LANGFUSE_EXPORT_ENABLED` (`LANGFUSE_EXPORT_ENABLED`) | `true` | Exporter kill-switch; `false` keeps spans in-process. |
| `ORYA_LANGFUSE_DIRECT_URL` (`LANGFUSE_DIRECT_URL`) | — | Fail-open direct Langfuse URL when the sampler-proxy is unreachable. |
| `ORYA_OTEL_EXPORTER_OTLP_ENDPOINT` (`OTEL_EXPORTER_OTLP_ENDPOINT`) | — | Generic OTLP collector base; wins over Langfuse host and POSTs `{endpoint}/v1/traces`. |
| `ORYA_LANGSMITH_API_KEY` (`LANGSMITH_API_KEY`) | — | LangSmith (planned). |
| `ORYA_SAMPLER_PROXY_URL` | `http://sampler-proxy:4321` | Sampler-proxy address probed by `/health/sampler-proxy`. |
| `ORYA_AGENT_OBS_ENABLED` (`AGENT_OBS_ENABLED`) | `true` | OryaObservability SDK bridge span emission. |
| `ORYA_AGENT_OBS_GUARDRAIL_ENABLED` (`AGENT_OBS_GUARDRAIL_ENABLED`) | `true` | PII masking of span content (fail-closed without the SDK). |
| `AGENT_OBS_SAMPLER_AUDIT_ENABLED` | `1` | Sampler-proxy audit sink switch (A-17); set `0` to disable the ClickHouse audit trail. |
| `ORYA_LLM_TRACE_ENABLED` | `true` | See [Core LLM settings](#core-llm-settings) — one `llm.call` span per invocation. |
| `ORYA_PERMISSION_AUDIT_ENABLED` | `true` | See [Permissions](#permissions-recovery-and-the-sandbox) — `agent.permission` spans. |
| `PROMETHEUS_URL` | `http://prometheus:9090` | Sampler-proxy Prometheus scrape target. |
| `CLICKHOUSE_OBS_DB` | `observability` | ClickHouse database for audit events. |
| `CLICKHOUSE_USER` / `CLICKHOUSE_PASSWORD` | `clickhouse` | ClickHouse credentials for Langfuse/audit services (override in prod). |
| `CLICKHOUSE_HOST` / `CLICKHOUSE_PORT` / `CLICKHOUSE_DB` | `clickhouse` / `9000` / `observability` | Internal sampler-proxy ClickHouse coordinates (compose defaults). |

## Grafana

| Variable | Default | Description |
| --- | --- | --- |
| `GRAFANA_PORT` | `3001` | Host port for the Grafana service. |
| `GRAFANA_ADMIN_USER` | `admin` | Initial admin user (override in prod). |
| `GRAFANA_ADMIN_PASSWORD` | `admin` | Initial admin password (override in prod). |
| `GRAFANA_ROOT_URL` | `http://localhost:3001` | Public URL for auth redirects. |

## Backup and disaster recovery

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_BACKUP_DIR` | `~/.orya/backups` | Local archive directory for `orya backup`. |
| `ORYA_BACKUP_ENABLED` | `true` | Kill-switch for scheduled/logical backups. |
| `ORYA_BACKUP_RETENTION_DAYS` | `30` | Daily snapshot retention. |
| `ORYA_BACKUP_ARCHIVE_RETENTION_DAYS` | `90` | S3 cold-archive retention. |
| `ORYA_BACKUP_S3_ENABLED` | `false` | Off-site archive upload (needs `AWS_*` credentials). |
| `ORYA_BACKUP_S3_BUCKET` | `orya-backups` | S3 bucket. |
| `ORYA_BACKUP_S3_PREFIX` | `orya` | Key prefix inside the bucket. |
| `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` | — | S3 credentials. |
| `AWS_DEFAULT_REGION` | `auto` | S3 region. |
| `AWS_ENDPOINT_URL` | `http://localhost:9000` | S3 endpoint (MinIO in local compose). |

## UI and ports

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_API_URL` | `http://127.0.0.1:8000` | FastAPI base URL the Chainlit UI calls. |
| `ORYA_CHAINLIT_PORT` (`CHAINLIT_PORT`) | `8001` | Chainlit UI port. |
| `ORYA_NEXTJS_PORT` (`NEXTJS_PORT`) | `3000` | Reserved Next.js UI port. |
| `ORYA_UI_SETTINGS_PATH` | `~/.orya/settings.json` | UI settings file (provider/model/system-prompt overrides). |

## Deployment profile and logging

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_ENV` | `dev` | `dev` or `prod`. `prod` fail-fast requires auth + rate limiting + non-wildcard CORS (validate with `orya config check`). |
| `ORYA_LOG_LEVEL` (`LOG_LEVEL`) | `INFO` | Root log level. |
| `ORYA_CONFIG_PATH` | `~/.orya/config.yaml` | Relocate the user config file. |

## Docker Compose stack

| Variable | Default | Description |
| --- | --- | --- |
| `COMPOSE_PROFILES` | — | `app` = api+chainlit+oriahs-mcp+judge-mcp; `app,observability` = + Langfuse v3 + ClickHouse + MinIO + Prometheus + Grafana + sampler-proxy; unset = infra only (postgres + redis); `backup` = wal-g PITR stack; `lsp-full` = optional language-server sidecar. |
| `ORYA_WORKSPACE` | `.` | Host dir bind-mounted to `/workspace` in the api container. |
| `ORYA_IMAGE` | `ghcr.io/reider85/orya-agent:latest` | Docker image to use (local builds override). |
| `ORYA_POSTGRES_IMAGE` | `orya-agent-postgres:local` | Postgres 16 + wal-g image used by `postgres` and `backup-worker`. |
| `API_PORT` | `8000` | Host port of the compose api service. |
| `CHAINLIT_PORT` | `8001` | Host port of the compose chainlit service. |
| `LANGFUSE_PORT` | `3000` | Host port of the compose Langfuse web UI. |
| `SAMPLER_PROXY_PORT` | `4321` | Host port of the sampler-proxy (OTLP/HTTP). |
| `SAMPLER_METRICS_PORT` | `9095` | Host port of the sampler-proxy `/metrics`. |
| `PROMETHEUS_PORT` | `9090` | Host port for the Prometheus service. |
| `POSTGRES_DB` / `POSTGRES_USER` / `POSTGRES_PASSWORD` | `orya_sessions` / `orya` / `orya_password` | PostgreSQL credentials created by the compose postgres service (fixed values in `docker-compose.yml`). |
| `PGHOST` / `PGPORT` / `PGUSER` / `PGPASSWORD` | `postgres` / `5432` / `orya` / `orya_password` | Connection settings for the `backup-worker` container. |

### Supporting service variables

These configure the Compose support services (Langfuse v3, MinIO, ClickHouse, wal-g, sampler-proxy). They are optional outside the `observability`/`backup` profiles; the defaults are development values and must be overridden for production.

| Variable | Default | Description |
| --- | --- | --- |
| `LANGFUSE_PUBLIC_URL` | `http://localhost:3000` | Public Langfuse URL used for NextAuth redirects (`NEXTAUTH_URL`). |
| `NEXTAUTH_SECRET` | `orya-dev-nextauth-secret-change-me` | Langfuse session signing secret. |
| `LANGFUSE_SALT` | `orya-dev-salt-0123456789abcdef01234567` | Langfuse password/hash salt. |
| `LANGFUSE_ENCRYPTION_KEY` | `0123…cdef` (64 hex chars) | Langfuse v3 encryption key. |
| `LANGFUSE_INIT_ORG_ID` / `LANGFUSE_INIT_ORG_NAME` | `org-orya-agent` / `Orya Agent` | First-boot Langfuse organization provisioning. |
| `LANGFUSE_INIT_PROJECT_ID` / `LANGFUSE_INIT_PROJECT_NAME` | `prj-orya-agent` / `orya-agent` | First-boot Langfuse project provisioning. |
| `LANGFUSE_INIT_PROJECT_PUBLIC_KEY` / `LANGFUSE_INIT_PROJECT_SECRET_KEY` | `${LANGFUSE_PUBLIC_KEY}` / `${LANGFUSE_SECRET_KEY}` | Langfuse project keys created at first boot (mirror the client keys). |
| `LANGFUSE_INIT_USER_EMAIL` / `LANGFUSE_INIT_USER_NAME` / `LANGFUSE_INIT_USER_PASSWORD` | `admin@example.com` / `Admin` / `change-me-admin-password` | First-boot Langfuse admin user. |
| `LANGFUSE_REDIS_AUTH` | — | Redis password for Langfuse (shared Redis in this stack has no password by default). |
| `MINIO_ROOT_USER` / `MINIO_ROOT_PASSWORD` | `minio` / `miniosecret` | MinIO credentials used by Langfuse S3 storage and wal-g backups. |
| `S3_ENDPOINT_URL` / `S3_REGION` | `http://minio:9000` / `auto` | S3-compatible endpoint/region for wal-g/backup-worker (`AWS_ENDPOINT_URL` / `AWS_DEFAULT_REGION`). |
| `WALG_S3_PREFIX` / `WALG_S3_ENDPOINT` | `orya/wal` / `http://minio:9000` | wal-g S3 prefix and endpoint for WAL archive and base backups. |
| `SAMPLER_DOWNSTREAM_URL` | `http://langfuse:3000` | Downstream Langfuse URL for the sampler-proxy. |
| `AGENT_OBS_SAMPLER_MODE` | `proxy` | Sampler-proxy mode (fixed in Compose). |
| `AGENT_OBS_LOG_LEVEL` | `${LOG_LEVEL:-INFO}` | Sampler-proxy log level. |
| `AGENT_OBS_SAMPLER_AUDIT_ENABLED` | `1` | Sampler-proxy ClickHouse audit switch. |
| `SAMPLER_PROXY_PORT_HTTP` / `SAMPLER_PROXY_PORT_GRPC` / `SAMPLER_PROXY_METRICS_PORT` | `4321` / `4320` / `9095` | Internal listener ports of the sampler-proxy container. |
| `SAMPLER_RATE_FILE` | `/shared/sampler_rate.json` | Shared sampler rate-state file. |
| `PYTHONPATH` | `/app` | Python import path set inside the sampler-proxy container. |
| `PROMETHEUS_URL` | `http://prometheus:9090` | Prometheus URL read by the sampler-proxy. |
| `GRAFANA_ADMIN_USER` / `GRAFANA_ADMIN_PASSWORD` | `admin` / `admin` | Grafana admin credentials (`GF_SECURITY_ADMIN_*`). |
| `GRAFANA_ROOT_URL` | `http://localhost:3001` | Grafana public URL (`GF_SERVER_ROOT_URL`). |
| `GF_SECURITY_ADMIN_USER` / `GF_SECURITY_ADMIN_PASSWORD` / `GF_SERVER_ROOT_URL` | compose references | Grafana-native names populated from the `GRAFANA_*` variables. |
| `GF_USERS_ALLOW_SIGN_UP` | `false` | Disable Grafana self-registration in the compose service. |
| `NVD_API_KEY` | — | Optional NVD API key for the CI `pip-audit` job. |

## GitHub Actions hybrid runner

| Variable | Default | Description |
| --- | --- | --- |
| `ORYA_GITHUB_ACTIONS_ENABLED` (`GITHUB_ACTIONS_ENABLED`) | `false` | Master switch for the hybrid-runner monitor. |
| `ORYA_GITHUB_ACTIONS_DEFAULT_MINUTES` (`GITHUB_ACTIONS_DEFAULT_MINUTES`) | `2000` | Monthly minute budget assumed for workflows without an explicit budget. |
| `ORYA_GITHUB_ACTIONS_SWITCH_THRESHOLD` (`GITHUB_ACTIONS_SWITCH_THRESHOLD`) | `0.9` | Usage ratio at which a workflow switches runners. |
| `ORYA_GITHUB_ACTIONS_HEALTH_INTERVAL` (`GITHUB_ACTIONS_HEALTH_INTERVAL`) | `30` | Seconds between workflow health/budget probes. |
| `ORYA_GITHUB_ACTIONS_WORKFLOWS` (`GITHUB_ACTIONS_WORKFLOWS`) | — | Workflow budget entries consumed by the cost store (JSON list). |
| `ORYA_LOCAL_RUNNERS_ENABLED` (`LOCAL_RUNNERS_ENABLED`) | `false` | Allow self-hosted runners as the hybrid-routing target. |
