# P-15 — Monitoring dashboards (Grafana)

> Ticket: P-15 (v6 PROD baseline, `analytics/PROMPT_PRODUCTION.md:135`, detailed spec `analytics/old/BACKLOG4.md:2175-2186`, `analytics/old/BACKLOG5.md:1091-1092`) | Estimate: 1 день | Status: executed

## Spec summary

- Четыре Grafana-дашборда: throughput, latency, cost, errors (`BACKLOG4` Goal).
- Provisioning-JSON, не ручной импорт (`PROMPT_PRODUCTION.md:135`, forbidden pattern в `:143`).
- Зависимости A-04 (health) и P-07 (A/B) уже реализованы; Grafana-сервиса и provisioning в репозитории не было.

## Decisions & deviations

- **Сервис Grafana добавлен** в `docker-compose.yml` под профилем `observability` (`grafana/grafana:12.2.0`, порт `${GRAFANA_PORT:-3001}`, healthcheck, `depends_on: prometheus: service_healthy`), иначе provisioning-файлы никуда не монтируются.
- **Раскладка:** 4 JSON-файла лежат в `grafana/provisioning/dashboards/` — внутри предложенного BACKLOG4 `grafana/provisioning/`, но в отдельной папке, как требует стандартный file-провайдер Grafana; YAML-провайдеры лежат на уровень выше, чтобы не читались как дашборды.
- **Починка скрапинга вошла в тикет:** `deploy/prometheus/prometheus.yml` имел невалидный `static_configs` (список строк) и закомментированный джоб `api`; без исправления и включения `api:8000/metrics` панели были бы пустыми.
- **Минимум новых метрик вместо «декоративных» панелей:** в `/metrics` не было throughput/latency/error-rate семейств.
 Добавлены три семейства из уже finalized-спанов через новый агрегатор `app/core/observability/span_metrics.py`, feed из `_finalize` (never-raising): `orya_agent_spans_total{span_type,status}`, `orya_agent_span_duration_ms_avg/max{span_type}`. Остальные панели используют существующие `orya_*` метрики (cost, cache, experiment, shadow, langfuse, injection, backup).
- **Без новых Settings-полей:** Grafana-настройки живут только в compose/.env.example, поэтому reflection-тест `tests/unit/test_readme.py` не ломается.
- WIP (`contracts.py`/`notifications.py`, изменённый `memory_l1.db`) не трогается.

## Files

New:
- `app/core/observability/span_metrics.py`
- `grafana/provisioning/datasources.yml`
- `grafana/provisioning/dashboards.yml`
- `grafana/provisioning/dashboards/orya-throughput.json`
- `grafana/provisioning/dashboards/orya-latency.json`
- `grafana/provisioning/dashboards/orya-cost.json`
- `grafana/provisioning/dashboards/orya-errors.json`
- `tests/unit/test_span_metrics.py`
- `tests/unit/test_grafana_provisioning.py`
- `.opencode/plans/P-15-grafana-dashboards.md`

Updated:
- `app/core/observability/spans.py` (feed aggregator in `_finalize`)
- `app/api/metrics.py` (`_render_span_metrics`, endpoint composition, docstrings)
- `deploy/prometheus/prometheus.yml`
- `docker-compose.yml` (grafana service + `grafana_data` volume)
- `.env.example`, `README.md`
- `tests/unit/test_api_metrics.py`, `tests/unit/test_docker_compose.py`

## Verification

```powershell
uv run ruff format app/core/observability/span_metrics.py app/core/observability/spans.py app/api/metrics.py tests/unit/test_span_metrics.py tests/unit/test_api_metrics.py tests/unit/test_grafana_provisioning.py tests/unit/test_docker_compose.py
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_span_metrics.py tests/unit/test_api_metrics.py tests/unit/test_grafana_provisioning.py tests/unit/test_docker_compose.py -q
uv run pytest tests/unit tests/e2e tests/smoke -q
docker compose --profile observability config -q
```

## DoD

- 4 дашборда валидны, уникальны по uid, файл-провайдер монтируется в контейнер, ручной импорт не нужен.
- Все PromQL-выражения ссылаются только на метрики, реально экспортируемые `/metrics`.
- Prometheus валиден и скрейпит `sampler-proxy:9095` + `api:8000`.
- span-счётчики/латентность гарантированно появляются в `/metrics` при finalize спана.
- `format → lint → test` зелёные.

## Commit message

`P-15: Grafana provisioning — throughput/latency/cost/errors dashboards + span metrics`

(Only commit on explicit user request.)
