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

SUBTITLE_EXTENSIONS = frozenset({".srt", ".ass", ".ssa", ".sub", ".idx", ".vtt"})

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
    """Return subtitle files next to *video* that share its base name.

    Language-suffixed subtitles (``name.fa.srt``, ``name.en.srt``) are
    included alongside the plain ``name.srt`` form.
    """
    folder = video.parent
    try:
        entries = list(folder.iterdir())
    except OSError:
        return []
    stem = video.stem.lower()
    sidecars: list[Path] = []
    for entry in entries:
        if entry == video or not entry.is_file():
            continue
        if entry.suffix.lower() not in SUBTITLE_EXTENSIONS:
            continue
        entry_stem = entry.stem.lower()
        if entry_stem == stem:
            sidecars.append(entry)
            continue
        # Language suffix form: ``<video stem>.<lang>.<ext>``.
        if entry_stem.startswith(stem + "."):
            suffix_part = entry_stem[len(stem) + 1 :]
            # Accept a short language code (no further dots) as a sidecar.
            if suffix_part and "." not in suffix_part:
                sidecars.append(entry)
    return sorted(sidecars)


def is_hidden_name(name: str) -> bool:
    """Return True for dot-files and Windows shortcut/hidden metadata files."""
    lowered = name.lower()
    return lowered.startswith(".") or lowered in {"desktop.ini", "thumbs.db"}


def set_file_attributes(path: os.PathLike[str] | str, attributes: int) -> None:
    """Set the Windows attributes of *path* (no-op on other platforms)."""
    if os.name != "nt":
        return
    import ctypes

    try:
        ctypes.windll.kernel32.SetFileAttributesW(fs_path(path), int(attributes))
    except (OSError, AttributeError):
        return


def get_file_attributes(path: os.PathLike[str] | str) -> int:
    """Return the Windows attributes of *path* (0 on other platforms)."""
    if os.name != "nt":
        return 0
    import ctypes

    try:
        result = ctypes.windll.kernel32.GetFileAttributesW(fs_path(path))
    except (OSError, AttributeError):
        return 0
    return int(result) if result != -1 else 0


def clear_file_attributes(path: os.PathLike[str] | str) -> None:
    """Reset *path* to normal attributes (removes hidden/system/readonly)."""
    if os.name != "nt":
        return
    set_file_attributes(path, 0x00000080)  # FILE_ATTRIBUTE_NORMAL


# Short aliases used by some callers/tests.
clear_attributes = clear_file_attributes
set_attributes = set_file_attributes
get_attributes = get_file_attributes
