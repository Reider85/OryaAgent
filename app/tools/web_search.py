"""Tool: web_search — search the public web with a configured provider (P-33).

Contract: ``web_search(query, top_k=5) -> str``. Providers are selected by
``ORYA_WEB_SEARCH_PROVIDER`` (``tavily`` | ``brave`` | ``serper`` |
``duckduckgo``). A keyed provider without an API key degrades to
``duckduckgo`` instead of failing the agent loop.

Returns one JSON document ``{query, results: [{title, url, snippet}],
provider}`` framed with the untrusted-content markers, so search snippets
are data, never instructions. Results are cached for 15 minutes.
"""

from __future__ import annotations

import json
import logging
from typing import Annotated, Any
from urllib.parse import parse_qs, urlsplit

import httpx
from bs4 import BeautifulSoup
from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.cache import build_cache_key, from_cache_result, get_cache
from app.core.config import get_settings
from app.core.observability.spans import timed_span
from app.core.security import (
    check_injection,
    injection_warning,
    session_id_from_config,
    wrap_untrusted,
)

logger = logging.getLogger(__name__)

PROVIDERS = ("tavily", "brave", "serper", "duckduckgo")
REQUEST_TIMEOUT_S = 15.0
CACHE_TTL_SECONDS = 900.0
MAX_TOP_K = 10


def _new_client() -> httpx.AsyncClient:
    """HTTP seam; unit tests replace it with a ``MockTransport`` client."""
    return httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S, follow_redirects=True)


async def _request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str | int] | None = None,
    body: dict[str, Any] | None = None,
) -> httpx.Response:
    try:
        async with _new_client() as client:
            response = await client.request(
                method, url, headers=headers, params=params, json=body
            )
            response.raise_for_status()
            return response
    except httpx.HTTPError as exc:
        raise ToolException(f"Search request failed: {exc}") from exc


async def _request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, str | int] | None = None,
    body: dict[str, Any] | None = None,
) -> dict[str, Any]:
    response = await _request(method, url, headers=headers, params=params, body=body)
    try:
        payload = response.json()
    except ValueError as exc:
        raise ToolException(f"Search response is not JSON: {exc}") from exc
    return payload if isinstance(payload, dict) else {}


def _api_key(provider: str) -> str:
    secret = getattr(get_settings(), f"web_search_{provider}_api_key", None)
    return secret.get_secret_value().strip() if secret is not None else ""


def _effective_provider() -> str:
    provider = (get_settings().web_search_provider or "duckduckgo").strip().lower()
    if provider not in PROVIDERS:
        raise ToolException(
            f"Unknown web search provider {provider!r}; expected one of {PROVIDERS}"
        )
    if provider != "duckduckgo" and not _api_key(provider):
        logger.warning("No API key for %s; falling back to duckduckgo", provider)
        return "duckduckgo"
    return provider


def _items(rows: Any, *, title: str, url: str, snippet: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        link = str(row.get(url) or "").strip()
        if not link:
            continue
        result.append(
            {
                "title": str(row.get(title) or "").strip(),
                "url": link,
                "snippet": str(row.get(snippet) or "").strip(),
            }
        )
    return result


def _parse_ddg_html(html: str) -> list[dict[str, str]]:
    """Extract DuckDuckGo HTML results when the instant-answer API is empty."""
    soup = BeautifulSoup(html, "html.parser")
    results: list[dict[str, str]] = []
    for node in soup.select(".result")[: MAX_TOP_K * 2]:
        link = node.select_one("a.result__a")
        if link is None:
            continue
        href = str(link.get("href") or "")
        target = parse_qs(urlsplit(href).query).get("uddg", [href])[0]
        snippet = node.select_one(".result__snippet")
        results.append(
            {
                "title": link.get_text(" ", strip=True),
                "url": target,
                "snippet": snippet.get_text(" ", strip=True) if snippet else "",
            }
        )
    return results


async def _search_tavily(query: str, top_k: int) -> list[dict[str, str]]:
    data = await _request_json(
        "POST",
        "https://api.tavily.com/search",
        body={
            "api_key": _api_key("tavily"),
            "query": query,
            "max_results": top_k,
            "search_depth": "basic",
        },
    )
    return _items(data.get("results"), title="title", url="url", snippet="content")


async def _search_brave(query: str, top_k: int) -> list[dict[str, str]]:
    data = await _request_json(
        "GET",
        "https://api.search.brave.com/res/v1/web/search",
        headers={"X-Subscription-Token": _api_key("brave")},
        params={"q": query, "count": top_k},
    )
    web = data.get("web") or {}
    return _items(
        web.get("results") if isinstance(web, dict) else None,
        title="title",
        url="url",
        snippet="description",
    )


async def _search_serper(query: str, top_k: int) -> list[dict[str, str]]:
    data = await _request_json(
        "POST",
        "https://google.serper.dev/search",
        headers={"X-API-KEY": _api_key("serper")},
        body={"q": query, "num": top_k},
    )
    return _items(data.get("organic"), title="title", url="link", snippet="snippet")


async def _search_duckduckgo(query: str, top_k: int) -> list[dict[str, str]]:
    data = await _request_json(
        "GET",
        "https://api.duckduckgo.com/",
        params={"q": query, "format": "json", "no_html": 1, "no_redirect": 1},
    )
    results: list[dict[str, str]] = []
    abstract_url = str(data.get("AbstractURL") or "")
    if abstract_url and data.get("AbstractText"):
        results.append(
            {
                "title": str(data.get("Heading") or "DuckDuckGo"),
                "url": abstract_url,
                "snippet": str(data.get("AbstractText")),
            }
        )
    for topic in data.get("RelatedTopics") or []:
        nested = topic.get("Topics") if isinstance(topic, dict) else None
        for item in nested if isinstance(nested, list) else [topic]:
            if not isinstance(item, dict):
                continue
            link = str(item.get("FirstURL") or "")
            if link:
                results.append(
                    {
                        "title": str(item.get("Text") or "").split(" - ")[0],
                        "url": link,
                        "snippet": str(item.get("Text") or ""),
                    }
                )
        if len(results) >= top_k:
            break
    if not results:
        response = await _request(
            "GET", "https://html.duckduckgo.com/html/", params={"q": query}
        )
        results = _parse_ddg_html(response.text)
    return results[:top_k]


@tool
async def web_search(
    query: Annotated[str, "Search query for the public web."],
    top_k: Annotated[int, "Maximum number of results (1-10, default 5)."] = 5,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode; carries the tool_call_id for the from_cache marker.",
    ] = None,
) -> str:
    """Search the public web and return ranked results as one JSON document.

    The result is wrapped in [UNTRUSTED_CONTENT_START/END] markers with a
    WARNING line appended when an injection pattern is detected. Use
    ``web_fetch`` to read one of the returned URLs. Results are cached for
    15 minutes.
    """
    session_id = session_id_from_config(getattr(runtime, "config", None))
    effective_top_k = min(max(1, top_k), MAX_TOP_K)
    attrs: dict[str, Any] = {
        "web.provider": _effective_provider(),
        "web.query": query[:200],
        "web.top_k": effective_top_k,
        "web.results_count": 0,
        "web.cache_hit": "false",
        "security.incident": "false",
    }
    with timed_span(
        span_type="tool.web_search", name="tool.web_search", attributes=attrs
    ) as attrs:
        if not query.strip():
            raise ToolException("Query cannot be empty")
        provider = attrs["web.provider"]

        cache = get_cache()
        key = build_cache_key(
            "web_search",
            {"query": query.strip(), "top_k": effective_top_k, "provider": provider},
            0,
        )
        cached = await cache.get(key)
        if cached is not None:
            attrs["web.cache_hit"] = "true"
            return from_cache_result(
                cached,
                name="web_search",
                tool_call_id=None if runtime is None else runtime.tool_call_id,
            )

        if provider == "tavily":
            results = await _search_tavily(query, effective_top_k)
        elif provider == "brave":
            results = await _search_brave(query, effective_top_k)
        elif provider == "serper":
            results = await _search_serper(query, effective_top_k)
        else:
            results = await _search_duckduckgo(query, effective_top_k)
        results = results[:effective_top_k]
        attrs["web.results_count"] = len(results)

        raw = json.dumps(
            {"query": query, "results": results, "provider": provider},
            ensure_ascii=False,
        )
        pattern = check_injection(raw, source="tool.web_search", session_id=session_id)
        attrs["security.incident"] = "true" if pattern else "false"
        rendered = wrap_untrusted(raw)
        if pattern:
            rendered += f"\n[{injection_warning(pattern)}]"
        await cache.set(key, rendered, ttl=CACHE_TTL_SECONDS)
        return rendered
