"""Windows-aware path helpers (long paths, sidecars, existence checks)."""

from __future__ import annotations

import os
from pathlib import Path

VIDEO_EXTENSIONS = frozenset(
    {
        ".mkv",
        ".mp4",
        ".avi",
        ".m4v",
        ".mov",
        ".wmv",
        ".mpg",
        ".mpeg",
        ".ts",
        ".m2ts",
        ".webm",
        ".flv",
        ".ogm",
        ".divx",
        ".vob",
    }
)

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".sub", ".vtt"})

#: Characters Windows forbids in file and folder names.
WINDOWS_ILLEGAL_CHARS = '<>:"/\\|?*'

#: Device names that cannot be used as a file or folder name on Windows.
WINDOWS_RESERVED_NAMES = frozenset(
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{index}" for index in range(1, 10)}
    | {f"LPT{index}" for index in range(1, 10)}
)


def fs_path(path: os.PathLike[str] | str) -> str:
    """Return *path* in a form that supports Windows long paths.

    The ``\\\\?\\`` prefix lifts the legacy MAX_PATH limit. It is harmless for
    short paths, so all file operations in the core go through this helper.
    """
    text = os.path.abspath(os.fspath(path))
    if text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def path_exists(path: os.PathLike[str] | str) -> bool:
    """``os.path.exists`` that understands long paths."""
    return os.path.exists(fs_path(path))


def path_is_dir(path: os.PathLike[str] | str) -> bool:
    """``os.path.isdir`` that understands long paths."""
    return os.path.isdir(fs_path(path))


def make_dirs(path: os.PathLike[str] | str) -> None:
    """Create *path* and its parents, supporting long paths."""
    os.makedirs(fs_path(path), exist_ok=True)


def find_sidecars(video: Path) -> list[Path]:
    """Return subtitle files next to *video* that share its base name."""
    folder = video.parent
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    stem = video.stem.lower()
    sidecars = [
        entry
        for entry in entries
        if entry != video
        and entry.suffix.lower() in SUBTITLE_EXTENSIONS
        and entry.stem.lower() == stem
        and entry.is_file()
    ]
    return sorted(sidecars)


def is_hidden_name(name: str) -> bool:
    """Return True for dot-files and Windows shortcut/hidden metadata files."""
    lowered = name.lower()
    return lowered.startswith(".") or lowered in {"desktop.ini", "thumbs.db"}
