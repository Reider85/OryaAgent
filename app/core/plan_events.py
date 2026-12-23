"""P-34: shared plan-entry format and custom-event seam.

Both ``todo_write`` and ``SubagentRunner`` publish plan updates through this
module; the agent stream normalizer turns them into SSE ``plan`` frames, which
the Chainlit/Next.js UIs and the ACP adapter render as ``session/update plan``
entries (one source of events).
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from typing import Any

from langchain_core.callbacks.manager import dispatch_custom_event

logger = logging.getLogger(__name__)

PLAN_STATUSES = frozenset({"pending", "in_progress", "completed"})
PLAN_PRIORITIES = ("low", "medium", "high")
DEFAULT_PRIORITY = "medium"


def normalize_entries(raw: Any) -> list[dict[str, str]]:
    """Validate and normalize a model-supplied ``todo_list``.

    Raises ``ValueError`` with a readable message for malformed items so the
    tool can map it to ``ToolException``. Each entry keeps the four P-34
    fields ``{id, content, status, priority}``.
    """
    if not isinstance(raw, list):
        raise ValueError(
            "todo_list must be a list of {id, content, status, priority} objects"
        )
    entries: list[dict[str, str]] = []
    seen: set[str] = set()
    for index, item in enumerate(raw, 1):
        if not isinstance(item, dict):
            raise ValueError(f"todo_list[{index - 1}] must be an object")
        item_id = str(item.get("id") or index).strip()
        if not item_id:
            raise ValueError(f"todo_list[{index - 1}].id cannot be empty")
        if item_id in seen:
            raise ValueError(f"duplicate todo id: {item_id!r}")
        seen.add(item_id)
        content = str(item.get("content") or "").strip()
        if not content:
            raise ValueError(f"todo_list[{index - 1}].content cannot be empty")
        status = str(item.get("status") or "pending").strip()
        if status not in PLAN_STATUSES:
            raise ValueError(
                f"invalid status {status!r}; expected one of {sorted(PLAN_STATUSES)}"
            )
        priority = str(item.get("priority") or DEFAULT_PRIORITY).strip().lower()
        if priority not in PLAN_PRIORITIES:
            raise ValueError(
                f"invalid priority {priority!r}; expected one of {list(PLAN_PRIORITIES)}"
            )
        entries.append(
            {
                "id": item_id,
                "content": content[:1000],
                "status": status,
                "priority": priority,
            }
        )
    return entries


def acp_plan_entries(entries: Sequence[dict[str, Any]]) -> list[dict[str, str]]:
    """Project internal todo entries onto the ACP ``plan`` entry shape."""
    return [
        {
            "content": str(item.get("content") or ""),
            "priority": str(item.get("priority") or DEFAULT_PRIORITY),
            "status": str(item.get("status") or "pending"),
        }
        for item in entries
        if isinstance(item, dict)
    ]


def emit_plan_event(entries: Sequence[dict[str, Any]], *, source: str) -> None:
    """Emit one ``plan`` LangChain custom event (best-effort, never raises)."""
    try:
        dispatch_custom_event(
            "plan",
            {
                "entries": acp_plan_entries(entries),
                "source": source,
            },
        )
    except Exception as exc:  # noqa: BLE001 - plan streaming never breaks a tool
        logger.debug("could not emit plan event (%s): %s", source, exc)
