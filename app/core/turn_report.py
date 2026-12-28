"""Deterministic completion report for one agent turn.

The final assistant text is produced by the model and may omit the list of
changed files or even claim success when the turn was stopped early. This
module builds a server-side report from what actually happened during the
turn:

* a workspace snapshot taken when the user message starts and compared with
  the workspace at the end (git status/HEAD + file fingerprints for untracked
  files, or a bounded directory walk for non-git workspaces) - this catches
  files created by ``bash`` heredocs as well as ``write``/``edit`` calls;
* file-mutating tool calls from the checkpoint messages of the current turn
  (used for attribution and as a fallback when no snapshot is available);
* ``bash`` verification commands and their exit codes;
* incomplete todo items and the BETA-LIMITS ``stop_reason``.

The report is serialized into the terminal ``done`` payload (``report``) and
rendered as a markdown block appended to ``reply`` so JSON clients, the chat
history and the UI all show the same completion summary.
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from app.core.workspace import current_workspace

logger = logging.getLogger(__name__)

#: Bump when the snapshot layout changes (old snapshots are ignored safely).
SNAPSHOT_VERSION = 1

#: Hard cap on files tracked in the non-git fallback snapshot.
MAX_SNAPSHOT_FILES = 2000

#: Directories that never carry meaningful user edits and would make the
#: non-git walk prohibitively slow.
_SKIP_DIRS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "target",
        "dist",
        "build",
        "__pycache__",
        ".next",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".idea",
        ".vscode",
    }
)

#: Tools that can change workspace files (used to attribute/fallback).
_FILE_TOOLS = frozenset({"write", "edit", "delete", "move", "copy"})

#: Cap rendered files / checks in the markdown block (structured report keeps
#: the full lists).
_MARKDOWN_FILE_LIMIT = 50
_MARKDOWN_CHECK_LIMIT = 12
_SUMMARY_MAX_CHARS = 500

_REPORT_HEADING = "## Отчёт о выполнении"

_STATUS_LABELS = {
    "completed": "✅ Задача выполнена",
    "stopped": "⚠️ Задача остановлена досрочно",
    "interrupted": "⏸ Ожидает подтверждения",
    "error": "❌ Ошибка",
}

_OPERATION_LABELS = {
    "created": "создан",
    "modified": "изменён",
    "deleted": "удалён",
}


def _run_git(root: Path, *args: str) -> str | None:
    """Run git in ``root``; return stdout or ``None`` when unavailable."""
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(root),
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout.decode("utf-8", errors="replace")


def _fingerprint(path: Path) -> str | None:
    """Cheap fingerprint of a file (mtime + size), ``None`` if unreadable."""
    try:
        stat = path.stat()
    except OSError:
        return None
    if not path.is_file():
        return None
    return f"{stat.st_size}:{stat.st_mtime_ns}"


def _parse_git_status(raw: str, root: Path) -> dict[str, dict[str, Any]]:
    """Parse ``git status --porcelain=v1 -z -uall`` into path -> entry."""
    entries: dict[str, dict[str, Any]] = {}
    tokens = raw.split("\0")
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token or len(token) < 4:
            continue
        status = token[:2]
        path = token[3:]
        # Rename/copy entries carry the original path in the next NUL field.
        if status[0] in {"R", "C"} or status[1] in {"R", "C"}:
            original = tokens[index] if index < len(tokens) else ""
            index += 1
            if original:
                entries[original] = {"status": " D", "fp": None}
        entries[path] = {"status": status, "fp": _fingerprint(root / path)}
    return entries


def _walk_files(root: Path) -> dict[str, dict[str, Any]]:
    """Bounded non-git file snapshot: relative path -> fingerprint entry."""
    entries: dict[str, dict[str, Any]] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in _SKIP_DIRS)
        base = Path(dirpath)
        for filename in sorted(filenames):
            path = base / filename
            try:
                rel = path.relative_to(root).as_posix()
            except ValueError:
                continue
            entries[rel] = {
                "status": "",
                "fp": _fingerprint(path),
            }
            if len(entries) >= MAX_SNAPSHOT_FILES:
                return entries
    return entries


def capture_snapshot(workspace: str | Path | None = None) -> dict[str, Any]:
    """Capture the workspace state before a turn starts.

    For git repositories the snapshot stores ``HEAD`` plus the *dirty*
    entries (``git status --porcelain -z -uall``) and their fingerprints, so
    a later diff detects edits, created untracked files, deletions and even
    changes to files that were already dirty before the turn. Non-git
    workspaces fall back to a bounded directory walk.
    """
    root = Path(workspace) if workspace is not None else current_workspace()
    try:
        root = root.resolve()
    except OSError:
        root = Path(root)
    if not root.is_dir():
        return {
            "version": SNAPSHOT_VERSION,
            "kind": "missing",
            "root": str(root),
            "head": "",
            "entries": {},
        }

    toplevel = _run_git(root, "rev-parse", "--show-toplevel")
    if toplevel is not None and toplevel.strip():
        git_root = Path(toplevel.strip()).resolve()
        head = (_run_git(git_root, "rev-parse", "HEAD") or "").strip()
        raw = _run_git(git_root, "status", "--porcelain=v1", "-z", "-uall") or ""
        return {
            "version": SNAPSHOT_VERSION,
            "kind": "git",
            "root": str(git_root),
            "head": head,
            "entries": _parse_git_status(raw, git_root),
        }

    return {
        "version": SNAPSHOT_VERSION,
        "kind": "files",
        "root": str(root),
        "head": "",
        "entries": _walk_files(root),
    }


def _status_code(entry: Mapping[str, Any] | None) -> str:
    return str((entry or {}).get("status") or "")


def _is_deleted_status(entry: Mapping[str, Any] | None) -> bool:
    code = _status_code(entry)
    return len(code) >= 2 and "D" in code[:2]


def _is_new_status(entry: Mapping[str, Any] | None) -> bool:
    code = _status_code(entry)
    return code.startswith("??") or (len(code) >= 1 and code[0] == "A")


def _operation(
    kind: str,
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
) -> str | None:
    """Classify one path difference as created/modified/deleted (or None)."""
    if after is not None and _is_deleted_status(after):
        return "deleted"
    if before is None and after is None:
        return None
    if kind == "files":
        if before is None:
            return "created"
        if after is None:
            return "deleted"
        return "modified" if before.get("fp") != after.get("fp") else None

    # git snapshots only contain dirty entries.
    if before is None:
        if after is None:
            return None
        if _is_new_status(after):
            return "created"
        return "modified"
    if after is None:
        if _is_new_status(before) or _is_deleted_status(before):
            return "deleted"
        # A tracked dirty file that became clean was restored/changed too.
        return "modified"
    if _is_deleted_status(after):
        return "deleted"
    if before.get("fp") != after.get("fp") or _status_code(before) != _status_code(
        after
    ):
        return "modified"
    return None


def diff_snapshots(
    before: Mapping[str, Any] | None,
    after: Mapping[str, Any] | None,
) -> list[dict[str, Any]]:
    """Return file changes between two snapshots as report entries."""
    if not isinstance(before, Mapping) or not isinstance(after, Mapping):
        return []
    if before.get("version") != SNAPSHOT_VERSION:
        return []
    if after.get("version") != SNAPSHOT_VERSION:
        return []
    if before.get("root") != after.get("root"):
        return []
    kind = str(before.get("kind") or "")
    if kind not in {"git", "files"} or kind != str(after.get("kind") or ""):
        return []
    before_entries = before.get("entries") or {}
    after_entries = after.get("entries") or {}
    if not isinstance(before_entries, Mapping) or not isinstance(
        after_entries, Mapping
    ):
        return []

    changed: list[dict[str, Any]] = []

    def _add(path: str, operation: str) -> None:
        changed.append({"path": path, "operation": operation, "tool": ""})

    for path in sorted(set(before_entries) | set(after_entries)):
        op = _operation(kind, before_entries.get(path), after_entries.get(path))
        if op is not None:
            _add(str(path), op)

    # Commits made during the turn do not show in porcelain status relative
    # to the new HEAD: compare old/new HEAD for committed file changes.
    if kind == "git":
        old_head = str(before.get("head") or "")
        new_head = str(after.get("head") or "")
        if old_head and new_head and old_head != new_head:
            root = Path(str(before.get("root") or ""))
            raw = _run_git(
                root, "diff", "--name-status", "--no-renames", old_head, new_head
            )
            seen = {entry["path"] for entry in changed}
            for line in (raw or "").splitlines():
                parts = line.split("\t")
                if len(parts) < 2:
                    continue
                code, path = parts[0].strip(), parts[-1].strip()
                if not path or path in seen:
                    continue
                if code.startswith("A"):
                    op = "created"
                elif code.startswith("D"):
                    op = "deleted"
                else:
                    op = "modified"
                _add(path, op)
                seen.add(path)

    return changed


def _relative_path(raw: Any, workspace: Path) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = workspace / candidate
    try:
        resolved = candidate.resolve()
    except OSError:
        resolved = candidate
    try:
        return resolved.relative_to(workspace).as_posix()
    except ValueError:
        return resolved.as_posix()


def extract_tool_changes(
    messages: Sequence[Any],
    workspace: str | Path | None = None,
) -> list[dict[str, Any]]:
    """File changes inferred from successful file-mutating tool calls.

    Only calls after the latest ``HumanMessage`` are considered. Failed and
    denied calls are skipped; permission denials are plain refusal messages
    without ``status="error"``.
    """
    root = Path(workspace) if workspace is not None else current_workspace()
    try:
        root = root.resolve()
    except OSError:
        root = Path(root)

    start = 0
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            start = index + 1
            break

    calls: dict[str, tuple[str, dict[str, Any]]] = {}
    changes: list[dict[str, Any]] = []
    for message in messages[start:]:
        if isinstance(message, AIMessage):
            for call in message.tool_calls or ():
                call_id = str(call.get("id") or "")
                name = str(call.get("name") or "")
                args = call.get("args") or {}
                if call_id:
                    calls[call_id] = (
                        name,
                        dict(args) if isinstance(args, dict) else {},
                    )
            continue
        if not isinstance(message, ToolMessage):
            continue
        call_id = str(message.tool_call_id or "")
        name, args = calls.get(call_id, ("", {}))
        if name not in _FILE_TOOLS:
            continue
        if getattr(message, "status", None) == "error":
            continue
        content = str(message.content or "").lstrip().lower()
        if content.startswith("denied") or "denied by" in content[:120]:
            continue
        if name in {"write", "edit"}:
            rel = _relative_path(args.get("path"), root)
            if rel:
                op = "created" if name == "write" else "modified"
                changes.append({"path": rel, "operation": op, "tool": name})
        elif name == "delete":
            rel = _relative_path(args.get("path"), root)
            if rel:
                changes.append({"path": rel, "operation": "deleted", "tool": name})
        elif name in {"move", "copy"}:
            src = _relative_path(args.get("src"), root)
            dst = _relative_path(args.get("dst"), root)
            if name == "move" and src:
                changes.append({"path": src, "operation": "deleted", "tool": name})
            if dst:
                changes.append({"path": dst, "operation": "created", "tool": name})
    return changes


def _merge_changes(
    snap_changes: Sequence[Mapping[str, Any]],
    tool_changes: Sequence[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for change in snap_changes:
        path = str(change.get("path") or "")
        if not path:
            continue
        merged[path] = {
            "path": path,
            "operation": str(change.get("operation") or "modified"),
            "tool": str(change.get("tool") or ""),
        }
    for change in tool_changes:
        path = str(change.get("path") or "")
        if not path:
            continue
        existing = merged.get(path)
        if existing is None:
            merged[path] = {
                "path": path,
                "operation": str(change.get("operation") or "modified"),
                "tool": str(change.get("tool") or ""),
            }
        else:
            if not existing.get("tool"):
                existing["tool"] = str(change.get("tool") or "")
            # The filesystem diff is authoritative for the operation; a tool
            # fallback may label a write as "created" when it overwrote a file.
            if (
                change.get("operation") == "deleted"
                and existing["operation"] != "deleted"
            ):
                # A move/copy source deleted while snapshot still sees it? keep
                # snapshot truth; only fill when snapshot had no opinion.
                pass
    return [merged[path] for path in sorted(merged)]


def _parse_bash_output(content: Any) -> dict[str, Any] | None:
    """Extract the JSON document from a wrapped ``bash`` ToolMessage."""
    text = str(content or "")
    if "[UNTRUSTED_CONTENT_START]" in text:
        text = text.split("[UNTRUSTED_CONTENT_START]", 1)[1]
        text = text.split("[UNTRUSTED_CONTENT_END]", 1)[0].strip()
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        data = json.loads(text[start : end + 1])
    except (TypeError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def extract_checks(messages: Sequence[Any]) -> list[dict[str, Any]]:
    """Bash commands of the active turn with their exit codes."""
    start = 0
    for index in range(len(messages) - 1, -1, -1):
        if isinstance(messages[index], HumanMessage):
            start = index + 1
            break
    calls: dict[str, dict[str, Any]] = {}
    checks: list[dict[str, Any]] = []
    for message in messages[start:]:
        if isinstance(message, AIMessage):
            for call in message.tool_calls or ():
                call_id = str(call.get("id") or "")
                args = call.get("args") or {}
                if call_id and call.get("name") == "bash" and isinstance(args, dict):
                    calls[call_id] = args
            continue
        if not isinstance(message, ToolMessage):
            continue
        call_id = str(message.tool_call_id or "")
        if call_id not in calls:
            continue
        args = calls.pop(call_id)
        command = str(args.get("command") or "").strip()
        if not command:
            continue
        parsed = _parse_bash_output(message.content)
        if parsed is None:
            continue
        exit_code = parsed.get("exit_code")
        if not isinstance(exit_code, int):
            continue
        checks.append(
            {
                "command": command[:_SUMMARY_MAX_CHARS],
                "exit_code": exit_code,
                "ok": exit_code == 0,
            }
        )
    return checks


def _summarize_reply(reply: str) -> str:
    text = (reply or "").strip()
    if _REPORT_HEADING in text:
        text = text.split(_REPORT_HEADING, 1)[0].strip()
    if not text:
        return ""
    # First paragraph is usually the concise "what was done" statement.
    paragraph = text.split("\n\n", 1)[0].strip()
    if len(paragraph) > _SUMMARY_MAX_CHARS:
        paragraph = paragraph[:_SUMMARY_MAX_CHARS].rstrip() + "..."
    return paragraph


def _fallback_summary(
    files: Sequence[Mapping[str, Any]],
    actions: int,
) -> str:
    created = sum(1 for f in files if f.get("operation") == "created")
    modified = sum(1 for f in files if f.get("operation") == "modified")
    deleted = sum(1 for f in files if f.get("operation") == "deleted")
    if files:
        return (
            f"Изменено файлов: {len(files)} "
            f"(создано {created}, изменено {modified}, удалено {deleted}); "
            f"вызовов инструментов: {actions}."
        )
    return f"Файлы не изменялись; вызовов инструментов: {actions}."


def render_report_markdown(report: Mapping[str, Any]) -> str:
    """Render the structured report as a compact markdown block."""
    status = str(report.get("status") or "completed")
    label = _STATUS_LABELS.get(status, status)
    lines = [_REPORT_HEADING, "", f"**Статус:** {label}"]

    files = [f for f in (report.get("files") or []) if isinstance(f, Mapping)]
    if files:
        lines.append(f"**Изменённые файлы ({len(files)}):**")
        for change in files[:_MARKDOWN_FILE_LIMIT]:
            path = change.get("path") or "?"
            op = _OPERATION_LABELS.get(
                str(change.get("operation")), str(change.get("operation"))
            )
            tool = change.get("tool")
            suffix = f" ({tool})" if tool else ""
            lines.append(f"- `{path}` — {op}{suffix}")
        if len(files) > _MARKDOWN_FILE_LIMIT:
            lines.append(f"- … и ещё {len(files) - _MARKDOWN_FILE_LIMIT} файл(ов)")
    else:
        lines.append("**Изменённые файлы:** нет")

    summary = str(report.get("summary") or "").strip()
    if summary:
        lines.append(f"**Что сделано:** {summary}")

    checks = [c for c in (report.get("checks") or []) if isinstance(c, Mapping)]
    if checks:
        lines.append("**Проверки:**")
        for check in checks[-_MARKDOWN_CHECK_LIMIT:]:
            command = str(check.get("command") or "").replace("`", "'")
            code = check.get("exit_code")
            verdict = "OK" if check.get("ok") else "FAIL"
            lines.append(f"- `{command}` — {verdict} (exit {code})")

    remaining = [str(item) for item in (report.get("remaining") or []) if item]
    if remaining:
        lines.append("**Осталось:**")
        lines.extend(f"- {item}" for item in remaining[:20])

    stop_reason = str(report.get("stop_reason") or "")
    if stop_reason:
        lines.append(f"**Причина остановки:** `{stop_reason}`")

    return "\n".join(lines)


def build_turn_report(
    *,
    workspace: str | Path | None = None,
    snapshot: Mapping[str, Any] | None = None,
    messages: Sequence[Any] = (),
    reply: str = "",
    status: str = "ok",
    stop_reason: str = "",
    todos: Sequence[Mapping[str, Any]] | None = None,
    tool_steps: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build the completion report for one finished turn.

    ``snapshot`` is the pre-turn snapshot stored in graph state. When it is
    missing (legacy checkpoints / direct runtime calls), the report still
    uses the tool-call fallback.
    """
    root: Path | None = None
    if isinstance(snapshot, Mapping) and snapshot.get("root"):
        root = Path(str(snapshot["root"]))
    elif workspace is not None:
        root = Path(workspace)
    else:
        root = current_workspace()

    snap_changes: list[dict[str, Any]] = []
    if isinstance(snapshot, Mapping) and snapshot.get("version") == SNAPSHOT_VERSION:
        after = capture_snapshot(root)
        snap_changes = diff_snapshots(snapshot, after)
    tool_changes = extract_tool_changes(messages, root)
    files = _merge_changes(snap_changes, tool_changes)
    checks = extract_checks(messages)

    remaining = [
        str(item.get("content") or item.get("id") or "")
        for item in (todos or [])
        if isinstance(item, Mapping) and item.get("status") != "completed"
    ]
    remaining = [item for item in remaining if item]

    if status == "interrupted":
        report_status = "interrupted"
    elif status == "error":
        report_status = "error"
    elif stop_reason or remaining:
        report_status = "stopped"
    else:
        report_status = "completed"

    actions = len(tool_steps) if tool_steps is not None else 0
    if not actions:
        actions = sum(
            1
            for message in messages
            if isinstance(message, AIMessage) and message.tool_calls
        )
    summary = _summarize_reply(reply) or _fallback_summary(files, actions)

    report: dict[str, Any] = {
        "status": report_status,
        "status_label": _STATUS_LABELS.get(report_status, report_status),
        "summary": summary,
        "files": files,
        "checks": checks,
        "remaining": remaining,
        "stop_reason": stop_reason,
        "actions": actions,
    }
    report["markdown"] = render_report_markdown(report)
    return report


__all__ = [
    "SNAPSHOT_VERSION",
    "build_turn_report",
    "capture_snapshot",
    "diff_snapshots",
    "extract_checks",
    "extract_tool_changes",
    "render_report_markdown",
]
