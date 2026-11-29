"""Sandbox backend tests (P-08) — argv builders, egress env, Job Objects."""

from __future__ import annotations

import platform
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.tools import sandbox
from app.tools.sandbox import (
    SandboxSpec,
    WindowsJobObject,
    build_sandbox_argv,
    egress_env,
    get_sandbox_spec,
    is_sensitive_path,
    sandbox_capability,
)


def _spec(
    *,
    capability: str = "bwrap",
    domains: tuple[str, ...] = (),
    memory_mb: int = 2048,
    cpu_seconds: int = 300,
    max_processes: int = 10,
) -> SandboxSpec:
    return SandboxSpec(
        workspace=Path("/workspace"),
        temp_dir=Path("/workspace/.tmp"),
        capability=capability,
        egress_domains=domains,
        proxy_url="http://127.0.0.1:8899",
        memory_mb=memory_mb,
        cpu_seconds=cpu_seconds,
        max_processes=max_processes,
    )


def _settings(**overrides: object) -> SimpleNamespace:
    values: dict[str, object] = {
        "sandbox_enabled": True,
        "sandbox_egress_domains": [],
        "sandbox_proxy_url": "http://127.0.0.1:8899",
        "sandbox_memory_mb": 2048,
        "sandbox_cpu_seconds": 300,
        "sandbox_max_processes": 10,
        "sandbox_tmp_dir": Path.home() / ".orya" / "sandbox",
    }
    values.update(overrides)
    return SimpleNamespace(**values)


# --- capability detection ---------------------------------------------------


def test_capability_bwrap_on_linux(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/usr/bin/bwrap")
    assert sandbox_capability() == "bwrap"


def test_capability_none_on_linux_without_bwrap(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    assert sandbox_capability() is None


def test_capability_sandbox_exec_on_macos(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: "/usr/bin/sandbox-exec")
    assert sandbox_capability() == "sandbox-exec"


@pytest.mark.parametrize(
    ("available", "expected"),
    [(True, "job-objects"), (False, None)],
)
def test_capability_job_objects_on_windows(
    monkeypatch: pytest.MonkeyPatch, available: bool, expected: str | None
):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(sandbox, "can_create_job_object", lambda: available)
    assert sandbox_capability() == expected


# --- spec loading (fail-closed) ---------------------------------------------


def test_no_spec_when_disabled(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "sandbox_capability", lambda: "bwrap")
    assert get_sandbox_spec(_settings(sandbox_enabled=False)) is None


def test_no_spec_when_capability_missing(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox, "sandbox_capability", lambda: None)
    assert get_sandbox_spec(_settings()) is None


def test_spec_from_settings(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    monkeypatch.setattr(sandbox, "sandbox_capability", lambda: "bwrap")
    spec = get_sandbox_spec(
        _settings(
            sandbox_tmp_dir=tmp_path / "sandbox",
            sandbox_egress_domains=["api.example.com"],
        )
    )
    assert spec is not None
    assert spec.capability == "bwrap"
    assert spec.egress_domains == ("api.example.com",)
    assert spec.temp_dir.exists()


# --- argv builders ----------------------------------------------------------


def test_bwrap_denies_network_without_domains(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    argv = build_sandbox_argv(
        ["/bin/bash", "-lc", "echo hi"], Path("/workspace"), _spec()
    )
    assert argv[0] == "bwrap"
    assert "--unshare-net" in argv
    assert "--unshare-user" in argv
    assert argv[-3:] == ["/bin/bash", "-lc", "echo hi"]
    assert "--chdir" in argv


def test_bwrap_allows_network_with_domains(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(sandbox.shutil, "which", lambda name: None)
    argv = build_sandbox_argv(
        ["/bin/bash", "-lc", "pip install x"],
        Path("/workspace"),
        _spec(domains=("pypi.org",)),
    )
    assert "--unshare-net" not in argv


def test_bwrap_adds_systemd_limits_when_available(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(
        sandbox.shutil,
        "which",
        lambda name: "/usr/bin/systemd-run" if name == "systemd-run" else None,
    )
    argv = build_sandbox_argv(
        ["echo", "hi"], None, _spec(memory_mb=1024, max_processes=5)
    )
    assert argv[0] == "systemd-run"
    assert "MemoryMax=1024M" in argv
    assert "TasksMax=5" in argv
    assert "bwrap" in argv


def test_sandbox_exec_profile_limits_filesystem():
    argv = build_sandbox_argv(
        ["/bin/bash", "-lc", "echo hi"], None, _spec(capability="sandbox-exec")
    )
    assert argv[0] == "sandbox-exec"
    profile = argv[2]
    assert "(deny default)" in profile
    assert "(subpath " in profile
    assert "(allow network*" not in profile


def test_sandbox_exec_profile_allows_network_with_domains():
    argv = build_sandbox_argv(
        ["echo", "hi"],
        None,
        _spec(capability="sandbox-exec", domains=("api.example.com",)),
    )
    assert "(allow network* (remote ip))" in argv[2]


def test_windows_argv_passthrough():
    argv = ["cmd.exe", "/d", "/s", "/c", '"echo hi"']
    assert build_sandbox_argv(argv, None, _spec(capability="job-objects")) == argv


# --- egress env -------------------------------------------------------------


def test_egress_env_blackholes_traffic_without_domains():
    env = egress_env(_spec())
    assert env["HTTP_PROXY"] == "http://127.0.0.1:9"
    assert env["https_proxy"] == "http://127.0.0.1:9"
    assert env["NO_PROXY"] == "localhost,127.0.0.1"


def test_egress_env_uses_proxy_with_domains():
    env = egress_env(_spec(domains=("api.example.com",)))
    assert env["HTTP_PROXY"] == "http://127.0.0.1:8899"
    assert env["HTTPS_PROXY"] == "http://127.0.0.1:8899"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("cat ~/.ssh/id_rsa", True),
        ("cat .env", True),
        ("cat /etc/shadow", True),
        ("echo hello", False),
        ("ls -la", False),
    ],
)
def test_is_sensitive_path(text: str, expected: bool):
    assert is_sensitive_path(text) is expected


# --- Windows Job Object -----------------------------------------------------


def test_job_object_noop_on_non_windows(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    job = WindowsJobObject(_spec(capability="job-objects"))
    assert not job.active
    job.attach(123)
    job.terminate()
    job.close()


def test_job_object_attaches_and_terminates(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    k32 = MagicMock()
    k32.CreateJobObjectW.return_value = 123
    k32.OpenProcess.return_value = 456
    monkeypatch.setattr(sandbox, "_kernel32", lambda: k32)

    job = WindowsJobObject(
        _spec(capability="job-objects", memory_mb=512, cpu_seconds=30)
    )
    assert job.active
    job.attach(789)
    k32.AssignProcessToJobObject.assert_called_once()
    k32.SetInformationJobObject.assert_called_once()

    job.terminate()
    k32.TerminateJobObject.assert_called_once()
    assert not job.active

    job.close()
    assert k32.CloseHandle.call_count >= 2
