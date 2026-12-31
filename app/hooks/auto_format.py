"""Auto-format hooks for various programming languages (B-05).

These hooks automatically format code after write/edit operations.
"""

from __future__ import annotations

import asyncio
import logging
import subprocess
import tomllib
from pathlib import Path

from app.core.hooks import HookContext, HookResult, PostToolHook, get_hook_registry
from app.tools._validators import validate_path

logger = logging.getLogger(__name__)

_FORMAT_TIMEOUT_S = 30


def detect_rust_edition(file_path: Path) -> str:
    """Detect the Rust edition for ``file_path`` from the nearest Cargo.toml.

    A crate may inherit the edition from its workspace
    (``edition.workspace = true``), so walk up through ancestor manifests
    until a concrete edition is found. Defaults to ``2021``.
    """
    try:
        candidates = [file_path.parent, *file_path.parents]
    except (AttributeError, TypeError):  # pragma: no cover - defensive
        return "2021"

    for directory in candidates:
        cargo_toml = directory / "Cargo.toml"
        if not cargo_toml.is_file():
            continue
        try:
            data = tomllib.loads(cargo_toml.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue

        package = data.get("package")
        edition = package.get("edition") if isinstance(package, dict) else None
        if isinstance(edition, str) and edition:
            return edition
        workspace = data.get("workspace")
        if isinstance(workspace, dict):
            workspace_package = workspace.get("package")
            if isinstance(workspace_package, dict):
                edition = workspace_package.get("edition")
                if isinstance(edition, str) and edition:
                    return edition
    return "2021"


class AutoFormatHook(PostToolHook):
    """Base class for auto-format hooks."""

    @property
    def name(self) -> str:
        return "auto_format"

    @property
    def version(self) -> str:
        return "1.0.0"

    @property
    def description(self) -> str:
        return f"Auto-format hook for {self.language}"

    @property
    def language(self) -> str:
        """Return the language this hook handles."""
        raise NotImplementedError

    @property
    def file_extensions(self) -> list[str]:
        """Return the file extensions this hook handles."""
        raise NotImplementedError

    def build_command(self, file_path: Path) -> list[str]:
        """Return the formatter argv list for ``file_path``."""
        raise NotImplementedError

    async def execute(self, context: HookContext, result: HookResult) -> HookResult:
        """Execute auto-formatting after write/edit operations."""
        if not result.success:
            return result

        # Check if the tool was a write or edit operation
        if context.tool_name not in ["write", "edit"]:
            return result

        # Get the file path from tool arguments
        path_arg = context.tool_args.get("path", "")
        if not path_arg:
            return result

        resolved_path: Path | None = None
        try:
            # Validate and resolve the path
            resolved_path = validate_path(path_arg)

            # Check if file has the right extension
            if not any(
                str(resolved_path).endswith(ext) for ext in self.file_extensions
            ):
                return result

            # Check if the file exists and is not empty
            if not resolved_path.exists() or resolved_path.stat().st_size == 0:
                return result

            # Execute the format command
            await self._format_file(resolved_path)

            logger.info(f"Auto-formatted {self.language} file: {resolved_path}")

            # Update the result message to indicate formatting occurred
            return HookResult(
                success=True,
                data=result.data,
                message=f"{result.message} (auto-formatted)",
            )

        except Exception as e:
            path_label = resolved_path if resolved_path is not None else path_arg
            logger.warning(f"Auto-format failed for {path_label}: {e}")
            # Return the original result but add a warning
            return HookResult(
                success=True,
                data=result.data,
                message=f"{result.message} (auto-format warning: {str(e)})",
            )

    async def _format_file(self, file_path: Path) -> None:
        """Format a specific file."""
        argv = self.build_command(file_path)

        # subprocess.run is blocking; run it off the event loop so the
        # formatter never stalls the API server. A list argv + shell=False
        # avoids quoting problems with paths containing spaces.
        process = await asyncio.to_thread(
            subprocess.run,
            argv,
            capture_output=True,
            text=True,
            timeout=_FORMAT_TIMEOUT_S,
            check=False,
        )

        if process.stdout:
            logger.debug(f"Format output: {process.stdout}")

        if process.returncode != 0:
            detail = (process.stderr or process.stdout or "").strip()
            if len(detail) > 500:
                detail = detail[:500] + "..."
            raise RuntimeError(
                f"Command '{' '.join(argv)}' returned non-zero exit status "
                f"{process.returncode}: {detail}"
            )

        if process.stderr:
            logger.warning(f"Format warnings: {process.stderr.strip()[:500]}")


class GoogleJavaFormatHook(AutoFormatHook):
    """Auto-format hook for Java using google-java-format."""

    @property
    def language(self) -> str:
        return "java"

    @property
    def file_extensions(self) -> list[str]:
        return [".java"]

    def build_command(self, file_path: Path) -> list[str]:
        return ["google-java-format", "-i", str(file_path)]


class RustfmtHook(AutoFormatHook):
    """Auto-format hook for Rust using rustfmt."""

    @property
    def language(self) -> str:
        return "rust"

    @property
    def file_extensions(self) -> list[str]:
        return [".rs"]

    def build_command(self, file_path: Path) -> list[str]:
        return [
            "rustfmt",
            "--edition",
            detect_rust_edition(file_path),
            str(file_path),
        ]


class GofmtHook(AutoFormatHook):
    """Auto-format hook for Go using gofmt."""

    @property
    def language(self) -> str:
        return "go"

    @property
    def file_extensions(self) -> list[str]:
        return [".go"]

    def build_command(self, file_path: Path) -> list[str]:
        return ["gofmt", "-w", str(file_path)]


class PrettierHook(AutoFormatHook):
    """Auto-format hook for JavaScript/TypeScript/CSS/HTML using Prettier."""

    @property
    def language(self) -> str:
        return "javascript"

    @property
    def file_extensions(self) -> list[str]:
        return [".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css", ".html"]

    def build_command(self, file_path: Path) -> list[str]:
        return ["prettier", "--write", str(file_path)]


# Register the auto-format hooks
def register_auto_format_hooks() -> None:
    """Register all auto-format hooks."""
    registry = get_hook_registry()

    # Register hooks for write and edit operations
    registry.register_post_hook("write", GoogleJavaFormatHook())
    registry.register_post_hook("edit", GoogleJavaFormatHook())

    registry.register_post_hook("write", RustfmtHook())
    registry.register_post_hook("edit", RustfmtHook())

    registry.register_post_hook("write", GofmtHook())
    registry.register_post_hook("edit", GofmtHook())

    registry.register_post_hook("write", PrettierHook())
    registry.register_post_hook("edit", PrettierHook())

    logger.info("Auto-format hooks registered")


# Register auto-format hooks automatically when the module is imported
register_auto_format_hooks()


def clear_auto_format_hooks() -> None:
    """Clear auto-format hooks."""
    registry = get_hook_registry()

    # Unregister specific hooks
    registry.unregister_hooks("write")
    registry.unregister_hooks("edit")

    logger.info("Auto-format hooks cleared")
