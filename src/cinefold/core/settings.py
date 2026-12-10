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
from cinefold.core.options import ActionOptions

__all__ = [
    "CONFIG_FILE_NAME",
    "DEFAULT_FOLDER_TEMPLATE",
    "MATCHING_STRICTNESS_LABELS",
    "MATCHING_STRICTNESS_NAMES",
    "PROVIDER_CINEMETA",
    "PROVIDER_LABELS",
    "PROVIDER_NAMES",
    "PROVIDER_TMDB",
    "Settings",
    "config_dir",
    "mask_api_key",
    "normalize_provider",
    "validate_template",
]

DEFAULT_FOLDER_TEMPLATE = "{director}- {title} {year}"
CONFIG_FILE_NAME = "config.json"

#: Metadata providers. Cinemeta needs no key and works where TMDb is blocked.
PROVIDER_CINEMETA = "cinemeta"
PROVIDER_TMDB = "tmdb"
PROVIDER_NAMES: tuple[str, ...] = (PROVIDER_CINEMETA, PROVIDER_TMDB)
PROVIDER_LABELS: dict[str, str] = {
    PROVIDER_CINEMETA: "Cinemeta (no key needed)",
    PROVIDER_TMDB: "TMDb (free API key needed)",
}


def normalize_provider(value: object) -> str:
    """Return a valid provider name, falling back to Cinemeta."""
    text = str(value or "").strip().casefold()
    return text if text in PROVIDER_NAMES else PROVIDER_CINEMETA

#: How aggressively a match is accepted without review.
MATCHING_STRICTNESS_NAMES: tuple[str, ...] = ("cautious", "balanced", "fast")
MATCHING_STRICTNESS_LABELS: dict[str, str] = {
    "cautious": "Cautious (only very confident matches)",
    "balanced": "Balanced (recommended)",
    "fast": "Fast (accept more, with warnings)",
}


def normalize_strictness(value: object) -> str:
    """Return a valid strictness name, falling back to ``balanced``."""
    text = str(value or "").strip().casefold()
    return text if text in MATCHING_STRICTNESS_NAMES else "balanced"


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

    provider: str = PROVIDER_CINEMETA
    #: Only used by the TMDb provider; Cinemeta needs no key.
    tmdb_api_key: str = field(default="", repr=False)
    folder_template: str = DEFAULT_FOLDER_TEMPLATE
    actions: ActionOptions = field(default_factory=ActionOptions)
    language: str = "en-US"
    series_folder_template: str = "{title} ({year})"
    season_folder_template: str = "Season {season}"
    season_folder_format: str = "Season {season}"
    matching_strictness: str = "balanced"
    #: Language requested for the optional CineFold.html info pages (TMDb only).
    info_language: str = "en-US"
    # Phase C: file-name templates and the separate Movies/TV roots.
    file_template: str = "{title} ({year}) [{quality}]{ext}"
    episode_file_template: str = "{show} - S{season}E{episode} - {episode_title} [{quality}]{ext}"
    movies_folder_name: str = "Movies"
    tv_folder_name: str = "TV Shows"
    separate_root: str = ""

    @property
    def set_folder_icon(self) -> bool:
        """Whether folder icons are on (the icon switch, kept for old callers)."""
        return self.actions.icons

    @set_folder_icon.setter
    def set_folder_icon(self, value: bool) -> None:
        self.actions.icons = bool(value)

    @property
    def rename_episode_files(self) -> bool:
        """Whether file names may change (the rename switch)."""
        return self.actions.rename

    @rename_episode_files.setter
    def rename_episode_files(self, value: bool) -> None:
        self.actions.rename = bool(value)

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
        settings.provider = normalize_provider(raw.get("provider"))
        key = raw.get("tmdb_api_key", "")
        if isinstance(key, str):
            settings.tmdb_api_key = key.strip()
        template = raw.get("folder_template", DEFAULT_FOLDER_TEMPLATE)
        if not isinstance(template, str):
            raise SettingsError("folder_template must be a string.")
        validate_template(template)
        settings.folder_template = template
        settings.actions = cls._actions_from_mapping(raw)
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
        language = raw.get("language", "en-US")
        if isinstance(language, str) and language.strip():
            settings.language = language.strip()
        settings.matching_strictness = normalize_strictness(raw.get("matching_strictness"))
        info_language = raw.get("info_language")
        if isinstance(info_language, str) and info_language.strip():
            settings.info_language = info_language.strip()
        for key in (
            "file_template",
            "episode_file_template",
            "movies_folder_name",
            "tv_folder_name",
            "separate_root",
        ):
            value = raw.get(key)
            if isinstance(value, str):
                setattr(settings, key, value.strip())
        if not settings.movies_folder_name:
            settings.movies_folder_name = "Movies"
        if not settings.tv_folder_name:
            settings.tv_folder_name = "TV Shows"
        if not settings.file_template.strip():
            settings.file_template = "{title} ({year}) [{quality}]{ext}"
        if not settings.episode_file_template.strip():
            settings.episode_file_template = (
                "{show} - S{season}E{episode} - {episode_title} [{quality}]{ext}"
            )
        return settings

    @staticmethod
    def _actions_from_mapping(raw: dict) -> ActionOptions:
        """Read the action switches, falling back to the pre-0.3 flat keys."""
        stored = raw.get("actions")
        options = ActionOptions.from_mapping(stored)
        if isinstance(stored, dict):
            return options
        legacy_icon = raw.get("set_folder_icon")
        if isinstance(legacy_icon, bool):
            options.icons = legacy_icon
        legacy_rename = raw.get("rename_episode_files", raw.get("rename_episodes"))
        if isinstance(legacy_rename, bool):
            options.rename = legacy_rename
        return options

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
