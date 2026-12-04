"""``orya acp`` — run the Agent Client Protocol server (P-30).

The ACP host (Zed, or any scripted client) launches this command and
speaks JSON-RPC 2.0 over stdin/stdout. **stdout is reserved for protocol
frames**: diagnostics go through ``logging`` (stderr), so the CLI must
never ``print()`` while the server runs.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from typing import Any

logger = logging.getLogger(__name__)


def add_acp_parser(subparsers: Any) -> argparse.ArgumentParser:
    """Register the ``acp`` subcommand."""
    parser = subparsers.add_parser(
        "acp", help="Run the Agent Client Protocol server over stdio (P-30)"
    )
    parser.add_argument(
        "--cwd",
        default=None,
        help="Default workspace directory for sessions that omit `cwd`",
    )
    return parser


def run_acp_command(args: argparse.Namespace) -> int:
    """Serve ACP over stdio until EOF; return a process exit code."""
    from app.acp.server import serve_stdio

    try:
        asyncio.run(serve_stdio(cwd=getattr(args, "cwd", None)))
    except KeyboardInterrupt:
        return 130
    except Exception:  # noqa: BLE001 - report to stderr, never stdout
        logger.exception("ACP server failed")
        return 1
    return 0
