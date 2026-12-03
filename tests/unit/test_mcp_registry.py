"""Unit tests for P-28 — external MCP server registry."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from app.core.config import clear_settings_cache
from app.mcp.bridge import reset_mcp_tools
from app.mcp.mcp_client_v2 import reset_mcp_client_factory
from app.mcp.registry import (
    MCPRegistryError,
    MCPServerSpec,
    get_mcp_registry,
    registry_path,
    reset_mcp_registry,
)


@pytest.fixture(autouse=True)
def isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    """Sandbox env/settings and drop all P-28 process caches."""
    for name in list(os.environ):
        if name.startswith("ORYA_") or name.startswith("MCP_"):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("ORYA_CONFIG_PATH", str(tmp_path / "config.yaml"))
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()
    yield
    clear_settings_cache()
    reset_mcp_registry()
    reset_mcp_client_factory()
    reset_mcp_tools()


def _write_registry(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_no_registry_file_is_empty(tmp_path: Path):
    assert registry_path() == tmp_path / "mcp.json"
    assert get_mcp_registry() == []


def test_stdio_spec_from_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MCP_TEST_ROOT", str(tmp_path))
    _write_registry(
        tmp_path,
        {
            "mcpServers": {
                "filesystem": {
                    "command": "npx",
                    "args": ["-y", "server", "${MCP_TEST_ROOT}"],
                    "allowed_roots": ["${MCP_TEST_ROOT}"],
                }
            }
        },
    )
    clear_settings_cache()

    specs = get_mcp_registry()
    assert len(specs) == 1
    assert specs[0].name == "filesystem"
    assert specs[0].command == "npx"
    assert specs[0].args == ["-y", "server", str(tmp_path)]
    assert specs[0].allowed_roots == [str(tmp_path)]


def test_env_override_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    _write_registry(
        tmp_path, {"mcpServers": {"from-file": {"command": "python", "args": ["a"]}}}
    )
    monkeypatch.setenv(
        "ORYA_MCP_SERVERS",
        json.dumps({"mcpServers": {"from-env": {"command": "python", "args": ["b"]}}}),
    )
    clear_settings_cache()
    reset_mcp_registry()

    assert [spec.name for spec in get_mcp_registry()] == ["from-env"]


def test_unresolved_variable_is_hard_error(tmp_path: Path):
    _write_registry(
        tmp_path,
        {
            "mcpServers": {
                "broken": {"command": "npx", "args": ["${ORYA_MISSING_VAR_XYZ}"]}
            }
        },
    )
    with pytest.raises(MCPRegistryError, match="Unresolved environment variable"):
        get_mcp_registry()


def test_literal_secret_is_refused(tmp_path: Path):
    _write_registry(
        tmp_path,
        {
            "mcpServers": {
                "remote": {
                    "url": "https://example.test/mcp",
                    "headers": {"Authorization": "Bearer plaintext-secret"},
                }
            }
        },
    )
    with pytest.raises(MCPRegistryError, match=r"\$\{VAR\}"):
        get_mcp_registry()


def test_secret_via_env_is_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("MCP_TEST_TOKEN", "super-secret")
    _write_registry(
        tmp_path,
        {
            "mcpServers": {
                "remote": {
                    "url": "https://example.test/mcp",
                    "headers": {"Authorization": "Bearer ${MCP_TEST_TOKEN}"},
                }
            }
        },
    )
    clear_settings_cache()

    spec = get_mcp_registry()[0]
    assert spec.headers["Authorization"] == "Bearer super-secret"


@pytest.mark.parametrize(
    "payload, message",
    [
        ({"mcpServers": []}, "mcpServers"),
        ({"mcpServers": {"x": {}}}, "exactly one"),
        ({"mcpServers": {"x": {"command": "a", "url": "https://x"}}}, "exactly one"),
    ],
)
def test_invalid_schema_is_clear_error(tmp_path: Path, payload: dict, message: str):
    _write_registry(tmp_path, payload)
    with pytest.raises(MCPRegistryError, match=message):
        get_mcp_registry()


def test_broken_json_is_clear_error(tmp_path: Path):
    (tmp_path / "mcp.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(MCPRegistryError, match="Invalid MCP registry"):
        get_mcp_registry()


def test_disabled_server_and_kill_switch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    _write_registry(
        tmp_path,
        {
            "mcpServers": {
                "off": {"command": "python", "args": [], "enabled": False},
                "on": {"command": "python", "args": []},
            }
        },
    )
    assert [spec.name for spec in get_mcp_registry()] == ["on"]

    reset_mcp_registry()
    monkeypatch.setenv("ORYA_MCP_CLIENT_V2", "false")
    clear_settings_cache()
    assert get_mcp_registry() == []


def test_spec_is_pydantic_model():
    spec = MCPServerSpec(name="local", command="python", args=["-m", "server"])
    assert spec.enabled is True
    assert spec.allowed_roots == []
