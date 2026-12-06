"""Tool: copy - bounded streaming file copy (P-35).

Write analogue of ``cp``: streams in fixed-size chunks, preserves metadata
with ``copystat``, caps source size and validates both endpoints.
"""

from __future__ import annotations

import asyncio
import logging
import shutil
from pathlib import Path
from typing import Annotated

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.agents_md.confinement import is_protected_file
from app.core.agents_md.context import is_protected_file_approved
from app.hooks.cache_invalidation import invalidate_cache_for_path
from app.tools._file_ops import PROTECTED_REFUSAL, render_payload
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)

COPY_BUFFER_BYTES = 1024 * 1024
DEFAULT_MAX_BYTES = 100 * 1024 * 1024


def _copy(src: Path, dst: Path, overwrite: bool, max_bytes: int) -> int:
    """Copy ``src`` to ``dst`` in chunks and preserve file metadata."""
    if not src.is_file():
        raise ToolException(f"Not a file: {src}")
    size = src.stat().st_size
    if size > max_bytes:
        raise ToolException(
            f"File too large: {size} bytes exceeds the {max_bytes}-byte limit"
        )
    if dst.exists() and not overwrite:
        raise ToolException(f"Destination already exists: {dst} (pass overwrite=true)")
    dst.parent.mkdir(parents=True, exist_ok=True)
    with src.open("rb") as source, dst.open("wb") as target:
        shutil.copyfileobj(source, target, length=COPY_BUFFER_BYTES)
    shutil.copystat(src, dst)
    return size


@tool
async def copy(
    src: Annotated[
        str,
        "Existing file to copy (workspace or ~/.orya).",
    ],
    dst: Annotated[
        str,
        "Destination path for the copy (workspace or ~/.orya).",
    ],
    overwrite: Annotated[
        bool,
        "Replace an existing destination (default: false).",
    ] = False,
    max_bytes: Annotated[
        int,
        "Maximum source size in bytes (default: 100 MB).",
    ] = DEFAULT_MAX_BYTES,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode for injection audit and untrusted framing.",
    ] = None,
) -> str:
    """Copy a file with a size cap and metadata preservation.

    Returns JSON with source, destination and copied byte count. Refuses
    protected instruction destinations unless explicitly approved.
    """
    if max_bytes < 1:
        raise ToolException(f"max_bytes must be >= 1, got {max_bytes}")
    source = validate_path(src)
    destination = validate_path(dst)
    if is_protected_file(destination) and not is_protected_file_approved(destination):
        return render_payload(
            {"status": "refused", "reason": PROTECTED_REFUSAL},
            tool="copy",
            args={"src": src, "dst": dst, "overwrite": overwrite},
            runtime=runtime,
        )
    try:
        size = await asyncio.to_thread(_copy, source, destination, overwrite, max_bytes)
    except ToolException:
        raise
    except OSError as exc:
        raise ToolException(f"Cannot copy {src} to {dst}: {exc}") from exc

    logger.debug("copy: %s -> %s (%d bytes)", source, destination, size)
    await invalidate_cache_for_path(str(destination))
    return render_payload(
        {"src": str(source), "dst": str(destination), "bytes": size},
        tool="copy",
        args={"src": src, "dst": dst, "overwrite": overwrite},
        runtime=runtime,
    )
