"""Session manager for session operations (B-09).

The B-09 branch code (and the legacy UI modules) use a turn-oriented
``SessionManager`` facade. The real state lives in the ``sessions``,
``messages`` and ``session_branches`` tables, so this facade translates
those turn calls into asyncpg operations on the shared tenant-aware pool.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from app.db import get_asyncpg_pool
from app.db.session_log import list_messages
from app.db.session_log import list_sessions as _list_sessions

logger = logging.getLogger(__name__)


def _loads(value: Any) -> Any:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (TypeError, ValueError):
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _dumps(value: Any) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value or {})


def _as_text(value: Any) -> str | None:
    if value is None:
        return None
    return str(value)


def _turn(message: dict[str, Any], session_id: str) -> dict[str, Any]:
    return {
        "id": message["id"],
        "session_id": session_id,
        "turn_number": message["seq"],
        "messages": [{"role": message["role"], "content": message["content"]}],
        "tool_calls": _loads(message.get("tool_calls")) or [],
        "tool_call_id": message.get("tool_call_id"),
        "created_at": message.get("created_at"),
    }


class SessionManager:
    """Manager for session operations, backed by the asyncpg pool."""

    async def get_session(self, session_id: str) -> dict[str, Any] | None:
        """Return one session (branch metadata included), or ``None``."""
        pool = await get_asyncpg_pool()
        row = await pool.fetchrow(
            "SELECT * FROM sessions WHERE session_id = $1", session_id
        )
        if row is None:
            return None
        branch = await pool.fetchrow(
            "SELECT branch_name, parent_session_id, parent_turn_id, status, metadata "
            "FROM session_branches WHERE branch_id = $1",
            session_id,
        )
        data = dict(row)
        metadata = _loads(data.get("metadata"))
        if branch is not None:
            data["name"] = branch["branch_name"]
            data["parent_session_id"] = branch["parent_session_id"]
            data["parent_turn_id"] = branch["parent_turn_id"]
            data["metadata"] = {**_loads(branch["metadata"]), **metadata}
        else:
            data["name"] = data.get("title")
            data["parent_session_id"] = metadata.get("parent_session_id")
            data["parent_turn_id"] = metadata.get("parent_turn_id")
        data["session_id"] = session_id
        data["id"] = session_id
        data["metadata"] = data["metadata"] or {}
        return data

    async def create_session(
        self, data: dict[str, Any] | None = None, **kwargs: Any
    ) -> str:
        """Insert a session; a ``parent_session_id`` also creates a branch row."""
        payload: dict[str, Any] = {}
        if isinstance(data, dict):
            payload.update(data)
        payload.update(kwargs)
        sid = payload.get("id") or payload.get("session_id") or str(uuid.uuid4())
        name = payload.get("name") or payload.get("title") or sid
        parent = payload.get("parent_session_id")
        parent_turn = payload.get("parent_turn_id")
        status = payload.get("status") or "active"
        metadata = _dumps(payload.get("metadata") or {})
        pool = await get_asyncpg_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO sessions "
                "(session_id, title, provider, model, status, working_dir, metadata) "
                "VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb)",
                sid,
                name,
                payload.get("provider"),
                payload.get("model"),
                status,
                payload.get("working_dir"),
                metadata,
            )
            if parent:
                await conn.execute(
                    "INSERT INTO session_branches "
                    "(branch_id, parent_session_id, parent_turn_id, branch_name, "
                    "status, metadata) "
                    "VALUES ($1, $2, $3, $4, $5, $6::jsonb)",
                    sid,
                    parent,
                    _as_text(parent_turn),
                    name,
                    status,
                    metadata,
                )
        return sid

    async def delete_session(self, session_id: str) -> bool:
        """Delete a session (and its branch row); cascades messages/turns."""
        if await self.get_session(session_id) is None:
            return False
        pool = await get_asyncpg_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM session_branches WHERE branch_id = $1", session_id
            )
            await conn.execute("DELETE FROM sessions WHERE session_id = $1", session_id)
        return True

    async def get_session_turns(self, session_id: str) -> list[dict[str, Any]]:
        """Return the session's messages as turn-shaped dicts."""
        messages = await list_messages(session_id)
        return [_turn(message, session_id) for message in messages]

    async def get_session_turn_count(self, session_id: str) -> int:
        pool = await get_asyncpg_pool()
        count = await pool.fetchval(
            "SELECT COUNT(*) FROM messages WHERE session_id = $1", session_id
        )
        return int(count or 0)

    async def get_turn(self, session_id: str, turn_id: Any) -> dict[str, Any] | None:
        """Return one message as a turn, or ``None`` when it does not exist."""
        try:
            message_id = int(turn_id)
        except (TypeError, ValueError):
            return None
        pool = await get_asyncpg_pool()
        row = await pool.fetchrow(
            "SELECT id, seq, role, content, tool_calls, tool_call_id, created_at "
            "FROM messages WHERE session_id = $1 AND id = $2",
            session_id,
            message_id,
        )
        return _turn(dict(row), session_id) if row else None

    async def create_turn(
        self, data: dict[str, Any] | None = None, **kwargs: Any
    ) -> str | None:
        """Insert a message row from a turn-shaped dict or keyword arguments."""
        payload: dict[str, Any] = {}
        if isinstance(data, dict):
            payload.update(data)
        payload.update(kwargs)
        messages = payload.get("messages") or []
        if messages and isinstance(messages[0], dict):
            role = messages[0].get("role") or "user"
            content = messages[0].get("content") or ""
        else:
            role = "user"
            content = str(messages[0]) if messages else ""
        tool_calls = payload.get("tool_calls")
        pool = await get_asyncpg_pool()
        row = await pool.fetchrow(
            "INSERT INTO messages "
            "(session_id, seq, role, content, tool_calls, tool_call_id) "
            "VALUES ($1, $2, $3, $4, $5::jsonb, $6) RETURNING id",
            payload.get("session_id"),
            payload.get("turn_number"),
            role,
            content,
            _dumps(tool_calls) if tool_calls else None,
            payload.get("tool_call_id"),
        )
        return str(row["id"]) if row is not None else None

    async def update_session(
        self, session_id: str, updates: dict[str, Any] | None = None, **kwargs: Any
    ) -> dict[str, Any] | None:
        """Update the allowlisted session columns (``name`` maps to title)."""
        fields: dict[str, Any] = dict(updates or {})
        fields.update(kwargs)
        if "name" in fields:
            fields["title"] = fields.pop("name")
        allowed = {"title", "provider", "model", "status", "working_dir", "metadata"}
        fields = {key: value for key, value in fields.items() if key in allowed}
        if fields:
            assignments: list[str] = []
            args: list[Any] = [session_id]
            for key, value in fields.items():
                args.append(_dumps(value) if key == "metadata" else value)
                placeholder = f"${len(args)}"
                assignments.append(
                    f"{key} = {placeholder}::jsonb"
                    if key == "metadata"
                    else f"{key} = {placeholder}"
                )
            pool = await get_asyncpg_pool()
            await pool.execute(
                f"UPDATE sessions SET {', '.join(assignments)} WHERE session_id = $1",
                *args,
            )
        return await self.get_session(session_id)

    async def update_session_metadata(
        self, session_id: str, metadata: dict[str, Any]
    ) -> None:
        payload = _dumps(metadata)
        pool = await get_asyncpg_pool()
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE sessions SET metadata = $2::jsonb WHERE session_id = $1",
                session_id,
                payload,
            )
            await conn.execute(
                "UPDATE session_branches SET metadata = $2::jsonb WHERE branch_id = $1",
                session_id,
                payload,
            )

    async def list_sessions(
        self, limit: int = 100, offset: int = 0
    ) -> list[dict[str, Any]]:
        """Return sessions in the shape the legacy UI sidebar expects."""
        rows, _ = await _list_sessions(limit=limit, offset=offset)
        result: list[dict[str, Any]] = []
        for row in rows:
            metadata = _loads(row.get("metadata"))
            result.append(
                {
                    "id": row["session_id"],
                    "session_id": row["session_id"],
                    "name": row.get("title"),
                    "title": row.get("title"),
                    "created_at": row.get("created_at"),
                    "status": row.get("status"),
                    "metadata": metadata,
                    "parent_session_id": metadata.get("parent_session_id"),
                }
            )
        return result
