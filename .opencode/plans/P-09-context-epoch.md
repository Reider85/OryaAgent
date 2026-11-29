# P-09 — Context Epoch (EXECUTED)

Источник: `analytics/PROMPT_PRODUCTION.md:129` (P-09, 1 день), детальная спека
`analytics/old/BACKLOG4.md:2073-2088`, ADR-0007 (prompt-cache-first layout) и
ADR-0010 (background compaction).

## Девиации от спеки

1. **Инвалидация через общий tool-cache seam**, а не отдельный Redis-ключ:
   epoch-состояние и стабильный префикс хранятся в `get_cache()` (Redis или
   MemoryCache); для удаления старых префиксов используется существующий
   `cache.invalidate(path)` с синтетическим путём `orya:epoch:{thread_id}`.
   Миграций БД нет.
2. **Без фонового summarizer'а**: ADR-0010 описывает background compactor как
   отдельную подсистему; P-09 по спеке — «инвалидация контекст-кэша по эпохе»,
   поэтому реализованы fingerprint, генерации и инвалидация, а генерация
   mid-conversation summary остаётся за B-24/M-27 (уже существуют DFC и
   MD-compactor).
3. **Live-подключение без изменения графа**: эпоха резолвится асинхронно до
   сборки графа в `sessions.py`, а `build_system_prompt()` читает эпоху из
   ContextVar. Сигнатура `system_prompt_fn(state, tools)` и вызовы
   `_build_graph_or_raise` не изменились — P-07 variant-marker работает как
   раньше.
4. **Динамический git-status вынесен в конец промпта**: раньше он входил в
   «кэшируемый» `project_context_block`, что ломало бы provider-cache по
   ADR-0007. `project_context_block()` сохранён для обратной совместимости;
   новый `build_stable_prefix()` используется epoch-путём и A-19.
5. **Имена метрик**: в спеке нет имён метрик epoch — выбраны
   `orya_context_epoch_total{reason}`, `orya_prompt_cache_hits_total`,
   `orya_prompt_cache_misses_total`, `orya_prompt_cache_hit_rate`
   (ARCHITECT.md:1644 упоминает только `orya_prompt_cache_hit_rate`).

## Инварианты

- Эпоха меняется только на границе хода; внутри хода пересчитывается только
  dynamic tail, стабильный префикс берётся из кэша. Причины: `prompt_version`, `tools`, `skills`,
  `memory`, `manual`, `initial`.
- `ORYA_CONTEXT_EPOCH_ENABLED=false` возвращает прежний путь
  `build_system_prompt()` без epoch-атрибутов и без новых ключей кэша.
- Все обращения к кэшу/skills fail-open: ошибка логируется, но ход не падает.
- `llm.call` получает `context.epoch`, `context.epoch_reason`,
  `context.epoch_generation`, `llm.call.cache_hit` через тот же ContextVar
  мост, что и `tcp.*` в A-20.

## Файлы

- `app/core/epoch.py` (новый) — `ContextEpoch`, `TurnEpoch`, fingerprint,
  `ContextEpochManager`, `prepare_turn_epoch`, `epoch_span_context`, stats.
- `app/core/prompt.py` — `PROMPT_SCHEMA_VERSION`, `stable_project_context_block`,
  `dynamic_context_block`, `build_stable_prefix`, epoch-aware
  `build_system_prompt`.
- `app/core/llm/prompt_cache.py` (A-19) — epoch в ключе префикса, регистрация
  префикса для инвалидации, рабочая `invalidate_prefix`, span-атрибуты.
- `app/core/llm/tracing.py` — `_attach_epoch`.
- `app/api/sessions.py` — `_prepare_turn_epoch`, биндинг эпохи на JSON/SSE ход.
- `app/core/config.py` — `context_epoch_enabled`, `context_epoch_prompt_version`.
- `app/api/metrics.py` — P-09 Prometheus-серии.
- `README.md`, `.env.example` — env-таблицы и roadmap-маркер.
- `.opencode/plans/P-09-context-epoch.md` (этот файл).

## Проверка

```powershell
uv run ruff format .
uv run ruff check .
uv run ruff format --check .
uv run pytest tests/unit/test_epoch.py tests/unit/test_prompt_cache_layout.py tests/unit/test_prompt.py tests/unit/test_llm_tracing.py tests/unit/test_api_metrics.py tests/unit/test_api_sessions.py -q
uv run pytest
```

`test_prompt.py::test_tool_descriptions_include_all_tools` — известный
pre-existing BETA-прова́л (group_tools_by_capability не знает тестовые
инструменты `echo`/`add`), к P-09 отношения не имеет.
