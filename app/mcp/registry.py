"""External MCP server registry (P-28).

Loads the Claude Desktop / Cursor compatible ``mcpServers`` object from
``ORYA_MCP_SERVERS`` (JSON, wins) or ``~/.orya/mcp.json`` (relocated by
``ORYA_CONFIG_PATH``). Secrets are never stored in the file: ``${VAR}``
references are expanded at load time and an unresolved reference is a
hard error, not a silent empty value.
"""

from __future__ import annotations

import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, SecretStr, model_validator

from app.core.config import get_settings

_ENV_REF = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")
_SECRET_KEY = re.compile(r"TOKEN|KEY|SECRET|PASSWORD|AUTH|CREDENTIAL", re.I)


class MCPRegistryError(ValueError):
    """Invalid MCP registry configuration (fail-closed at startup)."""


class MCPAuthSpec(BaseModel):
    """OAuth 2.1 credentials for one HTTP server (P-29); values are secrets."""

    mode: Literal["none", "oauth"] = "none"
    client_id: SecretStr | None = None
    client_secret: SecretStr | None = None
    access_token: SecretStr | None = None
    refresh_token: SecretStr | None = None
    scopes: str | None = None
    client_metadata_url: str | None = None
    token_store: str | None = None
    redirect_port: int = 0
    timeout_s: float | None = None


class MCPServerSpec(BaseModel):
    """One externally configured MCP server (stdio or streamable-HTTP)."""

    name: str
    command: str | None = None
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    cwd: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    allowed_roots: list[str] = Field(default_factory=list)
    timeout_s: float | None = None
    max_retries: int | None = None
    enabled: bool = True
    auth: MCPAuthSpec | None = None
    tool_timeout_s: float | None = None
    max_tools: int | None = None
    max_payload_bytes: int | None = None
    circuit_failures: int | None = None
    circuit_open_s: float | None = None

    @model_validator(mode="after")
    def _check_transport(self) -> MCPServerSpec:
        if bool(self.command) == bool(self.url):
            raise ValueError(
                f"MCP server {self.name!r} needs exactly one of command/url"
            )
        if not self.name.strip():
            raise ValueError("MCP server name must not be empty")
        if self.auth and self.auth.mode == "oauth" and self.command:
            raise ValueError(
                f"MCP server {self.name!r}: OAuth requires an HTTP url, not stdio"
            )
        return self


def _expand(value: Any, where: str) -> Any:
    """Recursively expand ``${VAR}``; unresolved variables are fatal."""
    if isinstance(value, str):

        def replace(match: re.Match[str]) -> str:
            name = match.group(1)
            resolved = os.environ.get(name)
            if resolved is None:
                raise MCPRegistryError(
                    f"Unresolved environment variable ${{{name}}} at {where}"
                )
            return resolved

        return _ENV_REF.sub(replace, value)
    if isinstance(value, list):
        return [_expand(item, where) for item in value]
    if isinstance(value, dict):
        return {key: _expand(item, f"{where}.{key}") for key, item in value.items()}
    return value


def _check_secret_literals(raw: dict[str, Any], name: str) -> None:
    """Refuse literal secret-looking values; ``${VAR}`` (or empty) only."""
    for section in ("env", "headers", "auth"):
        for key, value in (raw.get(section) or {}).items():
            if not isinstance(key, str) or not _SECRET_KEY.search(key):
                continue
            if not isinstance(value, str):
                raise MCPRegistryError(
                    f"MCP server {name!r}: {section}.{key} must be a string"
                )
            if value and not _ENV_REF.search(value):
                raise MCPRegistryError(
                    f"MCP server {name!r}: {section}.{key} must use ${{VAR}}"
                )


def registry_path() -> Path:
    """Effective registry file path (``ORYA_CONFIG_PATH`` relocates it)."""
    settings = get_settings()
    if settings.mcp_config_path:
        return Path(settings.mcp_config_path).expanduser()
    from app.core.config import user_config_path

    return user_config_path().parent / "mcp.json"


def _load_raw() -> dict[str, Any]:
    settings = get_settings()
    if settings.mcp_servers_json:
        try:
            raw = json.loads(settings.mcp_servers_json)
        except json.JSONDecodeError as exc:
            raise MCPRegistryError(f"Invalid ORYA_MCP_SERVERS JSON: {exc}") from exc
        source = "ORYA_MCP_SERVERS"
    else:
        path = registry_path()
        if not path.exists():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise MCPRegistryError(f"Invalid MCP registry {path}: {exc}") from exc
        source = str(path)
    if not isinstance(raw, dict) or not isinstance(raw.get("mcpServers"), dict):
        raise MCPRegistryError(
            f"{source}: expected an object with an 'mcpServers' object"
        )
    return raw["mcpServers"]


_registry_lock = threading.RLock()
_registry_cache: tuple[MCPServerSpec, ...] | None = None


def load_registry(*, refresh: bool = False) -> list[MCPServerSpec]:
    """Load and validate all enabled server specs (cached until reset)."""
    global _registry_cache
    with _registry_lock:
        if _registry_cache is not None and not refresh:
            return list(_registry_cache)
        if not get_settings().mcp_client_v2_enabled:
            _registry_cache = ()
            return []
        specs: list[MCPServerSpec] = []
        for name, raw in sorted(
            (_load_raw() or {}).items(), key=lambda item: str(item[0])
        ):
            if not isinstance(raw, dict):
                raise MCPRegistryError(f"MCP server {name!r}: expected an object")
            _check_secret_literals(raw, str(name))
            try:
                spec = MCPServerSpec.model_validate(
                    {**_expand(raw, f"mcpServers.{name}"), "name": str(name)}
                )
            except ValueError as exc:
                raise MCPRegistryError(f"MCP server {name!r}: {exc}") from exc
            if spec.enabled:
                specs.append(spec)
        _registry_cache = tuple(specs)
        return specs


def get_mcp_registry() -> list[MCPServerSpec]:
    """Cached registry entry point (factory seam, explicit reset for tests)."""
    return load_registry()


def reset_mcp_registry() -> None:
    """Drop the cached registry (analog of ``clear_settings_cache``)."""
    global _registry_cache
    with _registry_lock:
        _registry_cache = None
