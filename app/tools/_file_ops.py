"""File-operation tool helpers (P-35).

Shared seams for the seven P-35 tools: protected-file refusal, untrusted
JSON framing, argument injection detection and allowed-root containment.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.core.agents_md.confinement import is_protected_file
from app.core.agents_md.context import is_protected_file_approved
from app.core.security import (
    check_injection,
    injection_warning,
    session_id_from_config,
    wrap_untrusted,
)
from app.tools._validators import allowed_roots

PROTECTED_REFUSAL = "protected instruction file; explicit approval required"

#: P-35: chmod is deny-by-default; only explicit execute-bit toggles are safe.
SAFE_CHMOD_MODE_RE = re.compile(r"[ugoa]*[+-][xX](?:,[ugoa]*[+-][xX])*")


def chmod_mode_allowed(mode: str) -> bool:
    """Whether ``mode`` is on the explicit chmod allowlist."""
    return SAFE_CHMOD_MODE_RE.fullmatch(mode) is not None


def protected_refusal(path: Path) -> str | None:
    """Return a refusal reason for an unapproved protected file, else None."""
    if is_protected_file(path) and not is_protected_file_approved(path):
        return PROTECTED_REFUSAL
    return None


def render_payload(
    payload: Mapping[str, Any],
    *,
    tool: str,
    args: Mapping[str, Any],
    runtime: object | None,
) -> str:
    """Serialize one JSON document with injection audit and untrusted framing."""
    session_id = session_id_from_config(getattr(runtime, "config", None))
    pattern = check_injection(
        json.dumps(dict(args), ensure_ascii=False, default=str),
        source=f"tool.{tool}",
        session_id=session_id,
    )
    data = dict(payload)
    if pattern is not None:
        data["injection_warning"] = injection_warning(pattern)
    return wrap_untrusted(json.dumps(data, ensure_ascii=False, default=str))


def same_allowed_root(paths: list[Path]) -> bool:
    """Whether every path lies inside one common allowed root."""
    if not paths:
        return False
    normalized = [os.path.normcase(str(path)) for path in paths]
    for root in allowed_roots():
        base = os.path.normcase(str(root))
        if all(path == base or path.startswith(base + os.sep) for path in normalized):
            return True
    return False
