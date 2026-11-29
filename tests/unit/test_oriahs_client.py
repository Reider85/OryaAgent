"""Unit tests for P-00 — the shared OriaHS HTTP client and fresh REST contract."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import httpx
import pytest

from app.core.cache import MemoryCache, set_cache
from app.core.config import clear_settings_cache
from app.core.oriahs_client import (
    ORIAHS_FALLBACK_MESSAGE,
    OriaHSClient,
    OriaHSHealth,
)
from app.core.oriahs_docids import get_doc_ids


@pytest.fixture
def isolated_config(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/config like every settings-touching test (AGENTS.md)."""
    for name in list(os.environ):
        if (
            name.startswith("ORYA_")
            or name.startswith("ORIAHS_")
            or name.startswith("MCP_")
        ):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    yield
    clear_settings_cache()


def _client(handler) -> tuple[httpx.AsyncClient, OriaHSClient]:
    """Build an injected-client pair; the transport owns no real socket."""
    http = httpx.AsyncClient(
        transport=httpx.MockTransport(handler), base_url="http://oriahs.test"
    )
    return http, OriaHSClient(
        base_url="http://oriahs.test", tenant_id="tenant-1", http_client=http
    )


async def test_health_ready_ok():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.url.path)
        return httpx.Response(
            200, json={"status": "ready", "checks": {"postgres": "ok"}}
        )

    http, client = _client(handler)
    async with http:
        result = await client.health()

    assert seen == ["/health/ready"]
    assert result.ok is True
    assert result.status == "ready"
    assert result.checks == {"postgres": "ok"}
    assert result.latency_ms >= 0
    assert result.error is None


async def test_health_503_is_degraded_not_an_exception():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            503, json={"status": "degraded", "checks": {"qdrant": "fail"}}
        )

    http, client = _client(handler)
    async with http:
        result = await client.health()

    assert isinstance(result, OriaHSHealth)
    assert result.ok is False
    assert result.status == "unavailable"
    assert result.error == "HTTP 503"


async def test_health_transport_error_is_swallowed():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("backend down")

    http, client = _client(handler)
    async with http:
        result = await client.health()

    assert result.ok is False
    assert "backend down" in (result.error or "")


async def test_search_uses_fresh_schema_and_maps_hits():
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["path"] = request.url.path
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "doc_id": "abc",
                        "score": 0.91,
                        "title": "app/main.py",
                        "snippet": "def main(): pass",
                        "attributes": {"path": "app/main.py", "type": "python"},
                    }
                ]
            },
        )

    http, client = _client(handler)
    async with http:
        results = await client.search("main", top_k=5, filters={"language": "py"})

    assert captured["path"] == "/search"
    body = captured["body"]
    assert body["tenant_id"] == "tenant-1"
    assert body["query"] == "main"
    assert body["top_k"] == 5
    assert body["filters"] == {"language": "py"}
    assert body["fusion"] == "rrf"
    assert body["rerank"] is True
    assert body["explain"] is False
    assert body["timeout_ms"] == 5000
    assert "mode" not in body
    assert len(results) == 1
    assert results[0] == {
        "rank": 1,
        "score": 0.91,
        "path": "app/main.py",
        "line": None,
        "content": "def main(): pass",
        "type": "python",
        "doc_id": "abc",
    }


async def test_search_accepts_legacy_results_shape():
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "results": [
                    {
                        "score": 0.75,
                        "path": "legacy.py",
                        "content": "old shape",
                        "type": "function",
                    }
                ]
            },
        )

    http, client = _client(handler)
    async with http:
        results = await client.search("legacy")

    assert results[0]["path"] == "legacy.py"
    assert results[0]["content"] == "old shape"
    assert results[0]["type"] == "function"


async def test_index_file_sends_required_fields(
    isolated_config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    clear_settings_cache()
    path = tmp_path / "sample.py"
    path.write_text("print('ok')\n", encoding="utf-8")
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            201, json={"status": "queued", "doc_id": "d1", "indexed_at": "now"}
        )

    http, client = _client(handler)
    async with http:
        result = await client.index_file(path)

    body = captured["body"]
    assert body["tenant_id"] == "tenant-1"
    assert body["title"] == "sample.py"
    assert body["content"] == "print('ok')\n"
    assert body["external_ref"].startswith(str(path))
    assert "language" in body
    assert "operation" not in body
    assert result["status"] == "queued"
    assert result["doc_id"] == "d1"


async def test_index_file_uses_git_blob_sha_and_updates_on_edit(
    isolated_config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    clear_settings_cache()
    path = tmp_path / "sample.py"
    path.write_text("x = 1\n", encoding="utf-8")
    refs: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        refs.append(json.loads(request.content)["external_ref"])
        return httpx.Response(201, json={"status": "success"})

    http, client = _client(handler)
    async with http:
        await client.index_file(path)
        blob_sha = subprocess.run(
            ["git", "hash-object", "--no-filters", "--", str(path)],
            cwd=str(path.parent),
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
        assert refs[0] == f"{path}:{blob_sha}"

        path.write_text("x = 2\n", encoding="utf-8")
        await client.index_file(path)

    assert refs[1] != refs[0]
    assert refs[1].startswith(str(path))


async def test_index_file_falls_back_to_content_digest(
    isolated_config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    clear_settings_cache()
    path = tmp_path / "sample.py"
    path.write_text("x = 1\n", encoding="utf-8")
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(201, json={"status": "success"})

    def no_git(*args, **kwargs) -> subprocess.CompletedProcess:  # noqa: ANN002, ANN003
        return subprocess.CompletedProcess(args, 128, "", "fatal: no git")

    monkeypatch.setattr("app.core.oriahs_client.subprocess.run", no_git)
    http, client = _client(handler)
    async with http:
        await client.index_file(path)

    digest = hashlib.sha256(b"x = 1\n").hexdigest()[:16]
    assert captured["body"]["external_ref"] == f"{path}:{digest}"


async def test_index_file_posts_one_document_per_chunk(isolated_config, tmp_path: Path):
    path = tmp_path / "service.py"
    path.write_text(
        "class Foo:\n    def bar(self):\n        return 1\n", encoding="utf-8"
    )
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(
            201, json={"status": "success", "doc_id": f"d{len(bodies)}"}
        )

    http, client = _client(handler)
    async with http:
        result = await client.index_file(path)

    assert result["chunks"] == 2
    assert len(bodies) == 2
    assert bodies[0]["external_ref"] == f"{path}::Foo"
    assert bodies[1]["external_ref"] == f"{path}::Foo::bar"
    assert bodies[0]["title"] == "service.py::Foo"
    assert bodies[0]["attributes"]["symbol_type"] == "class"
    assert bodies[0]["attributes"]["start_line"] == 1
    assert bodies[1]["attributes"]["symbol_type"] == "function"
    assert result["doc_ids"] == ["d1", "d2"]


async def test_index_file_keeps_single_document_when_chunker_disabled(
    isolated_config, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
):
    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    clear_settings_cache()
    path = tmp_path / "service.py"
    path.write_text("class Foo:\n    pass\n", encoding="utf-8")
    bodies: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(201, json={"status": "success"})

    http, client = _client(handler)
    async with http:
        result = await client.index_file(path)

    assert len(bodies) == 1
    assert bodies[0]["external_ref"].startswith(f"{path}:")
    assert "::" not in bodies[0]["external_ref"]
    assert result["chunks"] == 0


async def test_post_retries_transient_5xx():
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            return httpx.Response(500, json={"error": "busy"})
        return httpx.Response(200, json={"hits": []})

    http, client = _client(handler)
    async with http:
        result = await client.search("retry")

    assert calls == 3
    assert result == []


async def test_from_settings_uses_unified_source(
    isolated_config, monkeypatch: pytest.MonkeyPatch
):
    monkeypatch.setenv("ORYA_ORIAHS_URL", "http://fresh-OriaHS.local:9000")
    monkeypatch.setenv("ORYA_ORIAHS_TENANT_ID", "tenant-from-env")
    clear_settings_cache()

    client = OriaHSClient.from_settings()
    try:
        assert client.base_url == "http://fresh-OriaHS.local:9000"
        assert client.tenant_id == "tenant-from-env"
    finally:
        await client.close()


async def test_search_maps_line_and_forwards_p01_knobs(isolated_config):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "doc_id": "d-2",
                        "score": 0.8,
                        "attributes": {
                            "path": "a.py",
                            "line": 42,
                            "type": "python",
                        },
                        "snippet": "def f(): pass",
                    }
                ]
            },
        )

    http, client = _client(handler)
    async with http:
        results = await client.search(
            "f",
            top_k=4,
            filters={"language": "py"},
            rerank=False,
            fusion="weighted",
            explain=True,
        )

    assert captured["body"]["top_k"] == 4
    assert captured["body"]["rerank"] is False
    assert captured["body"]["fusion"] == "weighted"
    assert captured["body"]["explain"] is True
    assert results[0]["line"] == 42
    assert results[0]["path"] == "a.py"


async def test_search_rejects_unknown_fusion(isolated_config):
    http, client = _client(lambda request: httpx.Response(200, json={"hits": []}))
    async with http:
        with pytest.raises(ValueError, match="fusion must be"):
            await client.search("x", fusion="bm25")


async def test_fallback_message_is_exact():
    assert ORIAHS_FALLBACK_MESSAGE == "service unavailable, use grep"


@pytest.fixture
def isolated_docid_cache():
    """Fresh in-memory cache for the P-04 ``path → doc_id`` mapping."""
    set_cache(MemoryCache())
    yield
    set_cache(None)


async def test_wait_index_and_delete_use_the_fresh_contract(isolated_config):
    seen: list[tuple[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.method == "GET":
            return httpx.Response(200, json={"status": "done"})
        return httpx.Response(204)

    http, client = _client(handler)
    async with http:
        status = await client.wait_index("tok-1")
        deleted = await client.delete("d-9")

    assert status == {"status": "done"}
    assert deleted is True
    assert seen == [
        ("GET", "/index/status/tok-1"),
        ("DELETE", "/index/d-9"),
    ]


async def test_delete_reports_missing_document(isolated_config):
    http, client = _client(lambda request: httpx.Response(404))
    async with http:
        assert await client.delete("d-10") is False


async def test_index_file_remembers_doc_id(
    isolated_config,
    isolated_docid_cache,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
):
    monkeypatch.setenv("ORYA_CODE_CHUNKER_ENABLED", "false")
    clear_settings_cache()
    path = tmp_path / "sample.py"
    path.write_text("x = 1\n", encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"doc_id": "d-7"})

    http, client = _client(handler)
    async with http:
        await client.index_file(path)

    assert await get_doc_ids(path) == ["d-7"]
