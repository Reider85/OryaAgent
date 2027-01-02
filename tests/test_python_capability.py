"""Regression tests for the Python language capability (issue #47)."""

from pathlib import Path
from unittest.mock import patch

from app.core.capability.language_registry import LanguageCapabilityRegistry
from app.core.lsp.config import (
    get_build_command_for_language,
    get_format_command_for_language,
    get_lint_command_for_language,
    get_test_command_for_language,
)


class TestPythonCapabilityLookup:
    """detect() -> resolve() must work for Python files."""

    def test_python_detect_resolves(self):
        registry = LanguageCapabilityRegistry()

        assert registry.detect(Path("src/main.py")) == "python"
        assert registry.detect(Path("SCRIPT.PY")) == "python"

        capability = registry.resolve("python")
        assert capability.language == "python"
        assert capability.lsp_server == "pyright-langserver"
        assert capability.file_extensions == [".py"]
        assert capability.skill_bundle == "python-uv"
        assert capability.hooks == ["auto-format-ruff", "auto-lint-ruff"]

    def test_get_capability_for_python_file(self):
        registry = LanguageCapabilityRegistry()

        capability = registry.get_capability_for_file(Path("app/main.py"))

        assert capability.language == "python"
        assert "python" in registry.list_supported()
        assert registry.is_supported("python") is True

    def test_python_commands(self):
        capability = LanguageCapabilityRegistry().resolve("python")

        assert capability.build_cmd == "python -m py_compile"
        assert capability.test_cmd == "pytest"
        assert capability.lint_cmd == "ruff check"
        assert capability.format_cmd == "ruff format"
        assert capability.get_build_cmd_with_settings() == "python -m py_compile"
        assert capability.get_test_cmd_with_settings() == "pytest"
        assert capability.get_lint_cmd_with_settings() == "ruff check"
        assert capability.get_format_cmd_with_settings() == "ruff format"


class TestPythonUvCommandSelection:
    """A workspace with uv.lock prefers uv; otherwise defaults stay."""

    def test_uv_lock_selects_uv_commands(self, tmp_path):
        (tmp_path / "uv.lock").write_text("version = 1\n")
        capability = LanguageCapabilityRegistry().resolve("python")

        assert capability.get_build_cmd_with_settings(tmp_path) == "uv build"
        assert capability.get_test_cmd_with_settings(tmp_path) == "uv run pytest"
        assert capability.get_lint_cmd_with_settings(tmp_path) == "uv run ruff check"
        assert capability.get_format_cmd_with_settings(tmp_path) == "uv run ruff format"

    def test_without_uv_lock_keeps_defaults(self, tmp_path):
        capability = LanguageCapabilityRegistry().resolve("python")

        assert (
            capability.get_build_cmd_with_settings(tmp_path) == "python -m py_compile"
        )
        assert capability.get_test_cmd_with_settings(tmp_path) == "pytest"
        assert capability.get_lint_cmd_with_settings(tmp_path) == "ruff check"
        assert capability.get_format_cmd_with_settings(tmp_path) == "ruff format"
        assert capability.get_test_cmd_with_settings() == "pytest"

    def test_uv_lock_does_not_change_other_languages(self, tmp_path):
        (tmp_path / "uv.lock").write_text("version = 1\n")
        go_cap = LanguageCapabilityRegistry().resolve("go")

        assert go_cap.get_build_cmd_with_settings(tmp_path) == "go build ./..."
        assert go_cap.get_test_cmd_with_settings(tmp_path) == "go test ./..."

    def test_settings_override_wins_over_uv(self, tmp_path):
        (tmp_path / "uv.lock").write_text("version = 1\n")
        capability = LanguageCapabilityRegistry().resolve("python")

        with patch("app.core.config.get_settings") as mock_settings:
            mock_settings.return_value.ORYA_PYTHON_TEST_CMD = "custom test"
            assert capability.get_test_cmd_with_settings(tmp_path) == "custom test"


class TestPythonWorkspacePlayers:
    """Production callers pass the workspace so uv.lock selects uv commands."""

    def test_capability_info_for_a_uv_workspace(self, tmp_path):
        from app.core.capability.program import _build_capability_info

        (tmp_path / "uv.lock").write_text("version = 1\n")
        capability = LanguageCapabilityRegistry().resolve("python")

        info = _build_capability_info(capability, tmp_path)

        assert "Build: `uv build`" in info
        assert "Test: `uv run pytest`" in info
        assert "Lint: `uv run ruff check`" in info
        assert "Format: `uv run ruff format`" in info

    async def test_capability_config_api_uses_the_workspace(self, tmp_path):
        from app.api.capability import get_language_config

        (tmp_path / "uv.lock").write_text("version = 1\n")

        config = await get_language_config("python", workspace=str(tmp_path))

        assert config["build_cmd"] == "uv build"
        assert config["test_cmd"] == "uv run pytest"
        assert config["lint_cmd"] == "uv run ruff check"
        assert config["format_cmd"] == "uv run ruff format"

    async def test_capability_config_api_defaults_to_the_bound_workspace(
        self, tmp_path
    ):
        from app.api.capability import get_language_config
        from app.core.workspace import workspace_scope

        (tmp_path / "uv.lock").write_text("version = 1\n")

        with workspace_scope(tmp_path):
            config = await get_language_config("python", workspace=None)

        assert config["test_cmd"] == "uv run pytest"


class TestLspConfigPythonAlignment:
    """The static LSP config tables use the same Python tooling."""

    def test_python_lsp_config_commands(self):
        assert get_build_command_for_language("python") == "python -m py_compile"
        assert get_test_command_for_language("python") == "pytest"
        assert get_lint_command_for_language("python") == "ruff check"
        assert get_format_command_for_language("python") == "ruff format"
