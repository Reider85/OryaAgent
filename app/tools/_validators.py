"""Path validation for file tools (M-07).

Every filesystem-touching tool (``read``, later ``write``/``edit``/
``grep``) must refuse paths outside the workspace. Allowed roots:

1. the session workspace (``app.core.workspace`` — the project the user
   opened; the process cwd when no project is open);
2. the current working directory (the project workspace);
3. the Orya config directory (``~/.orya`` by default, or the parent of
   ``ORYA_CONFIG_PATH``) - covers L0 memory and session logs;
4. ``settings.memory_dir`` - covers an overridden memory location.

Relative paths are resolved against the session workspace, so a session
that opened ``C:/projects/OtherRepo`` can read ``src/app.py`` there.

Symlinks are resolved *before* the check so a link inside the workspace
cannot smuggle reads of ``/etc/passwd``.

Design constraints (see ``analytics/PROMPT_MVP.md`` 9):

* failures raise ``ToolException`` so LangGraph turns them into an
  error ``ToolMessage`` instead of crashing the agent-loop;
* comparisons are case-normalized (Windows);
* no shell involvement - pure ``pathlib``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import socket
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from langchain_core.tools import ToolException

from app.core.config import get_settings, user_config_path
from app.core.workspace import current_workspace


def allowed_roots(extra_roots: list[str | Path] | None = None) -> list[Path]:
    """Resolved directories the tools may touch.

    ``extra_roots`` (P-28) adds the configured roots of an external MCP
    server: its tools get a ``validate_path()``-equivalent check without
    granting access to the whole filesystem.
    """
    roots = [
        current_workspace(),
        Path.cwd(),
        user_config_path().parent,
        get_settings().memory_dir,
    ]
    if extra_roots:
        roots.extend(Path(root) for root in extra_roots)
    resolved: list[Path] = []
    for root in roots:
        try:
            resolved.append(_normalize(root))
        except OSError:
            continue
    return resolved


def _normalize(path: Path) -> Path:
    """Resolve symlinks and case-normalize for comparison."""
    return Path(os.path.normcase(str(path.expanduser().resolve())))


def validate_path(
    path: str | Path, *, extra_roots: list[str | Path] | None = None
) -> Path:
    """Resolve ``path`` and ensure it lies inside an allowed root.

    Relative paths are resolved against the session workspace (the
    process cwd when none is open). Returns the fully resolved path.
    Raises ``ToolException`` when the path escapes the allowed roots or
    cannot be resolved. ``extra_roots`` is the P-28 MCP-server equivalent.
    """
    candidate = Path(path).expanduser()
    if not candidate.is_absolute():
        candidate = current_workspace() / candidate
    try:
        resolved = candidate.resolve()
    except OSError as exc:
        raise ToolException(f"Cannot resolve path {path}: {exc}") from exc

    roots = allowed_roots(extra_roots)
    normalized = _normalize(resolved)
    for root in roots:
        if normalized == root or root in normalized.parents:
            return resolved

    raise ToolException(
        f"Path outside allowed roots: {path} "
        f"(allowed: {', '.join(str(r) for r in roots)})"
    )


_ALLOWED_URL_SCHEMES = frozenset({"http", "https"})
_MAX_URL_LENGTH = 2048


def _public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Whether ``ip`` is safe to connect to (no special-purpose ranges)."""
    return not (
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


async def _resolve_host(
    host: str, port: int
) -> list[ipaddress.IPv4Address | ipaddress.IPv6Address]:
    """Resolve ``host`` to IPs (blocking DNS off the event loop)."""
    infos = await asyncio.to_thread(
        socket.getaddrinfo, host, port, type=socket.SOCK_STREAM
    )
    addresses: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = []
    for info in infos:
        try:
            addresses.append(ipaddress.ip_address(info[4][0]))
        except ValueError:
            addresses.append(ipaddress.ip_address("0.0.0.0"))
    return addresses


def hostname_of(url: str) -> str:
    """Lowercase hostname of ``url`` (empty when absent or unparsable)."""
    try:
        return (urlsplit(url).hostname or "").lower().rstrip(".")
    except ValueError:
        return ""


async def validate_url(url: str) -> str:
    """Validate ``url`` for the web tools (P-33 SSRF defence).

    Rejects non-http(s) schemes, embedded credentials, localhost names and
    any literal or DNS-resolved address in a private/loopback/link-local/
    reserved/multicast range. DNS is resolved twice immediately before the
    caller connects so a rebinding attempt changing the answer is refused.
    Returns the original URL on success; raises ``ToolException`` otherwise.
    """
    candidate = url.strip()
    if len(candidate) > _MAX_URL_LENGTH:
        raise ToolException(f"URL too long ({len(candidate)} chars)")
    try:
        parsed = urlsplit(candidate)
    except ValueError as exc:
        raise ToolException(f"Invalid URL {url!r}: {exc}") from exc
    scheme = parsed.scheme.lower()
    if scheme not in _ALLOWED_URL_SCHEMES:
        raise ToolException(f"URL scheme not allowed: {scheme or '(none)'}")
    host = hostname_of(candidate)
    if not host:
        raise ToolException(f"URL has no host: {url}")
    if parsed.username or parsed.password:
        raise ToolException("URL credentials are not allowed")
    if host == "localhost" or host.endswith(".localhost"):
        raise ToolException(f"Localhost URL not allowed: {host}")
    try:
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise ToolException(f"Invalid URL port: {exc}") from exc

    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        if not _public_ip(literal):
            raise ToolException(f"URL host is not a public IP: {host}")
        return candidate

    try:
        first = await _resolve_host(host, port)
        second = await _resolve_host(host, port)
    except (OSError, UnicodeError) as exc:
        raise ToolException(f"Cannot resolve URL host {host}: {exc}") from exc
    if not first or not second:
        raise ToolException(f"URL host has no addresses: {host}")
    if any(not _public_ip(ip) for ip in (*first, *second)):
        raise ToolException(f"URL host resolves to a non-public IP: {host}")
    return candidate


async def validate_redirect(location: str, base: str) -> str:
    """Resolve a redirect target against ``base`` and re-apply SSRF checks."""
    return await validate_url(urljoin(base, location))
