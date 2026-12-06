"""Tool: move - guarded file/directory rename (P-35).

Write analogue of ``mv``: both endpoints are validated, must share one
allowed root, and an existing destination is never overwritten unless
``overwrite=true``.
"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import shutil
from pathlib import Path
from typing import Annotated

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.agents_md.confinement import is_protected_file
from app.core.agents_md.context import is_protected_file_approved
from app.hooks.cache_invalidation import invalidate_cache_for_path
from app.tools._file_ops import PROTECTED_REFUSAL, render_payload, same_allowed_root
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)


def _move(src: Path, dst: Path, overwrite: bool) -> None:
    """Atomically rename within a device, falling back to a cross-device move."""
    if dst.exists() and not overwrite:
        raise ToolException(f"Destination already exists: {dst} (pass overwrite=true)")
    dst.parent.mkdir(parents=True, exist_ok=True)
    try:
        os.replace(src, dst)
    except OSError as exc:
        if exc.errno != errno.EXDEV:
            raise
        shutil.move(str(src), str(dst))


@tool
async def move(
    src: Annotated[
        str,
        "Existing file or directory to move (workspace or ~/.orya).",
    ],
    dst: Annotated[
        str,
        "Destination path inside the same allowed root.",
    ],
    overwrite: Annotated[
        bool,
        "Replace an existing destination (default: false).",
    ] = False,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode for injection audit and untrusted framing.",
    ] = None,
) -> str:
    """Move a file or directory to a new path inside the same allowed root.

    Returns JSON with source, destination and overwrite flag. Refuses
    protected instruction files unless explicitly approved this turn.
    """
    source = validate_path(src)
    destination = validate_path(dst)
    if not same_allowed_root([source, destination]):
        raise ToolException("src and dst must share one allowed root")
    if any(
        is_protected_file(path) and not is_protected_file_approved(path)
        for path in (source, destination)
    ):
        return render_payload(
            {"status": "refused", "reason": PROTECTED_REFUSAL},
            tool="move",
            args={"src": src, "dst": dst, "overwrite": overwrite},
            runtime=runtime,
        )
    try:
        await asyncio.to_thread(_move, source, destination, overwrite)
    except ToolException:
        raise
    except OSError as exc:
        raise ToolException(f"Cannot move {src} to {dst}: {exc}") from exc

    logger.debug("move: %s -> %s", source, destination)
    await invalidate_cache_for_path(str(source))
    await invalidate_cache_for_path(str(destination))
    return render_payload(
        {
            "src": str(source),
            "dst": str(destination),
            "moved": True,
            "overwrite": overwrite,
        },
        tool="move",
        args={"src": src, "dst": dst, "overwrite": overwrite},
        runtime=runtime,
    )
