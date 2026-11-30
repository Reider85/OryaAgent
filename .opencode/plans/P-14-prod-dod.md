# P-14 — PROD DoD integration test (расширенный)

> Ticket: P-14 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:134`, detailed spec `analytics/old/BACKLOG4.md:2166-2171`, `analytics/old/BACKLOG5.md:1085-1089`) | Estimate: 4 часа | Status: executed

## Spec summary

- `tests/e2e/test_prod_dod.py` — сквозной DoD-прогон реализованных PROD-тикетов `P-00..P-13` плюс extended-проверки из BACKLOG5 (speculative prefetch P-16, streaming partial P-17) и v7 power-features (`P-20..P-26`), перечисленные в неделе 9 `PROMPT_PRODUCTION.md:587`.
- DoD-чеклист собран из `analytics/old/ROADMAP4.md:554-564`, `ROADMAP5.md:594-605`, `ROADMAP6.md:417-433`, `analytics/ROADMAP.md:470-486` и exit-criteria `PROMPT_PRODUCTION.md:590-600`.

## Decisions & deviations

- **Test-only ticket:** продакшн-код не меняется. HEAD репозитория — `P-13`; `P-16/P-17` и `P-20..P-26` ещё не реализованы, поэтому их DoD-проверки оформлены как `pytest.mark.skipif` с явно указанным тикетом в причине и активируются, когда соответствующие модули появятся.
- **Structural + tolerant NFR:** p95-латентности, pass-rate и cache-hit rate — целевые метрики, а не hard-ассерты (в e2e-тестах нет инфраструктуры и реальной модели). Проверяется наличие метрик/спанов/эндпоинтов/фреймов и поведение деградации, а не числа.
- **No infra:** ни PostgreSQL, ни Redis, ни LLM-ключи. Все провайдеры — in-memory/fake seam; общий `client` из `tests/conftest.py`.
- **Изоляция состояния:** autouse-фикстура чистит `ORYA_*` + смежные env, `chdir(tmp_path)`, сбрасывает `clear_settings_cache()` и процессные счётчики (span buffer, experiment/epoch/migration/shadow/chaos stats) до и после теста.
- **`get_tools()`:** в текущем дереве 22 инструмента (AGENTS.md устарел); DoD проверяет фиксированный порядок первых шести и наличие `oriahs_*`-инструментов, а не весь список.

## Files

New:
- `tests/e2e/test_prod_dod.py`.
- `.opencode/plans/P-14-prod-dod.md`.

Updated: none.

## Verification

```powershell
uv run ruff format tests/e2e/test_prod_dod.py
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/e2e/test_prod_dod.py -q
uv run pytest tests/unit tests/e2e tests/smoke -q
```

Существующий WIP (нетрекинг `contracts.py`/`notifications.py`, изменённый `memory_l1.db`) не трогается.

## DoD

- Сквозной прогон `P-00..P-13`: health/ready, tool-registry + SSE progress, tenant isolation, A/B, sandbox, epoch, LLM-migration, shadow-traffic, chaos, backup/DR, `/metrics`.
- Extended-проверки P-16/P-17 и P-20..P-26 присутствуют и пропускаются с внятной причиной до реализации фич.
- Деградация не всплывает пользователю как `error` — проверяется на SSE-ходе.
- `format → lint → test` зелёные.

## Commit message

`P-14: extended PROD DoD integration test (P-00..P-13 + forward-ready checks)`

(Only commit on explicit user request.)
