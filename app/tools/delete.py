"""Tool: delete - guarded file/directory removal (P-35).

Write analogue of ``rm``. Only paths inside allowed roots may be removed;
root directories, protected instruction files and unapproved recursive
removals are refused. Strict-mode approval is enforced by PermissionPolicy.
"""

from __future__ import annotations

import asyncio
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
from app.tools._file_ops import PROTECTED_REFUSAL, render_payload
from app.tools._validators import allowed_roots, validate_path

logger = logging.getLogger(__name__)


def _is_allowed_root(path: Path) -> bool:
    """True when ``path`` is one of the allowed roots themselves."""
    candidate = os.path.normcase(str(path))
    return any(os.path.normcase(str(root)) == candidate for root in allowed_roots())


def _has_protected_child(path: Path) -> bool:
    """Check a directory tree for protected instruction files."""
    return any(is_protected_file(child) for child in path.rglob("*"))


def _remove(path: Path, recursive: bool) -> None:
    """Remove a file or (with ``recursive``) a directory tree."""
    if path.is_dir():
        if not recursive:
            raise ToolException(
                f"Is a directory (pass recursive=true to remove it): {path}"
            )
        shutil.rmtree(path)
    else:
        path.unlink()


@tool
async def delete(
    path: Annotated[
        str,
        "File or directory to remove (relative to the workspace, or inside ~/.orya).",
    ],
    recursive: Annotated[
        bool,
        "Remove a directory and its contents (default: false).",
    ] = False,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode for injection audit and untrusted framing.",
    ] = None,
) -> str:
    """Remove a file or directory inside the allowed roots.

    Refuses to remove an allowed root itself or a protected instruction
    file. Returns JSON with the removed path; requires approval in strict
    permission mode.
    """
    resolved = validate_path(path)
    if _is_allowed_root(resolved):
        raise ToolException(f"Refused to remove an allowed root: {resolved}")
    refusal = PROTECTED_REFUSAL if is_protected_file(resolved) else None
    if refusal is None and recursive and await asyncio.to_thread(resolved.is_dir):
        if await asyncio.to_thread(_has_protected_child, resolved):
            refusal = PROTECTED_REFUSAL
    if refusal is not None and not is_protected_file_approved(resolved):
        return render_payload(
            {"status": "refused", "path": str(resolved), "reason": refusal},
            tool="delete",
            args={"path": path, "recursive": recursive},
            runtime=runtime,
        )

    try:
        await asyncio.to_thread(_remove, resolved, recursive)
    except ToolException:
        raise
    except OSError as exc:
        raise ToolException(f"Cannot delete {path}: {exc}") from exc

    logger.debug("delete: %s", resolved)
    await invalidate_cache_for_path(str(resolved))
    return render_payload(
        {"path": str(resolved), "deleted": True, "recursive": recursive},
        tool="delete",
        args={"path": path, "recursive": recursive},
        runtime=runtime,
    )
