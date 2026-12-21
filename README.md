<div align="center">

# OryaAgent

**Self-hosted AI coding agent with long-term memory, a web UI and 30+ LLM providers.**

FastAPI · LangGraph · Chainlit · PostgreSQL · Redis

[![CI](https://github.com/Reider85/OryaAgent/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/Reider85/OryaAgent/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/Reider85/OryaAgent?include_prereleases=false&sort=semver)](https://github.com/Reider85/OryaAgent/releases)
[![Python](https://img.shields.io/badge/Python-3.11%20%7C%203.12%20%7C%203.13%20%7C%203.14-blue.svg)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/badge/Code%20style-Ruff-000.svg)](https://docs.astral.sh/ruff/)
[![GitHub stars](https://img.shields.io/github/stars/Reider85/OryaAgent?style=social)](https://github.com/Reider85/OryaAgent/stargazers)
[![Docs](https://img.shields.io/badge/docs-GitHub%20Pages-blue.svg)](https://reider85.github.io/OryaAgent/docs/)

![OryaAgent demo](assets/demo.gif)

[Website](https://reider85.github.io/OryaAgent/) · [Quick start](#-quick-start) · [Full guide](docs/README_FULL.md) · [Docs site](https://reider85.github.io/OryaAgent/docs/) · [ENV.md](ENV.md) · [Why OryaAgent?](#-why-oryaagent)

</div>

---

## ✨ What you get

- 🤖 **A real agent loop** — LangGraph state machine with streaming SSE output, automatic failure recovery and an interrupt-driven permission gate on every destructive operation
- 🧠 **Long-term memory** — six Markdown files (project, learned facts, preferences, decisions…) with atomic writes, background compaction and hybrid lexical + semantic search; the agent *remembers you* across sessions
- 🔌 **30+ LLM providers, one YAML seam** — Anthropic, OpenAI, Gemini, Grok, DeepSeek, Qwen, GLM/Z.AI, Kimi, OpenRouter, Ollama, vLLM… plus one-command import from aider / continue / cline / opencode
- 🖥️ **Web UI out of the box** — Chainlit chat with session management, provider/model pickers, approve/deny dialogs and slash commands (`/review`, `/plan`, `/explain`, `/audit`…)
- 💰 **Cost control** — per-user daily USD budgets with automatic model degrade (70/90/100%), tiered routing and provider-native prompt caching
- 🛡️ **Production-grade security** — bearer-JWT auth, rate limiting, multi-tenant row-level security, prompt-injection detection, session-log encryption at rest, OS-level bash sandbox
- 📊 **Full observability** — Langfuse traces, Grafana dashboards, Prometheus metrics, ClickHouse audit trail, PII masking
- 🐳 **One command up** — `scripts/start.sh` brings up everything; Docker Compose profiles scale from dev-infra to the full app + observability stack

## 🆚 Why OryaAgent?

| | OryaAgent | aider | continue | cline | opencode |
| --- | --- | --- | --- | --- | --- |
| Self-hosted, no telemetry | ✅ | ✅ | ❌ | ❌ | ❌ |
| Long-term memory | ✅ 6 MD files | ❌ | ⚠️ | ❌ | ❌ |
| Web UI (no IDE lock-in) | ✅ Chainlit | ❌ | ✅ VSCode | ✅ VSCode | ❌ |
| Permission gate on destructive ops | ✅ | ❌ | ⚠️ | ✅ | ❌ |
| 30+ LLM providers | ✅ | ✅ | ✅ | ✅ | ✅ |
| Cost-aware routing & budgets | ✅ | ❌ | ❌ | ❌ | ❌ |
| Tiered model routing | ✅ | ❌ | ❌ | ❌ | ❌ |
| Built-in observability stack | ✅ | ❌ | ❌ | ❌ | ❌ |

## 🚀 Quick start

```bash
git clone https://github.com/Reider85/OryaAgent.git
cd OryaAgent
uv sync                  # install dependencies
docker compose up -d     # postgres + redis
make dev                 # API on :8000
make ui                  # web UI on :8001  ← open http://localhost:8001
```

**Or everything in one command** (deps → docker → migrations → API → UI, with health-gated waits):

```bash
scripts/start.sh                 # Linux / macOS / Git Bash
scripts\start.ps1                # Windows
```

**Or just pull the image:**

```bash
docker run --rm -p 8000:8000 -p 8001:8001 ghcr.io/reider85/orya-agent:latest
```

Stopping is just as easy: `scripts/stop.sh` (or `scripts\stop.ps1`) tears down the local processes *and* the whole container stack. All start/stop flags, logs and ports are documented in the [full guide](docs/README_FULL.md#starting-and-stopping-the-project).

> [!TIP]
> You need an API key for your provider (e.g. `ORYA_LLM_API_KEY` in `.env`) — or point the agent at a local Ollama / LM Studio / vLLM server. Every knob is described in [ENV.md](ENV.md).

## 📚 Documentation

| Doc | What's inside |
| --- | --- |
| [Full guide](docs/README_FULL.md) | Architecture, the agent loop, tools, memory, security, observability, cost management, API reference, deployment, **starting & stopping in detail** |
| [ENV.md](ENV.md) | Every environment variable, grouped by purpose, with defaults |
| [Disaster recovery](docs/DR.md) | Backup & restore procedures, RTO/RPO targets |
| [Contributing](CONTRIBUTING.md) | Conventions, tests, CI gates |
| [Roadmap](docs/README_FULL.md#roadmap--phases) | Phase-by-phase progress (MVP ✅, ALPHA ✅, PROD 🔄, BETA 📋) |

## ⭐ Support the project

If OryaAgent is useful to you, please **star the repo** — it helps other developers find it. Issues, discussions and PRs are welcome!

<div align="center">

**[⭐ Star on GitHub](https://github.com/Reider85/OryaAgent/stargazers)** ·
**[🐞 Report a bug](https://github.com/Reider85/OryaAgent/issues)** ·
**[💡 Request a feature](https://github.com/Reider85/OryaAgent/issues)**

</div>

---

MIT License © OryaAgent Team
