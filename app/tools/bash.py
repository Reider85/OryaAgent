"""Tool: bash - execute shell commands with token-efficient output (M-10).

Contract (PROMPT_MVP M-10, BACKLOG5 M-10)::

    bash(command, timeout=30, cwd=None, env=None) -> str

Behaviour:

* **JSON output**: returns a JSON document with ``stdout``, ``stderr``,
  ``exit_code``, ``duration_ms`` and ``truncated``.
* **Token efficiency (M-23)**: streams longer than 5000 chars are cut to
  first 2500 chars + ``... [N chars truncated] ...`` + last 2500 chars
  (char-based, so a single 200 KB line is cut too); 100+ identical
  consecutive lines collapse to ``... [100 identical lines] ...`` (dedup
  runs before truncation). ``truncated`` reports whether the *raw* output
  exceeded the cap - it is true when dedup alone had to drop lines as well.
* **Injection detection**: if raw stdout/stderr contains an injection
  pattern, the JSON carries ``injection_warning`` (``WARNING: possible
  prompt injection detected in [pattern_id]``). Deviation from BACKLOG5's
  "warning prefix": the warning lives *inside* the JSON document so the
  tool result stays one parseable object - prefixing would break the JSON
  contract the token-efficient format is built on.
* **Platform shells**: POSIX uses ``/bin/bash -lc``; Windows prefers a
  Win32 bash (Git Bash - the WSL System32 shim is skipped because it
  cannot run Windows toolchains) with ``cmd.exe /d /s /c`` fallback.
* **Timeout handling**: the subprocess is killed (terminate -> wait 5s ->
  kill) and the tool raises ``ToolException("Command timed out after
  {timeout}s")`` - a timed-out command never returns a partial result.
* **Abort handling**: if the agent loop cancels the tool call, the running
  process is killed before ``CancelledError`` propagates (``_ProcHandle``
  publishes the Popen handle from the worker thread to the event loop).
* **Environment filtering**: subprocess env is an allowlist (PATH, HOME,
  USER, LANG, LC_ALL, TERM, COLUMNS, LINES + Windows essentials + the
  explicit ``env`` argument). With sandbox enabled (P-08) proxy variables
  are injected to filter egress through a domain allowlist.
* **Sandbox (P-08)**: when ``ORYA_SANDBOX_ENABLED=true`` the command runs
  inside bwrap (Linux), sandbox-exec (macOS) or an attached Job Object
  (Windows) with memory/process/CPU limits; on timeout/cancel the whole
  process group is terminated.
* **Permission gating**: under strict policy this tool is gated by
  ``interrupt_before`` (M-13) - the graph pauses for user approval.
* **Output framing**: the JSON payload is wrapped with untrusted-content
  markers (``app/core/security.py``) so command output is never mistaken
  for instructions.

The subprocess runs in ``asyncio.to_thread`` rather than
``asyncio.create_subprocess_exec`` because Windows only supports asyncio
subprocesses on a Proactor loop while uvicorn runs a Selector loop on
Windows (see README); ``_ProcHandle`` restores kill-on-timeout/cancel on
top of the thread. The generic pieces live in ``app.tools._subprocess``
(P-36) and are shared with the ``git`` tool; this module keeps thin
wrappers so its existing monkeypatch seams stay stable.

Usage::

    from app.tools import bash

    await bash.ainvoke({"command": "echo hello"})
    await bash.ainvoke({"command": "ls -la", "timeout": 10, "cwd": "subdir"})
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import platform
import shutil
from pathlib import Path
from typing import Annotated

from langchain_core.tools import InjectedToolArg, ToolException, tool
from langgraph.prebuilt import ToolRuntime

from app.core.observability.spans import emit_span
from app.core.security import (
    check_injection,
    injection_warning,
    session_id_from_config,
    wrap_untrusted,
)
from app.core.workspace import current_workspace
from app.tools import _subprocess
from app.tools._subprocess import (
    DEDUP_THRESHOLD,
    MAX_CHARS_PER_STREAM,
    TRUNCATE_HEAD_CHARS,
    TRUNCATE_TAIL_CHARS,
)
from app.tools._subprocess import (
    ProcHandle as _BaseProcHandle,
)
from app.tools._subprocess import (
    build_allowlist_env as _build_allowlist_env,
)
from app.tools._subprocess import (
    dedup_lines as _dedup_lines,
)
from app.tools._subprocess import (
    terminate_process as _terminate_process,
)
from app.tools._subprocess import (
    truncate_stream as _truncate_stream,
)
from app.tools._validators import validate_path
from app.tools.sandbox import (
    SandboxSpec,
    build_sandbox_argv,
    get_sandbox_spec,
)

logger = logging.getLogger(__name__)

# Re-exported from the shared seam (P-36); tests import them from here.
__all__ = [
    "bash",
    "DEDUP_THRESHOLD",
    "MAX_CHARS_PER_STREAM",
    "TRUNCATE_HEAD_CHARS",
    "TRUNCATE_TAIL_CHARS",
]


def _is_wsl_bash(path: str) -> bool:
    """True for the WSL shim (``%SystemRoot%\\System32\\bash.exe``).

    The shim runs commands inside WSL, where Windows toolchains
    (venv python, pytest, npm ...) are not addressable - so for a Windows
    agent it is not a usable shell.
    """
    try:
        resolved = Path(path).resolve()
        system32 = (
            Path(os.environ.get("SystemRoot", "C:\\Windows")) / "System32"
        ).resolve()
    except OSError:
        return False
    return resolved.parent == system32


def _find_windows_bash() -> str | None:
    """Locate a Win32 bash (Git Bash); the WSL shim is excluded.

    Order: next to ``git.exe``, under the standard Git install dirs, then
    whatever ``PATH`` offers. Returns ``None`` when only the WSL shim (or
    no bash at all) is available.
    """
    candidates: list[str] = []
    git = shutil.which("git")
    if git:
        git_dir = Path(git).parent
        candidates.append(str(git_dir / "bash.exe"))  # cmd\bash.exe (rare)
        candidates.append(str(git_dir.parent / "bin" / "bash.exe"))  # Git\bin\bash.exe
    for env_var in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        base = os.environ.get(env_var)
        if base:
            candidates.append(str(Path(base) / "Git" / "bin" / "bash.exe"))
    path_bash = shutil.which("bash")
    if path_bash:
        candidates.append(path_bash)

    for candidate in candidates:
        if Path(candidate).is_file() and not _is_wsl_bash(candidate):
            return candidate
    return None


def _resolve_shell() -> list[str]:
    """Return shell command and arguments for the current platform.

    POSIX: ``["/bin/bash", "-lc"]``
    Windows: a Win32 bash (Git Bash) as ``[<bash>, "-lc"]`` if found -
    the WSL System32 shim is skipped - else ``["cmd.exe", "/d", "/s", "/c"]``.
    """
    if platform.system() == "Windows":
        win_bash = _find_windows_bash()
        if win_bash:
            return [win_bash, "-lc"]
        return ["cmd.exe", "/d", "/s", "/c"]
    else:
        # POSIX systems: use bash with login shell
        return ["/bin/bash", "-lc"]


def _build_output(
    stdout: str,
    stderr: str,
    exit_code: int,
    duration_ms: float,
    truncated: bool,
    injection_warning: str | None,
) -> str:
    """Build the JSON response and frame it as untrusted content."""
    result: dict[str, object] = {
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "truncated": truncated,
    }

    if injection_warning:
        result["injection_warning"] = injection_warning

    return wrap_untrusted(json.dumps(result, ensure_ascii=False))


class _ProcHandle(_BaseProcHandle):
    """Handle whose terminate hook resolves the module global at call time.

    Keeping the hook in ``bash`` preserves the monkeypatch seam used by
    ``tests.unit.test_tools.test_bash_cancel_kills_process``.
    """

    def __init__(self) -> None:
        super().__init__(terminate=lambda proc: _terminate_process(proc))


async def _execute_subprocess(
    command: str,
    shell: list[str],
    timeout: float,
    cwd: Path | None,
    env: dict[str, str],
    handle: _ProcHandle,
    spec: SandboxSpec | None = None,
) -> tuple[str, str, int, float]:
    """Build argv and execute it in a worker thread (see module docstring)."""
    if shell[0] == "cmd.exe":
        cmd_args = shell + [f'"{command}"']
    else:
        cmd_args = shell + [command]
    if spec is not None:
        cmd_args = build_sandbox_argv(cmd_args, cwd, spec)

    return await _subprocess.execute_in_thread(
        cmd_args, timeout, cwd, env, handle, spec, runner=_run_sync_subprocess
    )


def _run_sync_subprocess(
    cmd_args: list[str],
    timeout: float,
    cwd: Path | None,
    env: dict[str, str],
    handle: _ProcHandle,
    spec: SandboxSpec | None = None,
) -> tuple[str, str, int]:
    """Synchronous execution via the shared seam (worker thread)."""
    return _subprocess.run_sync(
        cmd_args, timeout, cwd, env, handle, spec, terminate=_terminate_process
    )


@tool
async def bash(
    command: Annotated[
        str,
        "Shell command to execute (POSIX syntax on POSIX, Windows cmd syntax on Windows).",
    ],
    timeout: Annotated[
        float,
        "Maximum execution time in seconds (default: 30, max: 600).",
    ] = 30.0,
    cwd: Annotated[
        str | None,
        "Working directory (relative to the session workspace, or inside ~/.orya). If None, uses the session workspace.",
    ] = None,
    env: Annotated[
        dict[str, str] | None,
        "Additional environment variables to set (merged with allowlist).",
    ] = None,
    runtime: Annotated[
        ToolRuntime | None,
        InjectedToolArg,
        "Injected by the ToolNode; carries the session id for the M-22 audit.",
    ] = None,
) -> str:
    """Execute a shell command and return structured JSON output.

    Use timeout to prevent long-running commands (a timeout kills the
    process and raises an error instead of returning partial output).
    cwd changes the working directory for the command only. env adds
    extra variables to the subprocess environment (filtered by security
    policy). Output is JSON with stdout, stderr, exit code, duration and
    truncation flag; over-long output is truncated and repeated lines are
    deduplicated to keep the tool result token-efficient.
    """
    # Validate timeout
    if timeout <= 0:
        raise ToolException("timeout must be > 0")
    if timeout > 600:
        raise ToolException("timeout must be <= 600")

    # Validate and resolve cwd (session workspace when not given)
    resolved_cwd = current_workspace()
    if cwd:
        resolved_cwd = validate_path(cwd)

    # Sandbox (P-08): None when disabled — default behaviour is untouched.
    spec = get_sandbox_spec()
    if spec is not None:
        emit_span(
            span_type="tool.sandbox",
            name=f"tool.sandbox:{spec.capability}",
            attributes={
                "sandbox.capability": spec.capability,
                "sandbox.egress_domains": ",".join(spec.egress_domains),
                "sandbox.memory_mb": spec.memory_mb,
                "sandbox.cpu_seconds": spec.cpu_seconds,
            },
        )

    # Build subprocess environment (sandbox proxy env wins over explicit env)
    subprocess_env = _build_allowlist_env(env, spec)

    # Resolve shell for platform
    shell = _resolve_shell()

    # Execute command; kill the process on timeout / task cancellation
    handle = _ProcHandle()
    try:
        stdout, stderr, exit_code, duration_ms = await _execute_subprocess(
            command,
            shell,
            timeout,
            resolved_cwd,
            subprocess_env,
            handle,
            spec,
        )
    except TimeoutError:
        raise ToolException(f"Command timed out after {timeout}s")
    except asyncio.CancelledError:
        handle.cancel()
        raise

    # truncation flag reflects the raw output size (before dedup/truncate)
    truncated = len(stdout) > MAX_CHARS_PER_STREAM or len(stderr) > MAX_CHARS_PER_STREAM

    # Token-efficient processing: dedup repeated lines, then cut over-long text
    processed_stdout = _truncate_stream(_dedup_lines(stdout))
    processed_stderr = _truncate_stream(_dedup_lines(stderr))

    # Injection detection runs on the raw output so a pattern is never
    # lost inside a truncated region; a hit is audited (M-22) and the
    # warning travels in the JSON payload.
    session_id = session_id_from_config(getattr(runtime, "config", None))
    pattern = check_injection(stdout, source="bash", session_id=session_id) or (
        check_injection(stderr, source="bash", session_id=session_id)
    )
    warning = injection_warning(pattern) if pattern else None

    return _build_output(
        processed_stdout,
        processed_stderr,
        exit_code,
        duration_ms,
        truncated,
        warning,
    )
