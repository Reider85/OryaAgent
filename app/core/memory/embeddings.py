"""Optional embedding seam for L2 indexing (P-18).

bge-m3 is not a hard dependency: without ``ORYA_MEMORY_EMBEDDING_URL`` the
seam returns ``None`` and the outbox skips L2 gracefully. Tests monkeypatch
this one function instead of an HTTP server.
"""

from __future__ import annotations

import logging

import httpx

from app.core.config import get_settings

logger = logging.getLogger(__name__)


async def embed_text(text: str) -> list[float] | None:
    """Embed ``text`` through the configured HTTP endpoint, or return None."""
    settings = get_settings()
    url = settings.memory_embedding_url
    if not url or not text.strip():
        return None
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            response = await client.post(url, json={"text": text})
            response.raise_for_status()
            body = response.json()
        vector = body.get("embedding") if isinstance(body, dict) else None
        vector = vector or (body.get("vector") if isinstance(body, dict) else None)
        if not isinstance(vector, list):
            return None
        return [float(value) for value in vector]
    except Exception as exc:  # graceful degradation — L1 stays authoritative
        logger.warning("Embedding endpoint unavailable: %s", exc)
        return None
