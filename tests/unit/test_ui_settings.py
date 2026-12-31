"""Unit tests for M-17 — app.ui.settings (load/save, model choices, policy).

Tests the UI settings persistence, model choices filtering, and policy
building from settings. No Chainlit runtime needed — pure functions.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from unittest.mock import patch

from app.core.config import clear_settings_cache
from app.ui.settings import (
    UISettings,
    load_settings,
    model_choices,
    provider_choices,
    save_settings,
    settings_path,
)


class TestUISettings:
    """Test UISettings dataclass and serialization."""

    def test_default_settings(self) -> None:
        """Test default settings creation."""
        settings = UISettings.default()
        assert settings.model is None
        assert settings.provider is None
        assert settings.permission_mode is None
        assert settings.allow_list == []
        assert settings.working_dir is None
        assert settings.auto_approve is False

    def test_to_dict_from_dict(self) -> None:
        """Test serialization roundtrip."""
        original = UISettings(
            model="claude-sonnet-3.5",
            provider="anthropic",
            permission_mode="strict",
            allow_list=["read /tmp/*", "write *.py"],
            working_dir="C:/projects/OryaAgent",
            auto_approve=True,
        )

        data = original.to_dict()
        restored = UISettings.from_dict(data)

        assert restored.model == original.model
        assert restored.provider == original.provider
        assert restored.permission_mode == original.permission_mode
        assert restored.allow_list == original.allow_list
        assert restored.working_dir == original.working_dir
        assert restored.auto_approve is True

    def test_from_dict_partial(self) -> None:
        """Test from_dict with missing fields (use defaults)."""
        data = {
            "model": "gpt-4o",
            # provider/permission_mode missing (should default to None)
            "allow_list": ["bash *.sh"],
        }

        settings = UISettings.from_dict(data)
        assert settings.model == "gpt-4o"
        assert settings.provider is None
        assert settings.permission_mode is None
        assert settings.allow_list == ["bash *.sh"]
        assert settings.working_dir is None

    def test_from_dict_invalid(self) -> None:
        """Test from_dict with invalid data (fallback to defaults)."""
        # Invalid type
        settings = UISettings.from_dict("not a dict")
        assert isinstance(settings, UISettings)

        # Missing required fields
        settings = UISettings.from_dict({})
        assert settings.model is None
        assert settings.provider is None
        assert settings.permission_mode is None
        assert settings.allow_list == []
        assert settings.working_dir is None

    def test_legacy_settings_file_without_working_dir(self) -> None:
        """A settings.json written before working_dir still loads."""
        settings = UISettings.from_dict(
            {"model": "glm-4.5-flash", "permission_mode": "strict", "allow_list": []}
        )
        assert settings.working_dir is None
        # Written before the provider combobox — «Auto».
        assert settings.provider is None
        # Written before Auto Approve — disabled by default.
        assert settings.auto_approve is False


class TestSettingsFile:
    """Test file-based settings persistence."""

    def test_load_missing_file(self) -> None:
        """Test loading missing file returns defaults."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "missing.json"
            settings = load_settings(path)
            assert settings == UISettings.default()

    def test_load_valid_file(self) -> None:
        """Test loading valid JSON file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            data = {
                "model": "claude-haiku-3.5",
                "permission_mode": "permissive",
                "allow_list": ["read /tmp/*", "edit *.py"],
            }

            with path.open("w", encoding="utf-8") as fh:
                json.dump(data, fh)

            settings = load_settings(path)
            assert settings.model == "claude-haiku-3.5"
            assert settings.permission_mode == "permissive"
            assert settings.allow_list == ["read /tmp/*", "edit *.py"]

    def test_load_corrupt_file(self) -> None:
        """Test loading corrupt JSON file returns defaults."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "corrupt.json"
            path.write_text("not json {")

            settings = load_settings(path)
            assert settings == UISettings.default()

    def test_save_file(self) -> None:
        """Test saving settings to file."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "settings.json"
            settings = UISettings(
                model="gpt-4o-mini",
                permission_mode="strict",
                allow_list=["bash test.sh"],
            )

            save_settings(settings, path)

            # Verify file contents
            assert path.exists()
            data = json.loads(path.read_text(encoding="utf-8"))
            assert data == settings.to_dict()

    def test_save_create_directory(self) -> None:
        """Test save creates parent directories."""
        with tempfile.TemporaryDirectory() as tmpdir:
            path = Path(tmpdir) / "subdir" / "settings.json"
            settings = UISettings.default()

            save_settings(settings, path)
            assert path.exists()


class TestModelChoices:
    """Test model choices filtering."""

    @patch("app.ui.settings.load_models")
    def test_model_choices_filter(self, mock_load_models) -> None:
        """Test that only tool-supporting models are returned."""
        mock_load_models.return_value = {
            "claude-sonnet-3.5": type("Mock", (), {"supports_tools": True})(),
            "o1": type("Mock", (), {"supports_tools": False})(),
            "gpt-4o": type("Mock", (), {"supports_tools": True})(),
            "reasoning-model": type("Mock", (), {"supports_tools": False})(),
        }

        choices = model_choices()
        assert len(choices) == 2
        assert "claude-sonnet-3.5" in choices
        assert "gpt-4o" in choices
        assert "o1" not in choices
        assert "reasoning-model" not in choices

    @patch("app.ui.settings.load_models")
    def test_model_choices_sorted(self, mock_load_models) -> None:
        """Test that choices are sorted alphabetically."""
        mock_load_models.return_value = {
            "z-model": type("Mock", (), {"supports_tools": True})(),
            "a-model": type("Mock", (), {"supports_tools": True})(),
            "m-model": type("Mock", (), {"supports_tools": True})(),
        }

        choices = model_choices()
        assert choices == ["a-model", "m-model", "z-model"]

    @patch("app.ui.settings.load_models")
    def test_model_choices_filters_by_provider(self, mock_load_models) -> None:
        """A pinned provider only lists its own tool-capable aliases."""
        mock_load_models.return_value = {
            "gpt-4o": type(
                "Mock", (), {"supports_tools": True, "provider": "openai"}
            )(),
            "o1": type("Mock", (), {"supports_tools": False, "provider": "openai"})(),
            "glm-4.5": type("Mock", (), {"supports_tools": True, "provider": "glm"})(),
        }

        assert model_choices("openai") == ["gpt-4o"]
        assert model_choices("glm") == ["glm-4.5"]

    @patch("app.ui.settings.load_providers")
    @patch("app.ui.settings.load_models")
    def test_model_choices_provider_without_tool_aliases(
        self, mock_load_models, mock_load_providers
    ) -> None:
        """A provider with no tool-capable alias falls back to default_model."""
        mock_load_models.return_value = {
            "mimo-7b-rl": type(
                "Mock", (), {"supports_tools": False, "provider": "mimo"}
            )(),
        }
        spec = type("Mock", (), {"default_model": "mimo-7b-rl"})()
        mock_load_providers.return_value = {"mimo": spec}

        assert model_choices("mimo") == ["mimo-7b-rl"]


class TestProviderChoices:
    """The provider dropdown: «Auto» first, then the full registry."""

    @patch("app.ui.settings.load_providers")
    def test_provider_choices_auto_first(self, mock_load_providers) -> None:
        mock_load_providers.return_value = {
            "openai": object(),
            "deepseek": object(),
        }

        assert provider_choices() == ["Auto", "deepseek", "openai"]


class TestSettingsPath:
    """The settings file location comes from the config (M-24 bugfix)."""

    def test_settings_path_uses_ui_settings_path(
        self, monkeypatch, tmp_path: Path
    ) -> None:
        monkeypatch.setenv("ORYA_UI_SETTINGS_PATH", str(tmp_path / "settings.json"))
        clear_settings_cache()
        try:
            assert settings_path() == tmp_path / "settings.json"
            # Missing file must yield defaults ? before M-24 this raised
            # AttributeError (``Settings`` had no ``home_dir``).
            assert load_settings() == UISettings.default()
        finally:
            clear_settings_cache()
