# P-33 — Web tools: web_search / web_fetch

> Spec: `analytics/PROMPT_PRODUCTION.md` §24.6 (974–1004), дубль `PROMPT_GAPS_CONNECTORS.md` §4.6. Dependencies: нет.

## Decisions

1. `web_search` supports `tavily|brave|serper|duckduckgo`; missing key for a keyed provider falls back to `duckduckgo` and reports the effective provider in JSON.
2. `web_fetch` uses `beautifulsoup4` + `markdownify` for HTML→markdown, removes script/style/nav/footer, prefers `<main>`/`<article>`, caps output at 20K chars, 15 s timeout and 2 MB body cap.
3. `validate_url()` in `app/tools/_validators.py` is async (DNS resolution via `asyncio.to_thread`), rejects non-http(s), credentials, private/loopback/link-local/reserved IPs, re-resolves before every request and re-validates every redirect.
4. Empty `ORYA_WEB_FETCH_ALLOWLIST` = unrestricted; non-empty = only listed hosts bypass the human node; others get `ask` with `no_persist=True` (per-turn approval only).
5. Both tools are read-only, cached for 15 min via `get_cache()` and appended to both `get_tools()` registries; the canonical six-tool prefix never moves.

## Implementation

- `pyproject.toml` / `uv.lock`: `beautifulsoup4`, `markdownify`.
- `app/tools/web_search.py`, `app/tools/web_fetch.py` (new).
- `app/tools/_validators.py`: `validate_url()` / `validate_redirect()` / `assert_public_ip()`.
- `app/tools/__init__.py`, `app/core/tools/__init__.py`, `app/core/tools.py`: re-export + registration.
- `app/core/config.py`, `README.md`, `.env.example`, `tests/unit/test_config.py`: settings + env docs.
- `app/core/permissions.py`: read-only allow rules + domain exception branch.
- `tests/integration/test_tools_integration.py`: `EXPECTED_NAMES` / `EXPECTED_REQUIRED_ARGS`.
- Tests: `tests/unit/test_web_tools.py` (mocked HTTP only), `tests/integration/test_web_tools_live.py` (infra-conditional).

## Verification

`uv run ruff format .` → `make lint` → targeted pytest → full `uv run pytest`.
