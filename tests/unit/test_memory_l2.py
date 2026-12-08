"""P-18: L2 collection contract, OriaHS/MCP payloads and outbox indexing."""

from __future__ import annotations

import json
import os
from typing import Any

import httpx
import pytest

from app.core.config import clear_settings_cache
from app.core.memory.collection import (
    DEFAULT_COLLECTION_NAME,
    load_collection_spec,
)
from app.core.memory.outbox import (
    MemoryOperation,
    MemoryOperationType,
    MemoryOutbox,
)
from app.core.memory.project import current_project
from app.core.oriahs_client import OriaHSClient
from app.core.workspace import workspace_scope
from app.mcp.oriahs_mcp import OriaHSConfig, OriaHSMCPServer


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path):
    for name in list(os.environ):
        if name.startswith(("ORYA_", "ORIAHS_", "MCP_")):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    clear_settings_cache()
    yield
    clear_settings_cache()


def test_current_project_is_default_until_a_project_is_opened(tmp_path):
    """L2 tags must not inherit the API server's cwd (OryaAgent)."""
    assert current_project() == "default"

    project = tmp_path / "OriaAI"
    project.mkdir()
    with workspace_scope(project):
        assert current_project() == "OriaAI"

    assert current_project() == "default"


def test_default_collection_spec_matches_contract():
    spec = load_collection_spec()

    assert spec.name == DEFAULT_COLLECTION_NAME == "agent_memory"
    assert spec.vector_size == 1024
    assert spec.distance == "Cosine"
    assert spec.on_disk_payload is True
    assert spec.payload_fields == (
        "memory_id",
        "type",
        "project",
        "source",
        "created_at",
        "confidence",
    )
    assert spec.global_project == "__global__"


def test_collection_spec_custom_file(tmp_path):
    path = tmp_path / "collections.yaml"
    path.write_text(
        "collections:\n"
        "  - name: custom\n"
        "    vector_size: 768\n"
        "    distance: Dot\n"
        "    on_disk_payload: false\n"
        "    payload_fields: [memory_id, project]\n",
        encoding="utf-8",
    )

    spec = load_collection_spec("custom", path)

    assert spec.vector_size == 768
    assert spec.distance == "Dot"
    assert spec.on_disk_payload is False
    assert spec.payload_fields == ("memory_id", "project")


def test_collection_spec_missing_file_is_non_fatal(tmp_path):
    spec = load_collection_spec("agent_memory", tmp_path / "missing.yaml")
    assert spec.name == "agent_memory"
    assert spec.vector_size == 1024


async def test_search_sends_collection_when_set():
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"hits": []})

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://oriahs.test"
    )
    client = OriaHSClient(
        base_url="http://oriahs.test", tenant_id="tenant-1", http_client=http
    )
    async with http:
        await client.search("past", top_k=5, collection="agent_memory")

    assert seen["collection"] == "agent_memory"
    assert seen["top_k"] == 5


async def test_search_maps_memory_payload_from_attributes():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "score": 0.87,
                        "snippet": "past decision",
                        "attributes": {
                            "memory_id": "dec_001",
                            "project": "__global__",
                            "source": "user_explicit",
                            "created_at": "2026-12-01T00:00:00Z",
                            "confidence": 0.9,
                        },
                    }
                ]
            },
        )

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://oriahs.test"
    )
    client = OriaHSClient(
        base_url="http://oriahs.test", tenant_id="tenant-1", http_client=http
    )
    async with http:
        hits = await client.search("past", collection="agent_memory")

    assert hits[0]["memory_id"] == "dec_001"
    assert hits[0]["project"] == "__global__"
    assert hits[0]["confidence"] == 0.9


async def test_index_memory_posts_contract_payload():
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"doc_id": "doc-1"})

    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://oriahs.test"
    )
    client = OriaHSClient(
        base_url="http://oriahs.test", tenant_id="tenant-1", http_client=http
    )
    async with http:
        result = await client.index_memory(
            "dec_001",
            "we chose MCP",
            [0.1] * 1024,
            payload={
                "memory_id": "dec_001",
                "type": "decision",
                "project": "OryaAgent",
                "source": "user_explicit",
                "created_at": "2026-12-01T00:00:00Z",
                "confidence": 0.9,
            },
            collection="agent_memory",
        )

    assert seen["collection"] == "agent_memory"
    assert seen["external_ref"] == "memory:dec_001"
    assert len(seen["vector"]) == 1024
    assert seen["attributes"]["memory_id"] == "dec_001"
    assert seen["attributes"]["project"] == "OryaAgent"
    assert result["doc_id"] == "doc-1"


async def test_mcp_hybrid_search_forwards_collection_and_project(monkeypatch):
    server = OriaHSMCPServer(OriaHSConfig())
    seen: dict[str, Any] = {}

    class _FakeClient:
        async def search(self, query, **kwargs):
            seen.update(kwargs)
            return []

    server.client = _FakeClient()  # type: ignore[assignment]
    result = await server._call_hybrid_search(
        {
            "query": "past",
            "collection": "agent_memory",
            "project": "OryaAgent",
        }
    )

    assert result.isError is False
    assert seen["collection"] == "agent_memory"
    assert seen["filters"]["project"] == "OryaAgent"


async def test_outbox_l2_disabled_by_default(monkeypatch):
    outbox = MemoryOutbox()
    outbox._sqlite_store = object()
    monkeypatch.setattr(
        "app.core.memory.embeddings.embed_text",
        lambda text: pytest.fail("embed_text must not run when L2 is disabled"),
    )

    op = MemoryOperation(
        MemoryOperationType.INDEX_L2, "s1", {"memory_id": "m1", "content": "x"}
    )
    await outbox._process_batch([op])

    assert op.status.value == "completed"
    assert op.result is None


async def test_outbox_indexes_l2_with_payload(monkeypatch, tmp_path):
    monkeypatch.setenv("ORYA_MEMORY_L2_INDEX_ENABLED", "true")
    monkeypatch.setenv("ORYA_MEMORY_SEARCH_PROJECT", "OryaAgent")
    clear_settings_cache()
    captured: dict[str, Any] = {}

    async def fake_embed(text: str) -> list[float]:
        return [0.25] * 1024

    class _FakeOriaHS:
        async def index_memory(
            self, memory_id, content, embedding, *, payload, collection
        ):
            captured.update(
                memory_id=memory_id,
                content=content,
                embedding=embedding,
                payload=payload,
                collection=collection,
            )
            return {"status": "success"}

    monkeypatch.setattr("app.core.memory.embeddings.embed_text", fake_embed)
    monkeypatch.setattr(
        "app.core.oriahs_client.get_oriahs_client", lambda: _FakeOriaHS()
    )

    outbox = MemoryOutbox()
    outbox._sqlite_store = object()
    op = MemoryOperation(
        MemoryOperationType.INDEX_L2,
        "s1",
        {
            "memory_id": "dec_001",
            "content": "we chose MCP",
            "type": "decision",
            "project": "OryaAgent",
            "source": "user_explicit",
        },
    )
    await outbox._process_batch([op])

    assert captured["memory_id"] == "dec_001"
    assert captured["collection"] == "agent_memory"
    assert captured["payload"]["type"] == "decision"
    assert captured["payload"]["project"] == "OryaAgent"
    assert len(captured["embedding"]) == 1024
    assert op.status.value == "completed"
