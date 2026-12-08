"""UI components (M-15/M-16/M-17, M-24): Chainlit over the FastAPI SSE API."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "on_chat_start": "app.ui.chainlit_app",
    "on_message": "app.ui.chainlit_app",
    "on_new_session": "app.ui.chainlit_app",
    "on_settings_edit": "app.ui.chainlit_app",
    "on_settings_update": "app.ui.chainlit_app",
    "on_switch_session": "app.ui.chainlit_app",
    "ask_permission": "app.ui.interrupt",
    "get_pending_interrupt": "app.ui.interrupt",
    "SessionInfo": "app.ui.sessions",
    "enrich_titles_from_db": "app.ui.sessions",
    "list_sessions": "app.ui.sessions",
    "UISettings": "app.ui.settings",
    "load_settings": "app.ui.settings",
    "save_settings": "app.ui.settings",
    "model_choices": "app.ui.settings",
    "provider_choices": "app.ui.settings",
}

__all__ = [
    # Chainlit handlers
    "on_chat_start",
    "on_message",
    "on_settings_edit",
    "on_settings_update",
    "on_new_session",
    "on_switch_session",
    # Interrupt
    "ask_permission",
    "get_pending_interrupt",
    # Sessions
    "SessionInfo",
    "list_sessions",
    "enrich_titles_from_db",
    # Settings
    "UISettings",
    "load_settings",
    "save_settings",
    "model_choices",
    "provider_choices",
]


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module), name)
