"""
Test configuration for OryaAgent.

MVP phase: bootstrap project structure.
"""

import asyncio
import os

import pytest
from fastapi.testclient import TestClient

# A-20: the connection-pool health worker must never probe real providers
# from a test lifespan. The non-ORYA spelling survives the standard
# ``ORYA_*`` env sandboxes, so the session ``client`` fixture keeps it.
os.environ.setdefault("LLM_POOL_HEALTH_INTERVAL", "0")
# P-18/M-27: background memory workers must not touch tmp_path memory dirs
# left over from an earlier test while the session-scoped client is alive.
os.environ.setdefault("ORYA_MEMORY_COMPACT_INTERVAL_SECONDS", "0")
os.environ.setdefault("ORYA_MEMORY_L2_DRAIN_INTERVAL_SECONDS", "0")
# M-14: the projection worker is hard-wired into the lifespan; disable it in
# tests so it cannot race tests that monkeypatch projection helpers.
os.environ.setdefault("ORYA_SESSION_LOG_PROJECTION_INTERVAL_S", "0")

from app.core.memory.md_store import clear_md_store_cache  # noqa: E402
from app.core.retrieval.rerank_metrics import reset_rerank_stats  # noqa: E402
from app.core.retrieval.rerank_policy import set_rerank_policy  # noqa: E402
from app.main import app  # noqa: E402 - env must be set before import


@pytest.fixture(autouse=True)
def _isolated_md_store_cache():
    """Keep the path-keyed MDStore cache from leaking between tests."""
    clear_md_store_cache()
    set_rerank_policy(None)
    reset_rerank_stats()
    yield
    clear_md_store_cache()
    set_rerank_policy(None)
    reset_rerank_stats()


# FastAPI test client for all tests
@pytest.fixture(scope="session")
def client():
    """FastAPI test client."""
    with TestClient(app) as client:
        yield client


# Event loop for async tests
@pytest.fixture(scope="session")
def event_loop():
    """Create an instance of the default event loop for the test session."""
    loop = asyncio.get_event_loop_policy().new_event_loop()
    yield loop
    loop.close()
