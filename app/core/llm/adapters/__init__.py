"""Provider adapters for the LLM seam.

Each adapter builds a ``BaseChatModel`` for one code-path:
- ``anthropic`` / ``openai`` / ``google_genai`` -> langchain ``init_chat_model``
  with the native partner package.
- ``openai_compat`` -> ``ChatOpenAI(base_url=...)`` — universal path used by
  all Chinese providers, aggregators and local servers.

Business logic must never import partner packages directly — only via
``app.core.llm.get_llm()``.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS = {
    "build_anthropic": "app.core.llm.adapters.anthropic",
    "build_gemini": "app.core.llm.adapters.gemini",
    "build_health_url": "app.core.llm.adapters.local",
    "build_openai_compat": "app.core.llm.adapters.openai_compat",
    "check_health": "app.core.llm.adapters.local",
}

__all__ = [
    "build_anthropic",
    "build_gemini",
    "build_health_url",
    "build_openai_compat",
    "check_health",
]


def __getattr__(name: str) -> Any:
    module = _EXPORTS.get(name)
    if module is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(module), name)
