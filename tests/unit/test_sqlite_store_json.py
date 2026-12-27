"""Unit tests for JSON column handling in ``app.core.sqlite_store``."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.core.sqlite_store import SQLiteStore


@pytest.fixture()
def store(tmp_path: Path) -> SQLiteStore:
    return SQLiteStore(tmp_path / "store.db")


async def test_skill_metadata_roundtrips_lists_and_dicts(store: SQLiteStore) -> None:
    await store.add_skill_metadata(
        {
            "name": "code-review",
            "description": "review",
            "version": "1.0.0",
            "author": "OryaAgent Team",
            "category": "development",
            "tags": ["code-quality", "review"],
            "tools": ["read", "grep"],
            "hooks": ["auto-format"],
            "dependencies": [],
            "metadata": {"languages": ["python", "rust"]},
            "is_active": True,
            "validation_status": "valid",
        }
    )

    row = await store.get_skill_metadata("code-review")
    assert row is not None
    assert row["tags"] == ["code-quality", "review"]
    assert row["tools"] == ["read", "grep"]
    assert row["hooks"] == ["auto-format"]
    assert row["metadata"] == {"languages": ["python", "rust"]}

    listed = await store.get_skills_metadata()
    assert listed and listed[0]["tags"] == ["code-quality", "review"]


async def test_hook_execution_roundtrips_metadata_dict(store: SQLiteStore) -> None:
    await store.add_hook_execution(
        {
            "id": "hook_exec_1",
            "session_id": "s-1",
            "tool_name": "bash",
            "hook_name": "audit",
            "hook_type": "pre",
            "success": True,
            "message": "ok",
            "duration_ms": 1.5,
            "timestamp": "2026-01-01T00:00:00",
            "metadata": {"trace": "abc"},
        }
    )

    row = await store.get_hook_execution("hook_exec_1")
    assert row is not None
    assert row["metadata"] == {"trace": "abc"}
    rows = await store.get_hook_executions(session_id="s-1")
    assert rows and rows[0]["metadata"] == {"trace": "abc"}
