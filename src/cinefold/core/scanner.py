"""Find video files in a folder."""

from __future__ import annotations

from pathlib import Path

from cinefold.core.errors import ScanError
from cinefold.core.models import MediaFile
from cinefold.core.naming import parse_filename
from cinefold.core.paths import VIDEO_EXTENSIONS, is_hidden_name, path_is_dir


def _collect(root: Path, recursive: bool) -> list[Path]:
    if not recursive:
        try:
            return sorted(root.iterdir(), key=lambda entry: entry.name.casefold())
        except OSError as exc:
            raise ScanError(f"Cannot read folder: {root} ({exc})") from exc
    collected: list[Path] = []
    try:
        for entry in root.rglob("*"):
            collected.append(entry)
    except OSError as exc:
        raise ScanError(f"Cannot read folder: {root} ({exc})") from exc
    collected.sort(key=lambda p: str(p).casefold())
    return collected


def scan_folder(
    root: Path, *, recursive: bool = False, include_subfolders: bool = False
) -> list[MediaFile]:
    """Return the video files inside *root*, sorted by name.

    The scan is not recursive by default: a movie collection folder holds
    loose files, and already-organized folders must be left alone. Pass
    ``recursive`` (or ``include_subfolders``) to descend into subfolders,
    which is needed for torrent-style containers.
    """
    root = Path(root)
    if not path_is_dir(root):
        raise ScanError(f"Folder not found: {root}")
    do_recursive = bool(recursive or include_subfolders)
    try:
        entries = _collect(root, do_recursive)
    except ScanError:
        raise

    files: list[MediaFile] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        if is_hidden_name(entry.name) or entry.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        parsed = parse_filename(entry.name)
        files.append(MediaFile(path=entry, parsed=parsed, kind=parsed.media_kind))
    return files
