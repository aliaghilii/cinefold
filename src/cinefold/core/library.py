"""Understand the folder the user browsed and infer show/season hints.

Real series folders are rarely flat. A library root holds one folder per show,
a show folder holds one folder per season, and a season folder holds episodes
that often carry no title at all (``01.mkv``). This module detects which of
those layouts was browsed, scans it with a depth and file-count limit, and
fills the missing title/season from the folder names.

Nothing here changes a file; it only reads folder names.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

from cinefold.core.errors import ScanError
from cinefold.core.models import MediaFile, MediaKind, ParsedName
from cinefold.core.naming import parse_filename
from cinefold.core.paths import VIDEO_EXTENSIONS, is_hidden_name, path_is_dir

#: How deep below the browsed folder CineFold looks for videos.
DEFAULT_MAX_DEPTH = 4
#: Safety limit: stop after this many video files and warn the user.
DEFAULT_MAX_FILES = 2000
#: Confidence given to a title read from a folder name because the file lacked one.
FOLDER_HINT_CONFIDENCE = 0.7


class LibraryMode(StrEnum):
    """The layout the user browsed."""

    LIBRARY_ROOT = "library_root"
    SHOW_FOLDER = "show_folder"
    SEASON_FOLDER = "season_folder"
    FLAT = "flat"

    @property
    def label(self) -> str:
        """Return a short human description of the layout."""
        return {
            LibraryMode.LIBRARY_ROOT: "a library with several shows",
            LibraryMode.SHOW_FOLDER: "a single show folder with seasons",
            LibraryMode.SEASON_FOLDER: "a single season folder",
            LibraryMode.FLAT: "a flat folder of loose files",
        }[self]


_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")

#: Persian number words used in season folder names.
_PERSIAN_NUMBERS = {
    "اول": 1,
    "دوم": 2,
    "سوم": 3,
    "چهارم": 4,
    "پنجم": 5,
    "ششم": 6,
    "هفتم": 7,
    "هشتم": 8,
    "نهم": 9,
    "دهم": 10,
}

_SEASON_PATTERNS: tuple[tuple[re.Pattern[str], int | None], ...] = (
    (re.compile(r"^season[\s._-]*(\d{1,3})$", re.IGNORECASE), None),
    (re.compile(r"^s(\d{1,3})$", re.IGNORECASE), None),
    (re.compile(r"^series[\s._-]*(\d{1,3})$", re.IGNORECASE), None),
    (re.compile(r"^specials?$", re.IGNORECASE), 0),
    (re.compile(r"^season[\s._-]*specials?$", re.IGNORECASE), 0),
    (re.compile(r"^فصل[\s._-]*(\S+)$"), None),
    (re.compile(r"^ویژه$"), 0),
)


@dataclass
class ScanResult:
    """What a library scan found, plus the warnings shown to the user."""

    root: Path
    files: list[MediaFile] = field(default_factory=list)
    mode: LibraryMode = LibraryMode.FLAT
    recursive: bool = False
    warnings: list[str] = field(default_factory=list)
    truncated: bool = False


def _number(text: str) -> int | None:
    """Return the integer in *text* (ASCII or Persian digits), else None."""
    cleaned = text.strip().translate(_PERSIAN_DIGITS)
    if cleaned.isdigit():
        try:
            return int(cleaned)
        except ValueError:
            return None
    return _PERSIAN_NUMBERS.get(cleaned)


def season_number_from_name(name: str) -> int | None:
    """Return the season number a folder name encodes, or None.

    Understands ``Season 1``, ``Season 01``, ``S01``, ``Series 1``,
    ``Specials`` and Persian ``فصل ۱``.
    """
    text = (name or "").strip()
    if not text:
        return None
    for pattern, fixed in _SEASON_PATTERNS:
        found = pattern.match(text)
        if found is None:
            continue
        if fixed is not None:
            return fixed
        return _number(found.group(1))
    return None


def is_season_folder(name: str) -> bool:
    """Return True when *name* looks like a season folder."""
    return season_number_from_name(name) is not None


def _has_videos(folder: Path, max_depth: int = 2) -> bool:
    """Return True when *folder* contains a video within *max_depth* levels."""
    stack: list[tuple[Path, int]] = [(folder, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if is_hidden_name(entry.name):
                continue
            try:
                if entry.is_file():
                    if Path(entry.name).suffix.lower() in VIDEO_EXTENSIONS:
                        return True
                elif depth < max_depth and entry.is_dir():
                    stack.append((Path(entry.path), depth + 1))
            except OSError:
                continue
    return False


def _child_dirs(root: Path) -> list[Path]:
    try:
        entries = list(os.scandir(root))
    except OSError as exc:
        raise ScanError(f"Cannot read folder: {root} ({exc})") from exc
    folders: list[Path] = []
    for entry in entries:
        if is_hidden_name(entry.name):
            continue
        try:
            if entry.is_dir():
                folders.append(Path(entry.path))
        except OSError:
            continue
    folders.sort(key=lambda path: path.name.casefold())
    return folders


def detect_library_mode(root: Path) -> LibraryMode:
    """Detect what kind of folder *root* is.

    A season folder is recognised by its own name. A folder that directly
    contains season folders is a show folder. A folder whose subfolders hold
    videos (but which holds no videos itself) is a library root. Everything
    else is a flat folder.
    """
    root = Path(root)
    if not path_is_dir(root):
        raise ScanError(f"Folder not found: {root}")
    children = _child_dirs(root)
    season_children = [child for child in children if is_season_folder(child.name)]

    direct_videos = False
    try:
        for entry in os.scandir(root):
            if is_hidden_name(entry.name):
                continue
            if entry.is_file() and Path(entry.name).suffix.lower() in VIDEO_EXTENSIONS:
                direct_videos = True
                break
    except OSError as exc:
        raise ScanError(f"Cannot read folder: {root} ({exc})") from exc

    if is_season_folder(root.name) and direct_videos:
        return LibraryMode.SEASON_FOLDER
    if season_children:
        return LibraryMode.SHOW_FOLDER
    show_children = [child for child in children if _has_videos(child)]
    if not direct_videos and show_children:
        return LibraryMode.LIBRARY_ROOT
    if direct_videos and len(show_children) >= 2:
        return LibraryMode.LIBRARY_ROOT
    return LibraryMode.FLAT


def _clean_folder_text(name: str) -> str:
    text = re.sub(r"[._]+", " ", name)
    return re.sub(r"\s+", " ", text).strip()


def folder_hint(folder: Path) -> tuple[str, int | None]:
    """Return ``(title, year)`` read from a folder name.

    ``Lost (2004)`` yields ``("Lost", 2004)``; a plain ``The Office`` yields
    ``("The Office", None)``.
    """
    parsed = parse_filename(folder.name)
    title = parsed.title.strip() or _clean_folder_text(folder.name)
    return title, parsed.year


def _season_folder_between(path: Path, root: Path, mode: LibraryMode) -> Path | None:
    """Return the season folder holding *path*, if any."""
    current = path.parent
    while current != current.parent and current != root.parent:
        if is_season_folder(current.name):
            return current
        current = current.parent
    return None


def _show_folder_between(path: Path, root: Path, mode: LibraryMode) -> Path | None:
    """Return the show folder for *path*, if the layout has one."""
    if mode is LibraryMode.SEASON_FOLDER:
        return root.parent
    if mode is LibraryMode.SHOW_FOLDER:
        return root
    if mode is LibraryMode.LIBRARY_ROOT:
        current = path.parent
        while current != current.parent and current != root:
            if current.parent == root:
                return None if is_season_folder(current.name) else current
            current = current.parent
        return None
    return None


def infer_show_context(
    path: Path, root: Path, mode: LibraryMode
) -> tuple[ParsedName, Path | None, Path | None]:
    """Fill missing title/season from the folder layout around *path*.

    Returns the enriched parsed name, the detected show folder, and the
    detected season folder. The nearest ancestor that is not a season folder
    provides the show name, except that the browsed root is used only when it
    really is the show folder.
    """
    parsed = parse_filename(path.name)
    season_folder = _season_folder_between(path, root, mode)
    show_folder = _show_folder_between(path, root, mode)

    title = parsed.title.strip()
    year = parsed.year
    if not title and show_folder is not None:
        hint_title, hint_year = folder_hint(show_folder)
        title = hint_title
        year = year if year is not None else hint_year
    confidence = parsed.confidence
    if title and not parsed.title.strip():
        confidence = max(confidence, FOLDER_HINT_CONFIDENCE)

    season = parsed.season
    if season is None and season_folder is not None:
        season = season_number_from_name(season_folder.name)
    absolute = parsed.absolute
    if season is not None and season_folder is not None:
        absolute = False
    if absolute and not parsed.title.strip():
        # A bare episode number (``01.mkv``) is only ambiguous without folders.
        confidence = parsed.confidence

    enriched = replace(
        parsed,
        title=title,
        year=year,
        confidence=confidence,
        season=season,
        absolute=absolute,
        media_kind=MediaKind.EPISODE
        if (parsed.media_kind is MediaKind.EPISODE or season is not None)
        else parsed.media_kind,
    )
    return enriched, show_folder, season_folder


def _collect(root: Path, max_depth: int, max_files: int) -> tuple[list[Path], list[str], bool]:
    """Walk *root* and return video paths, warnings, and whether it stopped early."""
    warnings: list[str] = []
    collected: list[Path] = []
    truncated = False
    depth_warned = False
    stack: list[tuple[Path, int]] = [(root, 0)]
    while stack:
        current, depth = stack.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise ScanError(f"Cannot read folder: {current} ({exc})") from exc
        for entry in entries:
            if is_hidden_name(entry.name):
                continue
            try:
                if entry.is_file():
                    if Path(entry.name).suffix.lower() not in VIDEO_EXTENSIONS:
                        continue
                    if len(collected) >= max_files:
                        truncated = True
                        break
                    collected.append(Path(entry.path))
                elif entry.is_dir():
                    if depth + 1 > max_depth:
                        if not depth_warned and _has_videos(Path(entry.path), max_depth=1):
                            warnings.append(
                                f"Skipped folders deeper than {max_depth} levels under {root}."
                            )
                            depth_warned = True
                        continue
                    stack.append((Path(entry.path), depth + 1))
            except OSError:
                continue
        if truncated:
            break
    if truncated:
        warnings.append(
            f"Stopped after {max_files} video files to keep the scan fast; "
            "narrow the folder and scan again."
        )
    collected.sort(key=lambda path: str(path).casefold())
    return collected, warnings, truncated


def scan_library(
    root: Path,
    *,
    recursive: bool | None = None,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_files: int = DEFAULT_MAX_FILES,
) -> ScanResult:
    """Scan *root*, infer folder context, and report the detected layout.

    ``recursive=None`` turns recursion on for series-looking layouts and off
    for a flat folder of loose files, which is the safe default for movies.
    """
    root = Path(root)
    if not path_is_dir(root):
        raise ScanError(f"Folder not found: {root}")
    mode = detect_library_mode(root)
    do_recursive = recursive if recursive is not None else mode is not LibraryMode.FLAT

    if do_recursive:
        paths, warnings, truncated = _collect(root, max_depth, max_files)
    else:
        paths = []
        warnings = []
        truncated = False
        try:
            entries = sorted(os.scandir(root), key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise ScanError(f"Cannot read folder: {root} ({exc})") from exc
        for entry in entries:
            if is_hidden_name(entry.name):
                continue
            try:
                if entry.is_file() and Path(entry.name).suffix.lower() in VIDEO_EXTENSIONS:
                    paths.append(Path(entry.path))
            except OSError:
                continue

    files: list[MediaFile] = []
    for path in paths:
        parsed, show_folder, season_folder = infer_show_context(path, root, mode)
        files.append(
            MediaFile(
                path=path,
                parsed=parsed,
                kind=parsed.media_kind,
                library_root=root,
                show_folder=show_folder,
                season_folder=season_folder,
            )
        )
    return ScanResult(
        root=root,
        files=files,
        mode=mode,
        recursive=do_recursive,
        warnings=warnings,
        truncated=truncated,
    )
