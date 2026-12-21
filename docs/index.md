# OryaAgent Documentation

**Self-hosted AI coding agent with long-term memory, a web UI and 30+ LLM providers.**

FastAPI · LangGraph · Chainlit · PostgreSQL · Redis

[![GitHub stars](https://img.shields.io/github/stars/Reider85/OryaAgent?style=social)](https://github.com/Reider85/OryaAgent/stargazers)

## Start here

<div class="grid cards" markdown>

- :material-rocket-launch: **[Quick start](#quick-start)** — clone, install and open the web UI in five minutes
- :material-book-open-variant: **[Full guide](README_FULL.md)** — architecture, agent loop, tools, memory, security, observability, API and deployment
- :material-tune: **[Environment variables](env.md)** — every `ORYA_*` knob with defaults
- :material-shield-check: **[Disaster recovery](DR.md)** — backup, restore and RTO/RPO targets

</div>

## Quick start

```bash
git clone https://github.com/Reider85/OryaAgent.git
cd OryaAgent
uv sync                  # install dependencies
docker compose up -d     # postgres + redis
make dev                 # API on :8000
make ui                  # web UI on :8001  ← open http://localhost:8001
```

Or bring everything up with one command:

=== "Linux / macOS / Git Bash"

    ```bash
    scripts/start.sh
    ```

=== "Windows"

    ```powershell
    scripts\start.ps1
    ```

> [!TIP]
> You need an API key for your provider (e.g. `ORYA_LLM_API_KEY` in `.env`) — or point
> the agent at a local Ollama / LM Studio / vLLM server.

## What you get

- **A real agent loop** — LangGraph state machine with streaming SSE output, failure recovery and an interrupt-driven permission gate on every destructive operation.
- **Long-term memory** — six Markdown files with atomic writes, background compaction and hybrid lexical + semantic search.
- **30+ LLM providers** — Anthropic, OpenAI, Gemini, Grok, DeepSeek, Qwen, GLM/Z.AI, Kimi, OpenRouter, Ollama, vLLM and more, defined in YAML.
- **Web UI out of the box** — Chainlit chat with sessions, provider/model pickers, approval dialogs and slash commands.
- **Cost control** — daily USD budgets, automatic model degrade, tiered routing and prompt caching.
- **Production-grade security** — JWT auth, rate limiting, row-level security, prompt-injection detection, encrypted session logs and a bash sandbox.
- **Full observability** — Langfuse, Grafana, Prometheus, ClickHouse and PII masking.
- **One command up** — Docker Compose profiles from dev-infra to the full stack.

## Support the project

If OryaAgent is useful to you, please [star the repo](https://github.com/Reider85/OryaAgent/stargazers)
— it helps other developers find it. Issues, discussions and PRs are welcome.

[Back to the landing page](../index.html){ .md-button }
[GitHub repository](https://github.com/Reider85/OryaAgent){ .md-button .md-button--primary }
