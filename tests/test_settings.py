"""Settings persistence and secret handling."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cinefold.core.errors import SettingsError
from cinefold.core.options import ActionOptions
from cinefold.core.settings import (
    DEFAULT_FOLDER_TEMPLATE,
    Settings,
    config_dir,
    mask_api_key,
)


def test_defaults_when_file_missing(tmp_path: Path) -> None:
    settings = Settings.load(tmp_path / "missing.json")
    assert settings.folder_template == DEFAULT_FOLDER_TEMPLATE
    assert settings.tmdb_api_key == ""
    assert settings.set_folder_icon is True
    assert settings.language == "en-US"


def test_roundtrip(tmp_path: Path) -> None:
    original = Settings(
        tmdb_api_key="abcdefgh12345678",
        folder_template="{title} ({year})",
        actions=ActionOptions(icons=False),
        language="fa-IR",
    )
    path = original.save(tmp_path / "config.json")
    assert Settings.load(path) == original


def test_saved_file_is_utf8_json(tmp_path: Path) -> None:
    path = Settings(folder_template="{title} ({year})").save(tmp_path / "config.json")
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["folder_template"] == "{title} ({year})"


def test_config_dir_env_override(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    target = tmp_path / "cfg"
    monkeypatch.setenv("CINEFOLD_CONFIG_DIR", str(target))
    assert config_dir() == target
    assert Settings.default_path() == target / "config.json"


def test_invalid_json_raises(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text("{ not json", encoding="utf-8")
    with pytest.raises(SettingsError):
        Settings.load(path)


def test_invalid_template_in_file_raises(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(json.dumps({"folder_template": "{nope}"}), encoding="utf-8")
    with pytest.raises(SettingsError):
        Settings.load(path)


def test_invalid_template_on_save_raises(tmp_path: Path) -> None:
    with pytest.raises(SettingsError):
        Settings(folder_template="{director}").save(tmp_path / "config.json")


def test_api_key_is_not_in_repr() -> None:
    settings = Settings(tmdb_api_key="super-secret-key")
    assert "super-secret-key" not in repr(settings)


def test_mask_api_key() -> None:
    assert mask_api_key("") == "(not set)"
    assert mask_api_key("short") == "*****"
    assert mask_api_key("abcdefgh12345678") == "abcd...5678"
