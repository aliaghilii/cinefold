"""User settings stored in the per-user configuration directory."""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import asdict, dataclass, field
from pathlib import Path

from cinefold.appinfo import APP_NAME
from cinefold.core.errors import SettingsError
from cinefold.core.naming import validate_template

__all__ = [
    "CONFIG_FILE_NAME",
    "DEFAULT_FOLDER_TEMPLATE",
    "Settings",
    "config_dir",
    "mask_api_key",
    "validate_template",
]

DEFAULT_FOLDER_TEMPLATE = "{director}- {title} {year}"
CONFIG_FILE_NAME = "config.json"


def config_dir() -> Path:
    """Return the per-user configuration directory.

    ``%APPDATA%\\<app name>`` on Windows. The env var ``<APP>_CONFIG_DIR``
    overrides it, which keeps tests and portable runs out of the real profile.
    """
    override = os.environ.get(f"{APP_NAME.upper()}_CONFIG_DIR")
    if override:
        return Path(override)
    appdata = os.environ.get("APPDATA")
    if appdata:
        return Path(appdata) / APP_NAME
    return Path.home() / "AppData" / "Roaming" / APP_NAME


def mask_api_key(key: str) -> str:
    """Return a display-safe version of an API key."""
    if not key:
        return "(not set)"
    if len(key) <= 8:
        return "*" * len(key)
    return f"{key[:4]}...{key[-4:]}"


@dataclass
class Settings:
    """Everything the user can configure."""

    tmdb_api_key: str = field(default="", repr=False)
    folder_template: str = DEFAULT_FOLDER_TEMPLATE
    set_folder_icon: bool = True
    language: str = "en-US"
    series_folder_template: str = "{title} ({year})"
    season_folder_template: str = "Season {season}"
    season_folder_format: str = "Season {season}"
    rename_episode_files: bool = True
    rename_episodes: bool = True

    @staticmethod
    def default_path() -> Path:
        return config_dir() / CONFIG_FILE_NAME

    @classmethod
    def load(cls, path: Path | None = None) -> Settings:
        """Load settings from *path* (default: the user config file)."""
        config_path = Path(path) if path is not None else cls.default_path()
        if not config_path.exists():
            return cls()
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
        except OSError as exc:
            raise SettingsError(f"Cannot read settings file: {config_path} ({exc})") from exc
        except json.JSONDecodeError as exc:
            raise SettingsError(f"Settings file is not valid JSON: {config_path}") from exc
        if not isinstance(raw, dict):
            raise SettingsError(f"Settings file must contain a JSON object: {config_path}")
        return cls._from_mapping(raw)

    @classmethod
    def _from_mapping(cls, raw: dict) -> Settings:
        settings = cls()
        key = raw.get("tmdb_api_key", "")
        if isinstance(key, str):
            settings.tmdb_api_key = key.strip()
        template = raw.get("folder_template", DEFAULT_FOLDER_TEMPLATE)
        if not isinstance(template, str):
            raise SettingsError("folder_template must be a string.")
        validate_template(template)
        settings.folder_template = template
        if isinstance(raw.get("set_folder_icon"), bool):
            settings.set_folder_icon = raw["set_folder_icon"]
        series_template = raw.get("series_folder_template", settings.series_folder_template)
        if isinstance(series_template, str):
            settings.series_folder_template = series_template
        season_template = (
            raw.get("season_folder_template")
            or raw.get("season_folder_format")
            or settings.season_folder_template
        )
        if isinstance(season_template, str):
            settings.season_folder_template = season_template
            settings.season_folder_format = season_template
        rename = raw.get(
            "rename_episode_files", raw.get("rename_episodes", settings.rename_episode_files)
        )
        if isinstance(rename, bool):
            settings.rename_episode_files = rename
            settings.rename_episodes = rename
        language = raw.get("language", "en-US")
        if isinstance(language, str) and language.strip():
            settings.language = language.strip()
        return settings

    def to_dict(self) -> dict:
        data = asdict(self)
        return dict(data)

    def save(self, path: Path | None = None) -> Path:
        """Write settings atomically and return the file path."""
        validate_template(self.folder_template)
        config_path = Path(path) if path is not None else self.default_path()
        config_path.parent.mkdir(parents=True, exist_ok=True)
        text = json.dumps(self.to_dict(), indent=2, ensure_ascii=False) + "\n"
        fd, tmp_name = tempfile.mkstemp(
            dir=str(config_path.parent), prefix=config_path.name, suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp_name, config_path)
        except OSError as exc:
            raise SettingsError(f"Cannot save settings file: {config_path} ({exc})") from exc
        return config_path
