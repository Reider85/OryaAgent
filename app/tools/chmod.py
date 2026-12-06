"""Tool: chmod - allowlisted permission-bit changes (P-35).

Write analogue of ``chmod`` with deny-by-default semantics: only explicit
execute-bit toggles are accepted (``+x``, ``u+x``, ``a+x``, ...). Numeric
modes such as ``777`` and recursive changes are always refused.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import stat
from pathlib import Path
from typing import Annotated

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.agents_md.confinement import is_protected_file
from app.core.agents_md.context import is_protected_file_approved
from app.hooks.cache_invalidation import invalidate_cache_for_path
from app.tools._file_ops import (
    PROTECTED_REFUSAL,
    chmod_mode_allowed,
    render_payload,
)
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)


_WHO_BITS = {
    "u": stat.S_IXUSR,
    "g": stat.S_IXGRP,
    "o": stat.S_IXOTH,
    "a": stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH,
}
_MODE_TOKEN = re.compile(r"([ugoa]*)([+-])([xX])")


def _chmod(path: Path, mode: str) -> int:
    """Apply an allowed symbolic mode and return the previous permission bits."""
    previous = stat.S_IMODE(os.stat(path).st_mode)
    current = previous
    for token in mode.split(","):
        match = _MODE_TOKEN.fullmatch(token)
        if match is None:
            raise ToolException(f"Unsupported chmod token: {token!r}")
        who, operation, _ = match.groups()
        bits = 0
        for letter in who or "a":
            bits |= _WHO_BITS[letter]
        if operation == "+":
            current |= bits
        else:
            current &= ~bits
    os.chmod(path, current)
    return previous


@tool
async def chmod(
    path: Annotated[
        str,
        "File whose execute bit should change (workspace or ~/.orya).",
    ],
    mode: Annotated[
        str,
        "Symbolic mode from the safe allowlist, e.g. '+x', 'u+x', 'a+x', '-x'.",
    ],
    recursive: Annotated[
        bool,
        "Recursive chmod is always refused (default: false).",
    ] = False,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode for injection audit and untrusted framing.",
    ] = None,
) -> str:
    """Change execute permissions on a file inside the allowed roots.

    Returns JSON with the previous mode and the applied mode. Only explicit
    symbolic execute-bit changes are allowed; numeric modes and recursive
    changes are denied before execution.
    """
    if not chmod_mode_allowed(mode):
        raise ToolException(
            f"Refused mode {mode!r}: only explicit execute-bit toggles are allowed"
        )
    if recursive:
        raise ToolException("Recursive chmod is not allowed")
    resolved = validate_path(path)
    if not await asyncio.to_thread(resolved.exists):
        raise ToolException(f"Path does not exist: {path}")
    if is_protected_file(resolved) and not is_protected_file_approved(resolved):
        return render_payload(
            {"status": "refused", "reason": PROTECTED_REFUSAL},
            tool="chmod",
            args={"path": path, "mode": mode, "recursive": recursive},
            runtime=runtime,
        )
    try:
        previous = await asyncio.to_thread(_chmod, resolved, mode)
    except OSError as exc:
        raise ToolException(f"Cannot chmod {path}: {exc}") from exc

    logger.debug("chmod: %s %s", mode, resolved)
    await invalidate_cache_for_path(str(resolved))
    return render_payload(
        {"path": str(resolved), "mode": mode, "previous_mode": oct(previous)},
        tool="chmod",
        args={"path": path, "mode": mode, "recursive": recursive},
        runtime=runtime,
    )
