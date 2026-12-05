"""Live web-tools smoke (P-33) — skipped unless explicitly configured.

No live network call happens in the unit suite; these two tests are the
only place where the P-33 tools touch the real internet.
"""

from __future__ import annotations

import json
import os

import pytest

from app.core.config import clear_settings_cache
from app.core.security import UNTRUSTED_CONTENT_END, UNTRUSTED_CONTENT_START
from app.tools import web_fetch, web_search
from tests.integration._helpers import require_env


def _payload(text: str) -> dict:
    body = text.split(UNTRUSTED_CONTENT_START, 1)[1].split(UNTRUSTED_CONTENT_END, 1)[0]
    return json.loads(body.strip())


@require_env("TAVILY_API_KEY")
async def test_web_search_live_tavily(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("ORYA_WEB_SEARCH_PROVIDER", "tavily")
    clear_settings_cache()
    try:
        result = await web_search.ainvoke(
            {"query": "fastapi background tasks", "top_k": 3}
        )
    finally:
        clear_settings_cache()
    data = _payload(result)
    assert data["provider"] == "tavily"
    assert data["results"]
    assert all(item["url"].startswith("http") for item in data["results"])


@require_env("ORYA_WEB_FETCH_LIVE_URL")
async def test_web_fetch_live():
    result = await web_fetch.ainvoke({"url": os.environ["ORYA_WEB_FETCH_LIVE_URL"]})
    assert result.startswith(UNTRUSTED_CONTENT_START)
    assert len(result) > len(UNTRUSTED_CONTENT_START) + len(UNTRUSTED_CONTENT_END)
