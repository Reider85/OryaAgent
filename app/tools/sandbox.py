"""Tool: sandbox - bwrap / sandbox-exec / Job Objects wrapper for bash (P-08).

Linux: bubblewrap (user/pid namespaces, optional egress via proxy env), with
best-effort cgroup limits via ``systemd-run`` when available.
macOS: ``sandbox-exec`` profile (FS limited to workspace + temp dir, network
denied unless an egress allowlist is configured).
Windows: native Job Objects via ctypes (memory/process/CPU limits, kill-on-close)
with a no-op fallback when the API is unavailable.

Egress filtering is implemented through proxy environment variables injected
into the bash allowlist env plus the existing deny-rules in ``permissions.py``
(no root/iptables required).
"""

from __future__ import annotations

import ctypes
import logging
import platform
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from app.core.config import get_settings
from app.core.workspace import current_workspace

if TYPE_CHECKING:
    from collections.abc import Sequence

    from app.core.config import Settings

logger = logging.getLogger(__name__)

# --- Windows Job Object ctypes structures (safe to define on any OS) -------


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_longlong),
        ("PerJobUserTimeLimit", ctypes.c_longlong),
        ("LimitFlags", ctypes.c_ulong),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_ulong),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_ulong),
        ("SchedulingClass", ctypes.c_ulong),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", ctypes.c_byte * 48),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


_JOB_OBJECT_LIMIT_ACTIVE_PROCESS = 0x00000008
_JOB_OBJECT_LIMIT_PROCESS_MEMORY = 0x00000100
_JOB_OBJECT_LIMIT_JOB_MEMORY = 0x00000200
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_LIMIT_FLAGS = (
    _JOB_OBJECT_LIMIT_ACTIVE_PROCESS
    | _JOB_OBJECT_LIMIT_PROCESS_MEMORY
    | _JOB_OBJECT_LIMIT_JOB_MEMORY
    | _JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
)
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001


@dataclass(frozen=True, slots=True)
class SandboxSpec:
    """Effective sandbox configuration for one bash invocation (P-08)."""

    workspace: Path
    temp_dir: Path
    capability: str
    egress_domains: tuple[str, ...] = ()
    proxy_url: str = "http://127.0.0.1:8899"
    memory_mb: int = 2048
    cpu_seconds: int = 300
    max_processes: int = 10


def get_sandbox_spec(settings: Settings | None = None) -> SandboxSpec | None:
    """Build the sandbox spec from settings; ``None`` when disabled/unavailable.

    Fail-closed: a requested but unavailable sandbox disables execution instead
    of silently running unsandboxed.
    """
    if settings is None:
        settings = get_settings()
    if not settings.sandbox_enabled:
        return None

    capability = sandbox_capability()
    if capability is None:
        logger.warning("Sandbox requested but unavailable on %s", platform.system())
        return None

    workspace = current_workspace()
    temp_dir = settings.sandbox_tmp_dir / f"tmp_{Path.cwd().name}"
    try:
        temp_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning("Cannot create sandbox temp dir %s: %s", temp_dir, exc)

    return SandboxSpec(
        workspace=workspace,
        temp_dir=temp_dir,
        capability=capability,
        egress_domains=tuple(settings.sandbox_egress_domains),
        proxy_url=settings.sandbox_proxy_url,
        memory_mb=settings.sandbox_memory_mb,
        cpu_seconds=settings.sandbox_cpu_seconds,
        max_processes=settings.sandbox_max_processes,
    )


def sandbox_capability() -> str | None:
    """Return the native sandbox backend for this OS, or ``None``."""
    system = platform.system()
    if system == "Linux" and shutil.which("bwrap"):
        return "bwrap"
    if system == "Darwin" and shutil.which("sandbox-exec"):
        return "sandbox-exec"
    if system == "Windows" and can_create_job_object():
        return "job-objects"
    return None


def _kernel32() -> ctypes.CDLL | None:
    if platform.system() != "Windows":
        return None
    try:
        return ctypes.WinDLL("kernel32", use_last_error=True)
    except OSError as exc:
        logger.debug("kernel32 unavailable: %s", exc)
        return None


def _configure_kernel32(k32: ctypes.CDLL) -> None:
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    k32.CreateJobObjectW.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [ctypes.c_ulong, ctypes.c_int, ctypes.c_ulong]
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    k32.AssignProcessToJobObject.restype = ctypes.c_int
    k32.SetInformationJobObject.argtypes = [
        ctypes.c_void_p,
        ctypes.c_int,
        ctypes.c_void_p,
        ctypes.c_ulong,
    ]
    k32.SetInformationJobObject.restype = ctypes.c_int
    k32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_ulong]
    k32.TerminateJobObject.restype = ctypes.c_int
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    k32.CloseHandle.restype = ctypes.c_int


def can_create_job_object() -> bool:
    """Probe the Windows Job Objects API without leaving a job behind."""
    k32 = _kernel32()
    if k32 is None:
        return False
    try:
        _configure_kernel32(k32)
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return False
        k32.CloseHandle(ctypes.c_void_p(job))
        return True
    except Exception as exc:
        logger.debug("Job Objects unavailable: %s", exc)
        return False


class WindowsJobObject:
    """Job Object wrapper: attach spawned processes and kill them as a group.

    No-op on non-Windows hosts or when the API is unavailable, so callers can
    use it unconditionally.
    """

    def __init__(self, spec: SandboxSpec) -> None:
        self._k32 = _kernel32()
        self._handle: int | None = None
        if self._k32 is None:
            return
        try:
            _configure_kernel32(self._k32)
            self._handle = self._k32.CreateJobObjectW(None, None)
            if not self._handle:
                logger.warning("CreateJobObjectW failed; sandbox runs unsandboxed")
                return

            info = _ExtendedLimitInformation()
            basic = info.BasicLimitInformation
            basic.LimitFlags = _JOB_LIMIT_FLAGS
            basic.ActiveProcessLimit = spec.max_processes
            basic.PerJobUserTimeLimit = spec.cpu_seconds * 10_000_000
            memory = spec.memory_mb * 1024 * 1024
            info.ProcessMemoryLimit = memory
            info.JobMemoryLimit = memory
            self._k32.SetInformationJobObject(
                ctypes.c_void_p(self._handle),
                _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
                ctypes.byref(info),
                ctypes.sizeof(info),
            )
        except Exception as exc:
            logger.warning("Job Object setup failed: %s", exc)
            self.close()

    @property
    def active(self) -> bool:
        return self._handle is not None and self._k32 is not None

    def attach(self, pid: int) -> None:
        """Attach a running process (and its children) to the job."""
        if not self.active or self._k32 is None or self._handle is None:
            return
        try:
            process = self._k32.OpenProcess(
                _PROCESS_SET_QUOTA | _PROCESS_TERMINATE, False, pid
            )
            if not process:
                logger.warning("OpenProcess(%s) failed", pid)
                return
            try:
                self._k32.AssignProcessToJobObject(
                    ctypes.c_void_p(self._handle), ctypes.c_void_p(process)
                )
            finally:
                self._k32.CloseHandle(ctypes.c_void_p(process))
        except Exception as exc:
            logger.warning("AssignProcessToJobObject failed: %s", exc)

    def terminate(self) -> None:
        """Terminate the whole process tree and release the job."""
        if self._k32 is None or self._handle is None:
            return
        try:
            self._k32.TerminateJobObject(ctypes.c_void_p(self._handle), 1)
        except Exception as exc:
            logger.warning("TerminateJobObject failed: %s", exc)
        finally:
            self.close()

    def close(self) -> None:
        if self._k32 is not None and self._handle is not None:
            try:
                self._k32.CloseHandle(ctypes.c_void_p(self._handle))
            except Exception as exc:
                logger.debug("CloseHandle failed: %s", exc)
        self._handle = None

    def __enter__(self) -> WindowsJobObject:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.terminate()


def build_sandbox_argv(
    cmd_args: Sequence[str], cwd: Path | None, spec: SandboxSpec
) -> list[str]:
    """Return the argv to execute, wrapped for the spec's native backend."""
    if spec.capability == "bwrap":
        return _bwrap_argv(cmd_args, cwd, spec)
    if spec.capability == "sandbox-exec":
        return _sandbox_exec_argv(cmd_args, spec)
    return list(cmd_args)


def _bwrap_argv(
    cmd_args: Sequence[str], cwd: Path | None, spec: SandboxSpec
) -> list[str]:
    argv: list[str] = ["bwrap", "--unshare-user", "--unshare-pid"]
    if not spec.egress_domains:
        argv.append("--unshare-net")
    argv.extend(["--die-with-parent"])
    workspace = str(spec.workspace)
    argv.extend(["--bind", workspace, workspace])
    temp = str(spec.temp_dir)
    argv.extend(["--bind", temp, temp])
    argv.extend(["--tmpfs", "/tmp"])
    if cwd is not None:
        argv.extend(["--chdir", str(cwd)])
    argv.append("--")
    argv.extend(cmd_args)
    return _with_systemd_limits(argv, spec)


def _with_systemd_limits(argv: list[str], spec: SandboxSpec) -> list[str]:
    """Add best-effort cgroup memory/process limits when systemd-run exists."""
    if shutil.which("systemd-run") is None:
        return argv
    return [
        "systemd-run",
        "--user",
        "--scope",
        "--quiet",
        "-p",
        f"MemoryMax={spec.memory_mb}M",
        "-p",
        f"TasksMax={spec.max_processes}",
        "--",
        *argv,
    ]


def _sandbox_exec_argv(cmd_args: Sequence[str], spec: SandboxSpec) -> list[str]:
    workspace = str(spec.workspace).replace('"', '\\"')
    temp = str(spec.temp_dir).replace('"', '\\"')
    network = "(allow network* (remote ip))" if spec.egress_domains else ""
    profile = "\n".join(
        [
            "(version 1)",
            "(deny default)",
            "(allow process-exec)",
            f'(allow file-read* (subpath "{workspace}") (subpath "{temp}"))',
            f'(allow file-write* (subpath "{workspace}") (subpath "{temp}"))',
            network,
        ]
    )
    return ["sandbox-exec", "-p", profile, *cmd_args]


def egress_env(spec: SandboxSpec) -> dict[str, str]:
    """Proxy env vars that force egress through the allowlist proxy (or a sink)."""
    proxy = spec.proxy_url if spec.egress_domains else "http://127.0.0.1:9"
    no_proxy = "localhost,127.0.0.1"
    return {
        "HTTP_PROXY": proxy,
        "HTTPS_PROXY": proxy,
        "ALL_PROXY": proxy,
        "http_proxy": proxy,
        "https_proxy": proxy,
        "all_proxy": proxy,
        "NO_PROXY": no_proxy,
        "no_proxy": no_proxy,
    }


def is_sensitive_path(text: str) -> bool:
    """True when a tool call touches credentials even in auto mode (ADR-004)."""
    lowered = text.lower()
    markers = (
        ".ssh",
        ".env",
        "credentials",
        "id_rsa",
        ".aws",
        ".gnupg",
        "/etc/shadow",
        "service_account.json",
        "secrets",
    )
    return any(marker in lowered for marker in markers)
