"""Shared subprocess execution seam for shell-backed tools (P-36).

Bash (M-10) and git (P-36) need the same behaviour: argv-only execution,
an environment allowlist, P-08 egress filtering, output truncation,
timeout/kill and cancellation safety. This module owns those pieces once.

Two execution paths are available with the same result contract
``(stdout, stderr, exit_code, duration_ms)``:

* :func:`execute_in_thread` — ``asyncio.to_thread`` + ``subprocess.Popen``.
  Required on Windows where uvicorn runs a Selector loop (asyncio
  subprocesses only work on Proactor there), and the path bash uses.
* :func:`execute_asyncio` — ``asyncio.create_subprocess_exec`` +
  ``asyncio.wait_for`` with kill-on-timeout/cancel. Used where the loop
  supports it (POSIX / Windows Proactor).

:func:`supports_asyncio_subprocess` picks the path; callers may override
it (monkeypatch) in tests. ``ProcHandle`` bridges the worker thread back
to the event loop so a cancelled tool call kills its process. An optional
``terminate`` callback lets callers keep their own monkeypatch seam.
"""

from __future__ import annotations

import asyncio
import os
import platform
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

from app.tools.sandbox import (
    SandboxSpec,
    WindowsJobObject,
    egress_env,
)

#: Max chars per stream before truncation (BACKLOG5 M-10).
MAX_CHARS_PER_STREAM = 5_000
#: Chars kept at the start / end of an over-long stream.
TRUNCATE_HEAD_CHARS = 2_500
TRUNCATE_TAIL_CHARS = 2_500
#: Threshold for deduplication: >= 100 identical consecutive lines collapse.
DEDUP_THRESHOLD = 100

SyncRunner = Callable[..., tuple[str, str, int]]
TerminateFn = Callable[[subprocess.Popen[str] | None], None]


def build_allowlist_env(
    explicit_env: dict[str, str] | None,
    spec: SandboxSpec | None = None,
) -> dict[str, str]:
    """Build subprocess env from allowlist + explicit env.

    Allowlist: PATH, HOME, USER, LANG, LC_ALL, TERM, COLUMNS, LINES
    Windows additions: SystemRoot, TEMP, TMP, COMSPEC, PATHEXT, USERPROFILE,
                       APPDATA, LOCALAPPDATA, SYSTEMDRIVE, WINDIR
    """
    allowlist = {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.environ.get("HOME", os.environ.get("USERPROFILE", "")),
        "USER": os.environ.get("USER", os.environ.get("USERNAME", "")),
        "LANG": os.environ.get("LANG", "C"),
        "LC_ALL": os.environ.get("LC_ALL", ""),
        "TERM": os.environ.get("TERM", "dumb"),
        "COLUMNS": os.environ.get("COLUMNS", "80"),
        "LINES": os.environ.get("LINES", "24"),
        "SystemRoot": os.environ.get("SystemRoot", ""),
        "TEMP": os.environ.get("TEMP", ""),
        "TMP": os.environ.get("TMP", ""),
        "COMSPEC": os.environ.get("COMSPEC", ""),
        "PATHEXT": os.environ.get("PATHEXT", ""),
        "USERPROFILE": os.environ.get("USERPROFILE", ""),
        "APPDATA": os.environ.get("APPDATA", ""),
        "LOCALAPPDATA": os.environ.get("LOCALAPPDATA", ""),
        "SYSTEMDRIVE": os.environ.get("SYSTEMDRIVE", ""),
        "WINDIR": os.environ.get("WINDIR", ""),
    }

    allowlist = {k: v for k, v in allowlist.items() if v}
    if explicit_env:
        allowlist.update(explicit_env)
    if spec is not None:
        allowlist.update(egress_env(spec))
    return allowlist


def dedup_lines(text: str) -> str:
    """Collapse runs of identical lines: >= 100 identical -> single marker."""
    lines = text.splitlines()
    if len(lines) < DEDUP_THRESHOLD:
        return text

    deduped = []
    i = 0
    while i < len(lines):
        j = i + 1
        while j < len(lines) and lines[j] == lines[i]:
            j += 1
        count = j - i
        if count >= DEDUP_THRESHOLD:
            deduped.append(f"... [{count} identical lines] ...")
        else:
            deduped.extend(lines[i:j])
        i = j
    return "\n".join(deduped)


def truncate_stream(
    text: str,
    *,
    max_chars: int = MAX_CHARS_PER_STREAM,
    head_chars: int = TRUNCATE_HEAD_CHARS,
    tail_chars: int = TRUNCATE_TAIL_CHARS,
) -> str:
    """Cut an over-long stream to head + marker + tail (char-based).

    Works on characters so a single huge line (e.g. minified JSON) is cut
    too; the head is trimmed back to the last line boundary when possible.
    """
    if len(text) <= max_chars:
        return text

    head = text[:head_chars]
    line_break = head.rfind("\n")
    if line_break > 0:
        head = head[:line_break]
    tail = text[-tail_chars:]
    removed = len(text) - len(head) - len(tail)
    return f"{head}\n... [{removed} chars truncated] ...\n{tail}"


def terminate_process(proc: subprocess.Popen[str] | None) -> None:
    """terminate -> wait(5s) -> kill. Safe to call from any thread."""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=5)
    except Exception:  # best-effort escalation to kill
        try:
            proc.kill()
            proc.wait(timeout=5)
        except Exception:  # process already gone
            pass


class ProcHandle:
    """Thread-safe bridge from the worker thread to the event loop.

    The thread registers its ``Popen`` handle here; the event loop then
    terminates the process on timeout or task cancellation even though
    Windows cannot spawn subprocesses on the Selector event loop.
    """

    __slots__ = ("_job", "_lock", "_proc", "_cancelled", "_terminate")

    def __init__(self, terminate: TerminateFn | None = None) -> None:
        self._lock = threading.Lock()
        self._proc: subprocess.Popen[str] | None = None
        self._job: WindowsJobObject | None = None
        self._cancelled = False
        self._terminate = terminate or terminate_process

    @property
    def cancelled(self) -> bool:
        with self._lock:
            return self._cancelled

    def attach(self, proc: subprocess.Popen[str]) -> None:
        """Register the freshly spawned process, killing it if we lost a race."""
        with self._lock:
            self._proc = proc
            cancelled = self._cancelled
        if cancelled:
            self._terminate(proc)

    def attach_job(self, job: WindowsJobObject) -> None:
        """Register the sandbox job so cancellation kills the whole group."""
        with self._lock:
            self._job = job
            cancelled = self._cancelled
        if cancelled:
            job.terminate()

    def cancel(self) -> None:
        """Mark the handle cancelled and kill the process if it is running."""
        with self._lock:
            self._cancelled = True
            proc = self._proc
            job = self._job
        self._terminate(proc)
        if job is not None:
            job.terminate()


def run_sync(
    cmd_args: list[str],
    timeout: float,
    cwd: Path | None,
    env: dict[str, str],
    handle: ProcHandle,
    spec: SandboxSpec | None = None,
    *,
    terminate: TerminateFn | None = None,
) -> tuple[str, str, int]:
    """Synchronous subprocess execution (runs in a worker thread).

    Returns ``(stdout, stderr, returncode)``. Raises ``TimeoutError`` after
    killing the process when ``timeout`` is exceeded.
    """
    if handle.cancelled:
        return "", "", -1

    proc = subprocess.Popen(
        cmd_args,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        cwd=str(cwd) if cwd else None,
        env=env,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    handle.attach(proc)

    job: WindowsJobObject | None = None
    if spec is not None and spec.capability == "job-objects":
        job = WindowsJobObject(spec)
        if job.active:
            job.attach(proc.pid)
            handle.attach_job(job)

    try:
        stdout, stderr = proc.communicate(timeout=timeout)
        return stdout, stderr, proc.returncode or 0
    except subprocess.TimeoutExpired:
        (terminate or terminate_process)(proc)
        if job is not None:
            job.terminate()
        raise TimeoutError(f"Command timed out after {timeout}s")
    finally:
        if job is not None:
            job.close()


async def execute_in_thread(
    cmd_args: list[str],
    timeout: float,
    cwd: Path | None,
    env: dict[str, str],
    handle: ProcHandle,
    spec: SandboxSpec | None = None,
    *,
    runner: SyncRunner | None = None,
) -> tuple[str, str, int, float]:
    """Execute argv in a worker thread; return stdout/stderr/code/ms.

    ``runner`` is injectable so callers can keep their own monkeypatch seam
    (bash patches ``bash._run_sync_subprocess``).
    """
    start_time = time.monotonic()
    try:
        stdout, stderr, returncode = await asyncio.to_thread(
            runner or run_sync, cmd_args, timeout, cwd, env, handle, spec
        )
    except TimeoutError:
        raise
    except Exception as exc:  # e.g. executable not found -> JSON error result
        return "", str(exc), 1, (time.monotonic() - start_time) * 1000
    return stdout, stderr, returncode, (time.monotonic() - start_time) * 1000


async def execute_asyncio(
    cmd_args: list[str],
    timeout: float,
    cwd: Path | None,
    env: dict[str, str],
) -> tuple[str, str, int, float]:
    """Execute argv with ``asyncio.create_subprocess_exec`` (POSIX/Proactor).

    Kills the process on timeout/cancel; spawn failures become a normal
    ``(stderr, exit_code=1)`` result just like the thread path.
    """
    start_time = time.monotonic()
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd_args,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=str(cwd) if cwd else None,
            env=env,
        )
    except (OSError, ValueError) as exc:
        return "", str(exc), 1, (time.monotonic() - start_time) * 1000

    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        raise TimeoutError(f"Command timed out after {timeout}s")
    except asyncio.CancelledError:
        proc.kill()
        await proc.wait()
        raise

    duration_ms = (time.monotonic() - start_time) * 1000
    return (
        stdout.decode("utf-8", errors="replace"),
        stderr.decode("utf-8", errors="replace"),
        proc.returncode or 0,
        duration_ms,
    )


def supports_asyncio_subprocess() -> bool:
    """True when asyncio subprocesses work on the running loop/platform.

    Windows only supports them on Proactor; uvicorn uses Selector there, so
    shell-backed tools must fall back to the thread path.
    """
    if platform.system() != "Windows":
        return True
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return False
    return isinstance(loop, asyncio.ProactorEventLoop)
