"""Tool: mkdir - guarded directory creation (P-35).

Write analogue of ``mkdir -p``: ``mkdir(path)`` creates missing parents only
inside allowed roots and reports whether the target already existed.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Annotated

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.hooks.cache_invalidation import invalidate_cache_for_path
from app.tools._file_ops import render_payload
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)


@tool
async def mkdir(
    path: Annotated[
        str,
        "Directory to create, including missing parents (workspace or ~/.orya).",
    ],
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode for injection audit and untrusted framing.",
    ] = None,
) -> str:
    """Create a directory and its missing parents inside the allowed roots.

    Returns JSON: {"path": ..., "created": true|false}. Existing directories
    are left untouched.
    """
    resolved = validate_path(path)
    exists = await asyncio.to_thread(resolved.exists)
    if exists and not await asyncio.to_thread(resolved.is_dir):
        raise ToolException(f"Not a directory (path is a file): {path}")
    try:
        await asyncio.to_thread(resolved.mkdir, parents=True, exist_ok=True)
    except OSError as exc:
        raise ToolException(f"Cannot create directory {path}: {exc}") from exc

    logger.debug("mkdir: %s", resolved)
    await invalidate_cache_for_path(str(resolved))
    return render_payload(
        {"path": str(resolved), "created": not exists},
        tool="mkdir",
        args={"path": path},
        runtime=runtime,
    )
