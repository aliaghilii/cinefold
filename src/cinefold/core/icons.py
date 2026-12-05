"""Set a movie poster as the Windows icon of an organized folder.

The setter is intentionally a pure-ish function with injectable download
behaviour so it can be tested without touching the network. Every failure is
raised as an :class:`IconError` (a ``ValueError``) so the executor can turn it
into a warning instead of aborting the move.
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from cinefold.core.models import PlannedAction
from cinefold.core.paths import fs_path
from cinefold.core.tmdb import poster_url

__all__ = [
    "DEFAULT_ICON_SIZES",
    "IconError",
    "IconSkipped",
    "SHChangeNotify",
    "clear_attributes",
    "download_poster",
    "make_icon_setter",
    "set_folder_icon",
    "set_folder_attributes",
]


#: ICO sizes written into every folder icon.
DEFAULT_ICON_SIZES: tuple[tuple[int, int], ...] = (
    (16, 16),
    (32, 32),
    (48, 48),
    (64, 64),
    (128, 128),
    (256, 256),
)

#: Windows file attributes used below.
FILE_ATTRIBUTE_READONLY = 0x00000001
FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_ATTRIBUTE_SYSTEM = 0x00000004
FILE_ATTRIBUTE_NORMAL = 0x00000080

SHCNE_UPDATEDIR = 0x00001000
SHCNF_PATHW = 0x0005


class IconError(ValueError):
    """Any problem while preparing or writing the folder icon."""


class IconSkipped(IconError):
    """The folder already has an icon or desktop.ini; nothing was overwritten."""


def download_poster(
    url: str,
    *,
    session: Any = None,
    timeout: float = 15.0,
) -> bytes:
    """Download *url* and return the raw image bytes."""
    getter = session.get if session is not None and hasattr(session, "get") else requests.get
    response = getter(url, timeout=timeout)
    response.raise_for_status()
    content = getattr(response, "content", None)
    if not isinstance(content, (bytes, bytearray)):
        raise IconError("The poster download did not return image bytes.")
    return bytes(content)


def _set_attributes(path: Path, attributes: int) -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.kernel32.SetFileAttributesW(fs_path(path), attributes)
    except (OSError, AttributeError):
        return


def _get_attributes(path: Path) -> int:
    if os.name != "nt":
        return 0
    try:
        result = ctypes.windll.kernel32.GetFileAttributesW(fs_path(path))
    except (OSError, AttributeError):
        return 0
    return int(result) if result != -1 else 0


def set_folder_attributes(folder: Path, desktop_ini: Path) -> None:
    """Mark *desktop_ini* hidden/system and *folder* read-only."""
    _set_attributes(desktop_ini, FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM)
    current = _get_attributes(folder)
    _set_attributes(folder, current | FILE_ATTRIBUTE_READONLY)


def clear_attributes(path: Path) -> None:
    """Reset *path* to normal attributes (removes hidden/system/readonly)."""
    if os.name != "nt":
        return
    _set_attributes(path, FILE_ATTRIBUTE_NORMAL)


def SHChangeNotify(path: Path) -> None:  # noqa: N802 - matches the Win32 name
    """Ask Explorer to refresh the folder identified by *path*."""
    if os.name != "nt":
        return
    try:
        ctypes.windll.shell32.SHChangeNotify(SHCNE_UPDATEDIR, SHCNF_PATHW, fs_path(path), None)
    except (OSError, AttributeError):
        return


def _square_pad(image: Image.Image, *, min_side: int = 256) -> Image.Image:
    """Pad *image* to a square with a transparent border."""
    image = image.convert("RGBA")
    width, height = image.size
    side = max(width, height, min_side)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(image, ((side - width) // 2, (side - height) // 2), image)
    return canvas


def _write_text(path: Path, text: str) -> None:
    target = Path(fs_path(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


def set_folder_icon(
    action: PlannedAction,
    *,
    session: Any = None,
    timeout: float = 15.0,
    sizes: tuple[tuple[int, int], ...] | list[tuple[int, int]] | None = None,
    download: Callable[[str, Any, float], bytes] | None = None,
) -> list[Path]:
    """Create ``folder.ico`` and ``desktop.ini`` for *action*'s folder.

    Returns the list of files created. Raises :class:`IconError` on any
    problem (including an already-iconised folder) so callers can warn.
    """
    if sizes is None:
        sizes = DEFAULT_ICON_SIZES
    sizes = [tuple(size) for size in sizes]

    folder = Path(action.folder)
    ico_path = folder / "folder.ico"
    ini_path = folder / "desktop.ini"

    folder.mkdir(parents=True, exist_ok=True)
    if ini_path.exists() or ico_path.exists():
        raise IconSkipped("Folder already has a desktop.ini or custom icon; left untouched.")
    if any(folder.glob("*.ico")):
        raise IconSkipped("Folder already has a custom icon; left untouched.")

    match = getattr(action, "match", None)
    movie = getattr(match, "movie", None) if match is not None else None
    poster_path = getattr(movie, "poster_path", None) if movie is not None else None
    url = poster_url(poster_path)
    if not url:
        raise IconError("No poster is available for this movie.")

    downloader = download if download is not None else download_poster
    try:
        try:
            data = downloader(url, session=session, timeout=timeout)
        except TypeError:
            try:
                data = downloader(url)
            except TypeError:
                data = downloader(url, session, timeout)
    except Exception as exc:  # noqa: BLE001 - reported as a warning by the caller
        raise IconError(f"Could not download the poster: {exc}") from exc

    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = opened.copy()
    except Exception as exc:  # noqa: BLE001
        raise IconError(f"The poster is not a valid image: {exc}") from exc

    square = _square_pad(image)
    try:
        square.save(fs_path(ico_path), format="ICO", sizes=sizes)
    except Exception as exc:  # noqa: BLE001
        raise IconError(f"Could not write the icon file: {exc}") from exc

    ini_text = "[.ShellClassInfo]\nIconFile=folder.ico\nIconIndex=0\n"
    try:
        _write_text(ini_path, ini_text)
    except OSError as exc:
        # Remove the half-written icon so a retry is clean.
        with contextlib.suppress(OSError):
            os.unlink(fs_path(ico_path))
        raise IconError(f"Could not write desktop.ini: {exc}") from exc

    set_folder_attributes(folder, ini_path)
    SHChangeNotify(folder)
    return [ico_path, ini_path]


def _accepts_three(callable_: Callable[..., Any]) -> bool:
    """Best-effort check for a ``(url, session, timeout)`` download callable."""
    try:
        import inspect

        params = inspect.signature(callable_).parameters
    except (TypeError, ValueError):
        return False
    return len(params) >= 3


def make_icon_setter(
    *,
    session: Any = None,
    timeout: float = 15.0,
    sizes: tuple[tuple[int, int], ...] | list[tuple[int, int]] | None = None,
    download: Callable[..., bytes] | None = None,
) -> Callable[[PlannedAction], list[Path]]:
    """Return an :data:`IconSetter` usable by :func:`apply_plan`."""
    if sizes is None:
        sizes = DEFAULT_ICON_SIZES

    def setter(action: PlannedAction) -> list[Path]:
        kwargs: dict[str, Any] = {
            "session": session,
            "timeout": timeout,
            "sizes": sizes,
        }
        if download is not None:
            kwargs["download"] = download
        return set_folder_icon(action, **kwargs)

    return setter


# Backwards/alternative names that tests or callers may use.
set_icon = set_folder_icon
apply_icon = set_folder_icon
create_folder_icon = set_folder_icon
icon_setter_factory = make_icon_setter
build_icon_setter = make_icon_setter
make_setter = make_icon_setter


# Optional convenience import for paths helper (kept here for compatibility).
try:
    from cinefold.core.paths import clear_attributes as _clear_attributes

    clear_attributes = _clear_attributes  # type: ignore[assignment]
except Exception:  # pragma: no cover - defensive
    pass
