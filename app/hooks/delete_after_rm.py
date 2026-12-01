"""Post-bash delete-after-rm hook (P-04).

ARCHITECT4 §10.5 removes an indexed document when its source file is deleted
via ``rm``. The mapping lives in the ``path → doc_ids`` cache populated by
``oriahs_index``; this hook looks it up after a *successful* bash call and
deletes every stored document, then forgets the mapping.

The parser is deliberately narrow: only bare ``rm``/``del`` invocations with
literal paths and known flags are considered. Anything with shell expansion,
quoting, globs, redirects, chains into other commands or paths outside the
allowed roots is skipped. The hook is best-effort and never changes the tool
result — an index cleanup failure must not fail the user's command.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from app.core.config import get_settings
from app.core.hooks import HookContext, HookResult, post_tool_hook
from app.core.mcp_config import get_mcp_config
from app.core.observability.metrics import increment_mcp_call
from app.core.observability.spans import emit_span
from app.core.oriahs_client import get_oriahs_client
from app.core.oriahs_docids import forget_doc_ids, get_doc_ids
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)

_RM_COMMANDS = frozenset({"rm", "rm.exe", "del", "del.exe"})
_RM_FLAGS = frozenset({"f", "r", "R", "v", "rf", "fr", "rv", "vr", "rfv"})
_DEL_FLAGS = frozenset({"f", "q", "s", "a", "r", "fq", "qf"})
_SEPARATORS = (";", "&&", "||", "|", "&", "\n")
_UNSAFE_CHARS = frozenset("$`*?[]{}()|><&;\"'\n\r")


def _is_known_flag(token: str, command: str) -> bool:
    """Return whether ``token`` is an allowlisted rm/del option."""
    if token == "--" and command.startswith("rm"):
        return True
    if token.startswith("-") and command.startswith("rm"):
        return token[1:] in _RM_FLAGS
    if token.startswith("/") and command.startswith("del"):
        return token[1:] in _DEL_FLAGS
    return False


def _targets_from_segment(segment: str, cwd: str | None) -> list[Path]:
    """Extract validated literal deletion targets from one command segment."""
    parts = segment.strip().split()
    if not parts:
        return []
    command = Path(parts[0]).name.lower()
    if command not in {name.lower() for name in _RM_COMMANDS}:
        return []

    targets: list[Path] = []
    for token in parts[1:]:
        if any(char in _UNSAFE_CHARS for char in token):
            return []
        if _is_known_flag(token, command):
            continue
        # A leading "/" is a flag only for Windows `del`; on POSIX every
        # absolute path starts with it (rm_targets runs on Linux in CI).
        if token.startswith("-") or (
            command.startswith("del")
            and token.startswith("/")
            and not Path(token).is_absolute()
        ):
            return []
        candidate = Path(token)
        if not candidate.is_absolute() and cwd:
            try:
                candidate = validate_path(cwd) / candidate
            except Exception:  # noqa: BLE001 - an invalid cwd skips the hook
                return []
        try:
            targets.append(validate_path(candidate))
        except Exception:  # noqa: BLE001 - paths outside roots are not ours
            return []
    return targets


def rm_targets(command: str, cwd: str | None = None) -> list[Path]:
    """Return literal validated paths deleted by ``command`` (P-04).

    Unknown or unsafe command fragments are ignored: returning no targets is
    always preferable to deleting a document for a file that was not removed.
    """
    segments = [command]
    for separator in _SEPARATORS:
        segments = [part for segment in segments for part in segment.split(separator)]
    targets: list[Path] = []
    for segment in segments:
        targets.extend(_targets_from_segment(segment, cwd))
    return targets


def _bash_exit_code(result: HookResult) -> int | None:
    """Read ``exit_code`` from the bash tool's JSON ToolMessage payload."""
    payload = getattr(result.data, "content", None)
    if not isinstance(payload, str):
        return None
    try:
        parsed = json.loads(payload)
    except (TypeError, ValueError):
        return None
    if not isinstance(parsed, dict):
        return None
    exit_code = parsed.get("exit_code")
    return exit_code if isinstance(exit_code, int) else None


@post_tool_hook("bash")
async def delete_index_after_rm(context: HookContext, result: HookResult) -> HookResult:
    """Remove cached OriaHS documents for files removed by a successful rm."""
    settings = get_settings()
    if not settings.oriahs_delete_enabled or not settings.oriahs_delete_on_rm_enabled:
        return result
    if _bash_exit_code(result) != 0:
        return result

    command = context.tool_args.get("command")
    if not isinstance(command, str) or not command.strip():
        return result
    cwd = context.tool_args.get("cwd")
    if not isinstance(cwd, str):
        cwd = None
    server_url = get_mcp_config().server_url

    for path in rm_targets(command, cwd):
        doc_ids = await get_doc_ids(path)
        if not doc_ids:
            continue
        status = "success"
        for doc_id in doc_ids:
            try:
                if not await get_oriahs_client().delete(doc_id):
                    status = "degraded"
            except Exception as exc:  # noqa: BLE001 - cleanup must never fail bash
                logger.warning("OriaHS delete after rm failed for %s: %s", path, exc)
                status = "error"
        await forget_doc_ids(path)
        increment_mcp_call("delete_rm_hook", status, server_url)
        emit_span(
            span_type="oriahs.delete",
            name="oriahs.delete:bash_rm",
            attributes={
                "delete.source": "bash_rm",
                "delete.status": status,
                "delete.path": str(path),
                "delete.doc_ids": ",".join(doc_ids),
            },
            status="error" if status == "error" else "ok",
        )
    return result
