"""Find video files in a folder."""

from __future__ import annotations

from pathlib import Path

from cinefold.core.errors import ScanError
from cinefold.core.models import MediaFile
from cinefold.core.naming import parse_filename
from cinefold.core.paths import VIDEO_EXTENSIONS, is_hidden_name, path_is_dir


def scan_folder(root: Path) -> list[MediaFile]:
    """Return the video files directly inside *root*, sorted by name.

    The scan is intentionally not recursive: a movie collection folder holds
    loose files, and already-organized folders must be left alone.
    """
    root = Path(root)
    if not path_is_dir(root):
        raise ScanError(f"Folder not found: {root}")
    try:
        entries = sorted(root.iterdir(), key=lambda entry: entry.name.casefold())
    except OSError as exc:
        raise ScanError(f"Cannot read folder: {root} ({exc})") from exc

    files: list[MediaFile] = []
    for entry in entries:
        try:
            if not entry.is_file():
                continue
        except OSError:
            continue
        if is_hidden_name(entry.name) or entry.suffix.lower() not in VIDEO_EXTENSIONS:
            continue
        files.append(MediaFile(path=entry, parsed=parse_filename(entry.name)))
    return files
