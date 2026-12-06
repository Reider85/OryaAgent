"""Tool: pkg - unified package-manager wrapper (P-37).

Contract (analytics/PROMPT_PRODUCTION.md, prompt B.3)::

    pkg(ecosystem, action, args=None, cwd=None) -> str

* **Command matrix**: a fixed ``(ecosystem, action)`` allowlist - npm,
  pip/uv, cargo and go. Anything outside the matrix raises ToolException;
  no shell is ever involved.
* **Strict argv**: every model-supplied argument is checked for injection,
  restricted to a safe character set and rejected when it looks like an
  option. Package registries/index URLs may only come from Settings
  (``ORYA_PKG_*``), never from the model.
* **Execution**: the shared ``app.tools._subprocess`` seam (P-36) with a
  600 s timeout, allowlisted environment and kill-on-timeout/cancel.
* **Permissions**: install/audit always require approval; run/build/test
  require approval in strict mode. See ``app.core.permissions``.
* **Output**: one JSON document framed as untrusted content, with the
  same head/tail truncation and line dedup as bash and git.

Usage::

    from app.tools import pkg

    await pkg.ainvoke({"ecosystem": "uv", "action": "install"})
    await pkg.ainvoke({"ecosystem": "npm", "action": "run", "args": ["build"]})
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlsplit

from langchain_core.tools import InjectedToolArg, ToolException, tool
from pydantic import BaseModel, Field

from app.core.config import get_settings
from app.core.observability.spans import emit_span
from app.core.security import (
    check_injection,
    injection_warning,
    session_id_from_config,
)
from app.core.workspace import current_workspace
from app.tools import _subprocess
from app.tools._file_ops import render_payload
from app.tools._subprocess import (
    ProcHandle,
    build_allowlist_env,
    dedup_lines,
    truncate_stream,
)
from app.tools._validators import validate_path
from app.tools.sandbox import get_sandbox_spec

logger = logging.getLogger(__name__)


class PkgToolArgs(BaseModel):
    """Explicit schema: LangChain renames an inferred ``args`` field to v__args."""

    ecosystem: Literal["npm", "pip", "cargo", "go", "uv"] = Field(
        description="Package ecosystem: npm, pip, cargo, go or uv."
    )
    action: Literal["install", "run", "build", "test", "audit"] = Field(
        description="Action: install, run, build, test or audit."
    )
    args: list[str] | None = Field(
        default=None,
        description="Package names, script name, flags or a uv-run command. No URLs.",
    )
    cwd: str | None = Field(
        default=None,
        description="Working directory (relative to the workspace or inside ~/.orya).",
    )


ECOSYSTEMS = ("npm", "pip", "cargo", "go", "uv")
ACTIONS = ("install", "run", "build", "test", "audit")

DEFAULT_TIMEOUT_S = 600.0
MAX_OUTPUT_CHARS = 50_000
OUTPUT_HEAD_CHARS = 25_000
OUTPUT_TAIL_CHARS = 25_000

COMMAND_MATRIX: dict[tuple[str, str], tuple[str, ...]] = {
    ("npm", "install"): ("npm", "install"),
    ("npm", "run"): ("npm", "run"),
    ("npm", "audit"): ("npm", "audit"),
    ("pip", "install"): ("uv", "pip", "install"),
    ("uv", "install"): ("uv", "pip", "install"),
    ("uv", "run"): ("uv", "run"),
    ("cargo", "build"): ("cargo", "build"),
    ("cargo", "test"): ("cargo", "test"),
    ("cargo", "audit"): ("cargo", "audit"),
    ("go", "build"): ("go", "build"),
    ("go", "test"): ("go", "test"),
    ("go", "audit"): ("govulncheck",),
    ("pip", "audit"): ("pip-audit",),
    ("uv", "audit"): ("pip-audit",),
}

_ALLOWED_FLAGS: dict[tuple[str, str], frozenset[str]] = {
    ("cargo", "build"): frozenset({"--release", "--locked", "--all-targets"}),
    ("cargo", "test"): frozenset({"--locked", "--all-targets"}),
    ("npm", "audit"): frozenset({"--omit=dev"}),
}

_UV_RUN_COMMANDS = frozenset({"pytest", "ruff", "python"})
_UV_RUN_FLAGS: dict[str, frozenset[str]] = {
    "pytest": frozenset({"-q", "-x", "-v", "--tb=short"}),
    "ruff": frozenset({"check", "format", "--fix"}),
}

_ARG_RE = re.compile(r"^[A-Za-z0-9_./@~^*<>=!+,\-:]+$")
_FORBIDDEN_OPTIONS = frozenset(
    {
        "--index-url",
        "--extra-index-url",
        "-i",
        "--registry",
        "--trusted-host",
        "--proxy",
        "--cert",
        "--global-style",
        "--user",
    }
)


def _check_arg(value: str, label: str, *, allow_option: bool = False) -> str:
    """Reject injections, option-looking values and unsafe characters."""
    pattern = check_injection(value, source="tool.pkg.argument")
    if pattern is not None:
        raise ToolException(f"Possible prompt injection in pkg {label}: {pattern}")
    if (
        not value
        or _ARG_RE.fullmatch(value) is None
        or (value.startswith("-") and not allow_option)
        or value.split("=", 1)[0] in _FORBIDDEN_OPTIONS
    ):
        raise ToolException(f"Invalid pkg {label}: {value!r}")
    return value


def _validate_flags(ecosystem: str, action: str, args: list[str]) -> list[str]:
    """Keep only flags the matrix explicitly allows for this command."""
    if (ecosystem, action) == ("uv", "run"):
        return args
    allowed = _ALLOWED_FLAGS.get((ecosystem, action), frozenset())
    result: list[str] = []
    for flag in args:
        if flag.startswith("-") and flag not in allowed:
            raise ToolException(
                f"Flag {flag!r} is not allowed for pkg {ecosystem} {action}"
            )
        result.append(flag)
    return result


async def _npm_script(cwd: Path, script: str) -> str:
    """Read package.json and verify the requested script exists."""
    package_json = cwd / "package.json"

    def read() -> dict:
        try:
            with package_json.open(encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError) as exc:
            raise ToolException(f"Cannot read {package_json}: {exc}") from exc
        if not isinstance(data, dict) or not isinstance(data.get("scripts"), dict):
            raise ToolException(f"No scripts section in {package_json}")
        return data

    data = await asyncio.to_thread(read)
    if script not in data["scripts"]:
        raise ToolException(f"Unknown npm script {script!r} in {package_json}")
    return script


def _uv_run_args(args: list[str]) -> list[str]:
    """Validate the allowlisted command and its arguments for ``uv run``."""
    if not args:
        raise ToolException("pkg uv run requires a command (pytest, ruff or python)")
    command = _check_arg(args[0], "command")
    if command not in _UV_RUN_COMMANDS:
        raise ToolException(f"Command {command!r} is not allowed for pkg uv run")
    rest = args[1:]
    if command == "python":
        if len(rest) != 1:
            raise ToolException("pkg uv run python accepts exactly one script path")
        return [command, str(validate_path(rest[0]))]
    allowed = _UV_RUN_FLAGS[command]
    for flag in rest:
        if flag.startswith("-") and flag not in allowed:
            raise ToolException(f"Flag {flag!r} is not allowed for uv run {command}")
        _check_arg(flag, "argument", allow_option=flag in allowed)
    return [command, *rest]


def _validate_url(value: str, label: str) -> str:
    """Only https URLs from settings may become registry/index options."""
    parts = urlsplit(value)
    if (
        parts.scheme != "https"
        or not parts.netloc
        or parts.username
        or parts.password
        or parts.fragment
    ):
        raise ToolException(f"Invalid {label} in settings: {value!r}")
    return value


def _source_args(ecosystem: str, action: str) -> list[str]:
    """Add index/registry options sourced exclusively from settings."""
    settings = get_settings()
    if action == "install" and ecosystem in {"pip", "uv"}:
        urls = [
            _validate_url(url, "ORYA_PKG_PIP_INDEX_URLS")
            for url in settings.pkg_pip_index_urls_list
        ]
        result: list[str] = []
        for index, url in enumerate(urls):
            result.extend(["--index-url" if index == 0 else "--extra-index-url", url])
        return result
    if ecosystem == "npm":
        urls = [
            _validate_url(url, "ORYA_PKG_NPM_REGISTRIES")
            for url in settings.pkg_npm_registries_list
        ]
        return ["--registry", urls[0]] if urls else []
    return []


async def _build_argv(
    ecosystem: str, action: str, args: list[str], cwd: Path
) -> list[str]:
    """Build the full argv after all model arguments have been validated."""
    key = (ecosystem, action)
    if key not in COMMAND_MATRIX:
        allowed = ", ".join(f"{e} {a}" for e, a in sorted(COMMAND_MATRIX))
        raise ToolException(
            f"Unsupported pkg command {ecosystem} {action}; allowed: {allowed}"
        )

    allowed_flags = set(_ALLOWED_FLAGS.get(key, frozenset()))
    if key == ("uv", "run"):
        allowed_flags.update(flag for flags in _UV_RUN_FLAGS.values() for flag in flags)
    checked = [
        _check_arg(arg, "argument", allow_option=arg in allowed_flags) for arg in args
    ]
    checked = _validate_flags(ecosystem, action, checked)

    if key == ("uv", "install") and not checked:
        base = ["uv", "sync"]
    else:
        base = list(COMMAND_MATRIX[key])

    if key == ("npm", "run"):
        if len(checked) != 1:
            raise ToolException("pkg npm run requires exactly one script name")
        tail = [await _npm_script(cwd, checked[0])]
    elif key == ("uv", "run"):
        tail = _uv_run_args(checked)
    elif key in {("go", "build"), ("go", "test"), ("go", "audit")}:
        if checked:
            raise ToolException(f"pkg {ecosystem} {action} takes no arguments")
        tail = ["./..."]
    elif key[1] == "audit":
        if checked and checked != ["--omit=dev"]:
            raise ToolException(f"pkg {ecosystem} audit takes no arguments")
        tail = checked
    elif key in {("uv", "install"), ("uv", "run")}:
        tail = checked
    else:
        tail = checked

    if base[0] == "uv" and ecosystem == "pip" and shutil.which("uv") is None:
        base = ["pip", *base[2:]]

    return [*base, *tail, *_source_args(ecosystem, action)]


def resolve_executable(name: str) -> str:
    """Return an executable path or a readable ToolException."""
    executable = shutil.which(name)
    if executable is None:
        raise ToolException(f"{name} executable not found on PATH")
    return executable


async def _run_pkg_async(
    argv: list[str], timeout: float, cwd: Path, env: dict[str, str]
) -> tuple[str, str, int, float]:
    """Asyncio-subprocess path (POSIX / Windows Proactor)."""
    return await _subprocess.execute_asyncio(argv, timeout, cwd, env)


async def _run_pkg_sync(
    argv: list[str], timeout: float, cwd: Path, env: dict[str, str]
) -> tuple[str, str, int, float]:
    """Thread path for Windows Selector; kills the process on cancel."""
    handle = ProcHandle()
    try:
        return await _subprocess.execute_in_thread(argv, timeout, cwd, env, handle)
    except asyncio.CancelledError:
        handle.cancel()
        raise


def _select_pkg_executor():  # noqa: ANN202
    """Choose the executor matching the running loop (monkeypatchable seam)."""
    if _subprocess.supports_asyncio_subprocess():
        return _run_pkg_async
    return _run_pkg_sync


@tool("pkg", args_schema=PkgToolArgs)
async def pkg(
    ecosystem: Annotated[
        Literal["npm", "pip", "cargo", "go", "uv"],
        "Package ecosystem: npm, pip, cargo, go or uv.",
    ],
    action: Annotated[
        Literal["install", "run", "build", "test", "audit"],
        "Action: install, run, build, test or audit.",
    ],
    args: Annotated[
        list[str] | None,
        "Package names, script name, flags or a uv-run command. No URLs or options.",
    ] = None,
    cwd: Annotated[
        str | None,
        "Working directory (relative to the workspace or inside ~/.orya). Default: workspace.",
    ] = None,
    runtime: Annotated[
        object,
        InjectedToolArg,
        "Injected by the ToolNode; carries the session id for the injection audit.",
    ] = None,
) -> str:
    """Run one package-manager command and return a single JSON document.

    ``uv install`` with no packages runs ``uv sync``; with package names it
    runs ``uv pip install``. Install/audit need approval, and registry/index
    URLs are only ever read from the operator's ORYA_PKG_* settings.
    Output is untrusted data wrapped in untrusted-content markers.
    """
    if ecosystem not in ECOSYSTEMS or action not in ACTIONS:
        raise ToolException(f"Unknown pkg ecosystem/action: {ecosystem} {action}")
    resolved_cwd = validate_path(cwd) if cwd else current_workspace().resolve()
    if not await asyncio.to_thread(resolved_cwd.is_dir):
        raise ToolException(f"Not a directory: {resolved_cwd}")

    call_args = {
        "ecosystem": ecosystem,
        "action": action,
        "args": args or [],
        "cwd": str(resolved_cwd),
    }
    argv = await _build_argv(ecosystem, action, args or [], resolved_cwd)
    executable = resolve_executable(argv[0])
    argv = [executable, *argv[1:]]

    spec = get_sandbox_spec()
    env = build_allowlist_env(None, spec)
    session_id = session_id_from_config(getattr(runtime, "config", None))
    emit_span(
        span_type="tool.pkg",
        name=f"tool.pkg:{ecosystem}.{action}",
        attributes={
            "pkg.ecosystem": ecosystem,
            "pkg.action": action,
            "pkg.arg_count": len(args or []),
        },
    )
    try:
        stdout, stderr, exit_code, duration_ms = await _select_pkg_executor()(
            argv, DEFAULT_TIMEOUT_S, resolved_cwd, env
        )
    except TimeoutError as exc:
        raise ToolException(
            f"pkg {ecosystem} {action} timed out after {DEFAULT_TIMEOUT_S}s"
        ) from exc

    truncated = len(stdout) > MAX_OUTPUT_CHARS or len(stderr) > MAX_OUTPUT_CHARS
    pattern = check_injection(stdout, source="tool.pkg", session_id=session_id) or (
        check_injection(stderr, source="tool.pkg", session_id=session_id)
    )
    payload: dict[str, object] = {
        "ecosystem": ecosystem,
        "action": action,
        "exit_code": exit_code,
        "stdout": truncate_stream(
            dedup_lines(stdout),
            max_chars=MAX_OUTPUT_CHARS,
            head_chars=OUTPUT_HEAD_CHARS,
            tail_chars=OUTPUT_TAIL_CHARS,
        ),
        "stderr": truncate_stream(
            dedup_lines(stderr),
            max_chars=MAX_OUTPUT_CHARS,
            head_chars=OUTPUT_HEAD_CHARS,
            tail_chars=OUTPUT_TAIL_CHARS,
        ),
        "duration_ms": duration_ms,
        "truncated": truncated,
    }
    if pattern is not None:
        payload["injection_warning"] = injection_warning(pattern)
    return render_payload(payload, tool="pkg", args=call_args, runtime=runtime)
