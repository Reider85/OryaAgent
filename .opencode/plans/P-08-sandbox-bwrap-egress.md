# P-08 — Sandbox: bwrap + egress-filter (EXECUTED)

Источник: `analytics/PROMPT_PRODUCTION.md` (P-08, 2 дня) и `analytics/old/BACKLOG4.md:2054`.

## Девиации от спеки (зафиксированы по решению пользователя)

1. **`auto` — полноценный режим**, а не внутренний флаг: добавлен в `Settings.permission_policy`, `PermissionPolicy`, `build_policy`/`get_policy`, API (`TurnSettings`), UI (settings panel) и CLI.
2. **Windows — Job Objects через ctypes**, а не Windows Sandbox: изоляция процессов, лимиты памяти/процессов/CPU, kill-on-job-close.
3. **Egress — proxy env + deny-rules**, а не iptables/pf: не требует root; whitelist доменов задаётся в настройках, трафик идёт через `ORYA_SANDBOX_PROXY_URL` (или black-hole при пустом списке).

## Инварианты

- `auto` недоступен без доступного sandbox: `build_policy()`/`get_policy()` понижают до `strict` с warning; в prod `prod_warnings()` тоже предупреждает.
- Deny-list и session-allowlist проверяются до режима; в `auto` sensitive-пути (`.ssh`, `.env`, `credentials`, …) всё равно дают `ask`.
- При `ORYA_SANDBOX_ENABLED=false` поведение `bash` не меняется (seam `_execute_subprocess` сохранён, все старые тесты работают).
- `_ProcHandle.cancel()` завершает Job Object целиком; timeout/cancel не оставляют дочерних процессов.

## Файлы

- `app/tools/sandbox.py` (новый) — `SandboxSpec`, `get_sandbox_spec`, `sandbox_capability`, `build_sandbox_argv`, `egress_env`, `WindowsJobObject`, `is_sensitive_path`.
- `app/tools/bash.py` — обёртка argv в `_execute_subprocess`, proxy env в `_build_allowlist_env`, Job Object в `_run_sync_subprocess`/`_ProcHandle`, span `tool.sandbox`.
- `app/core/config.py` — `permission_policy` + `auto`, 7 полей `sandbox_*`, YAML-fallbacks, `prod_warnings`.
- `app/core/permissions.py` — `PERMISSION_MODES`, ветка `auto`, `_resolve_mode` (guard).
- `app/api/sessions.py`, `app/ui/settings.py`, `app/ui/chainlit_app.py`, `app/main.py` (`--sandbox`), `README.md`.

## Проверка

`uv run ruff format` → `make lint` → `uv run pytest`.
