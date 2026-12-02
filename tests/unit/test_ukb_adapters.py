"""Unit tests for P-25 — UKB hybrid/lexical fallback adapters."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from app.core.config import clear_settings_cache
from app.core.retrieval.models import (
    LexicalSearchUnavailableError,
    RerankUnavailableError,
    VectorStoreUnavailableError,
)
from app.core.ukb.router import UKBRouter


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    for name in list(os.environ):
        if name.startswith("ORYA_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    yield
    clear_settings_cache()


class FakeOriaHS:
    def __init__(self, fails: bool = False):
        self.fails = fails
        self.calls: list[dict[str, Any]] = []

    async def search(self, query: str, **kwargs: Any) -> list[dict[str, Any]]:
        self.calls.append({"query": query, **kwargs})
        if self.fails:
            raise OSError("down")
        return [
            {
                "content": "body",
                "path": "app/foo.py",
                "score": 0.75,
                "tenant_id": "t",
            }
        ]


class FakeSQLite:
    def __init__(self, fails: bool = False):
        self.fails = fails
        self.calls: list[str] = []

    async def search_memories(
        self, session_id: str, query: str, limit: int = 10, offset: int = 0
    ) -> list[dict[str, Any]]:
        self.calls.append(session_id)
        if self.fails:
            raise OSError("fts5 down")
        return [
            {
                "id": "mem-1",
                "session_id": session_id,
                "content": "remember this",
                "relevance_score": -0.5,
            }
        ]


async def test_hybrid_search_maps_hits(monkeypatch: pytest.MonkeyPatch):
    client = FakeOriaHS()
    monkeypatch.setattr("app.core.oriahs_client.get_oriahs_client", lambda: client)
    chunks = await UKBRouter().hybrid_search(
        "how to refactor", rerank=True, top_k=7, filters={"project": "x"}
    )
    assert client.calls[0]["rerank"] is True
    assert client.calls[0]["top_k"] == 7
    assert chunks[0].content == "body"
    assert chunks[0].source == "app/foo.py"
    assert chunks[0].score == 0.75


async def test_hybrid_search_rerank_failure_maps_to_typed_error(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "app.core.oriahs_client.get_oriahs_client", lambda: FakeOriaHS(fails=True)
    )
    with pytest.raises(RerankUnavailableError):
        await UKBRouter().hybrid_search("how to refactor", rerank=True)


async def test_hybrid_search_vector_failure_maps_to_typed_error(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "app.core.oriahs_client.get_oriahs_client", lambda: FakeOriaHS(fails=True)
    )
    with pytest.raises(VectorStoreUnavailableError):
        await UKBRouter().hybrid_search("how to refactor", rerank=False)


async def test_lexical_search_dedups_and_maps_score(
    monkeypatch: pytest.MonkeyPatch,
):
    store = FakeSQLite()
    monkeypatch.setattr(
        "app.core.memory.sqlitestore.get_sqlite_store", lambda: _ready(store)
    )
    chunks = await UKBRouter().lexical_search("remember", session_id="s1", top_k=3)
    assert store.calls == ["s1", "global"]
    assert len(chunks) == 1
    assert chunks[0].source == "memory.lexical"
    assert chunks[0].metadata["memory_id"] == "mem-1"
    assert chunks[0].score == 1.0


async def _ready(store: FakeSQLite) -> FakeSQLite:
    return store


async def test_lexical_failure_maps_to_typed_error(
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(
        "app.core.memory.sqlitestore.get_sqlite_store",
        lambda: _ready(FakeSQLite(fails=True)),
    )
    with pytest.raises(LexicalSearchUnavailableError):
        await UKBRouter().lexical_search("remember")
