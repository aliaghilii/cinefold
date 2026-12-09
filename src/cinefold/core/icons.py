"""Set a poster as the Windows icon of an organized folder.

The setter is intentionally a pure-ish function with injectable download
behaviour so it can be tested without touching the network. Every failure is
raised as an :class:`IconError` (a ``ValueError``) so the executor can turn it
into a warning instead of aborting the move.

Windows is picky about folder icons, so after writing ``folder.ico`` and
``desktop.ini`` the attributes are read back and compared with what was
requested. A mismatch (for example on an exFAT stick or a network share) is a
warning recorded in the run log, never a silent no-op.
"""

from __future__ import annotations

import contextlib
import ctypes
import io
import os
import platform
import subprocess
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import requests
from PIL import Image

from cinefold.core.models import PlannedAction
from cinefold.core.paths import fs_path, path_exists
from cinefold.core.tmdb import poster_url

__all__ = [
    "DEFAULT_ICON_SIZES",
    "DESKTOP_INI_NAME",
    "DESKTOP_INI_TEXT",
    "ICON_FILE_NAME",
    "IconDiagnostics",
    "IconError",
    "IconOutcome",
    "IconSkipped",
    "RefreshResult",
    "RepairOutcome",
    "RepairResult",
    "SHChangeNotify",
    "clear_attributes",
    "diagnose_folder",
    "download_poster",
    "drive_info",
    "iconed_folders",
    "make_icon_setter",
    "refresh_icons",
    "repair_icons",
    "set_folder_attributes",
    "set_folder_icon",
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

ICON_FILE_NAME = "folder.ico"
DESKTOP_INI_NAME = "desktop.ini"

#: ASCII-only content: no path and no translated text, so it works for folder
#: names in any script (Persian included) and on every Windows locale.
DESKTOP_INI_TEXT = (
    f"[.ShellClassInfo]\nIconResource={ICON_FILE_NAME},0\nIconFile={ICON_FILE_NAME}\nIconIndex=0\n"
)

#: Windows file attributes used below.
FILE_ATTRIBUTE_READONLY = 0x00000001
FILE_ATTRIBUTE_HIDDEN = 0x00000002
FILE_ATTRIBUTE_SYSTEM = 0x00000004
FILE_ATTRIBUTE_NORMAL = 0x00000080

SHCNE_UPDATEDIR = 0x00001000
SHCNF_PATHW = 0x0005

#: How many folders refresh_icons walks before it stops (a safety limit).
REFRESH_MAX_FOLDERS = 500


class IconError(ValueError):
    """Any problem while preparing or writing the folder icon.

    ``diagnostics`` carries what was known about the folder at the time, so the
    executor can write it into the run log even when the icon failed.
    """

    def __init__(self, message: str, *, diagnostics: IconDiagnostics | None = None) -> None:
        super().__init__(message)
        self.diagnostics = diagnostics


class IconSkipped(IconError):
    """The folder already has an icon or desktop.ini; nothing was overwritten."""


@dataclass(frozen=True)
class IconDiagnostics:
    """What Windows did with the icon files, for the run report."""

    folder: str
    drive_type: str
    filesystem: str
    windows_version: str
    desktop_ini_existed: bool
    icon_bytes: int
    icon_sizes: tuple[str, ...]
    attributes_expected: dict[str, int]
    attributes_actual: dict[str, int]
    warnings: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        """Return the diagnostics as a JSON-ready mapping."""
        return {
            "folder": self.folder,
            "drive_type": self.drive_type,
            "filesystem": self.filesystem,
            "windows_version": self.windows_version,
            "desktop_ini_existed": self.desktop_ini_existed,
            "icon_bytes": self.icon_bytes,
            "icon_sizes": list(self.icon_sizes),
            "attributes_expected": dict(self.attributes_expected),
            "attributes_actual": dict(self.attributes_actual),
            "warnings": list(self.warnings),
        }

    def as_text(self) -> str:
        """Return a compact multi-line description for logs and dialogs."""
        sizes = ", ".join(self.icon_sizes) or "unknown"
        lines = [
            f"Drive: {self.drive_type} ({self.filesystem})",
            f"Windows: {self.windows_version}",
            f"desktop.ini existed before: {'yes' if self.desktop_ini_existed else 'no'}",
            f"Icon: {self.icon_bytes} byte(s), frames {sizes}",
            "Attributes: "
            + ", ".join(
                f"{name}={value}" for name, value in sorted(self.attributes_actual.items())
            ),
        ]
        lines.extend(self.warnings)
        return "\n".join(lines)


@dataclass
class IconOutcome:
    """The files an icon setter created, plus how Windows received them."""

    files: list[Path] = field(default_factory=list)
    diagnostics: IconDiagnostics | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class RefreshResult:
    """Summary of a manual Explorer icon refresh."""

    folders: int
    ie4uinit: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class RepairOutcome:
    """Result of repairing the icon of one folder."""

    folder: Path
    status: str
    message: str = ""


@dataclass
class RepairResult:
    """Summary of a repair-icons run."""

    outcomes: list[RepairOutcome] = field(default_factory=list)

    @property
    def repaired(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "repaired")

    @property
    def skipped(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "skipped")

    @property
    def failed(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "failed")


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


# ---------------------------------------------------------------------------
# Attributes and drive diagnostics
# ---------------------------------------------------------------------------


def _attribute_names(attributes: int) -> str:
    names = []
    if attributes & FILE_ATTRIBUTE_READONLY:
        names.append("read-only")
    if attributes & FILE_ATTRIBUTE_HIDDEN:
        names.append("hidden")
    if attributes & FILE_ATTRIBUTE_SYSTEM:
        names.append("system")
    return " + ".join(names) or "none"


def _set_attributes(path: Path, attributes: int) -> bool:
    """Set Windows attributes; return True when the call was accepted."""
    if os.name != "nt":
        return True
    try:
        result = ctypes.windll.kernel32.SetFileAttributesW(fs_path(path), int(attributes))
    except (OSError, AttributeError):
        return False
    return bool(result)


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


_DRIVE_TYPES = {
    0: "unknown",
    1: "no root directory",
    2: "removable",
    3: "fixed",
    4: "network",
    5: "optical",
    6: "ram disk",
}


def _drive_type(folder: Path) -> str:
    """Return the Windows drive type name for *folder* (``fixed``, ``removable``…)."""
    if os.name != "nt":
        return "posix"
    try:
        root = os.path.splitdrive(os.path.abspath(os.fspath(folder)))[0] + os.sep
        value = ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root))
    except (OSError, AttributeError, TypeError):
        return "unknown"
    return _DRIVE_TYPES.get(int(value), f"unknown ({value})")


def _volume_filesystem(folder: Path) -> str:
    """Return the filesystem name for *folder* (NTFS, exFAT, FAT32, …)."""
    if os.name != "nt":
        return "posix"
    try:
        root = os.path.splitdrive(os.path.abspath(os.fspath(folder)))[0] + os.sep
        name = ctypes.create_unicode_buffer(256)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root),
            None,
            0,
            None,
            None,
            None,
            name,
            len(name),
        )
    except (OSError, AttributeError, TypeError):
        return "unknown"
    return (name.value or "unknown") if ok else "unknown"


def drive_info(folder: Path) -> tuple[str, str]:
    """Return ``(drive type, filesystem)`` for the drive that holds *folder*."""
    return _drive_type(folder), _volume_filesystem(folder)


def windows_version() -> str:
    """Return a readable Windows version string (best effort)."""
    try:
        return platform.platform(terse=False)
    except Exception:  # noqa: BLE001 - diagnostics must never break a run
        return platform.system() or "unknown"


def ico_info(path: Path) -> tuple[int, tuple[str, ...]]:
    """Return ``(bytes, frame sizes)`` for an ICO file (empty when unreadable)."""
    try:
        size = os.path.getsize(fs_path(path))
    except OSError:
        size = 0
    frames: list[str] = []
    try:
        with Image.open(fs_path(path)) as image:
            sizes = image.info.get("sizes") or {image.size}
            frames = sorted(f"{width}x{height}" for width, height in sizes)
    except Exception:  # noqa: BLE001 - a broken icon is reported by size only
        frames = []
    return size, tuple(frames)


def diagnose_folder(folder: Path, *, desktop_ini_existed: bool = False) -> IconDiagnostics:
    """Collect diagnostics for *folder* without changing anything."""
    folder = Path(folder)
    ico = folder / ICON_FILE_NAME
    ini = folder / DESKTOP_INI_NAME
    drive_type, filesystem = drive_info(folder)
    size, frames = ico_info(ico)
    return IconDiagnostics(
        folder=str(folder),
        drive_type=drive_type,
        filesystem=filesystem,
        windows_version=windows_version(),
        desktop_ini_existed=desktop_ini_existed,
        icon_bytes=size,
        icon_sizes=frames,
        attributes_expected={
            ICON_FILE_NAME: FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM,
            DESKTOP_INI_NAME: FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM,
            "folder": FILE_ATTRIBUTE_READONLY,
        },
        attributes_actual={
            ICON_FILE_NAME: _get_attributes(ico),
            DESKTOP_INI_NAME: _get_attributes(ini),
            "folder": _get_attributes(folder),
        },
    )


def _apply_icon_attributes(
    folder: Path,
    ico_path: Path,
    ini_path: Path,
    *,
    desktop_ini_existed: bool,
) -> IconDiagnostics:
    """Set the three expected attributes, read them back, report mismatches."""
    folder_before = _get_attributes(folder)
    folder_expected = folder_before | FILE_ATTRIBUTE_READONLY
    file_expected = FILE_ATTRIBUTE_HIDDEN | FILE_ATTRIBUTE_SYSTEM
    expected = {
        ICON_FILE_NAME: file_expected,
        DESKTOP_INI_NAME: file_expected,
        "folder": folder_expected,
    }
    _set_attributes(ico_path, file_expected)
    _set_attributes(ini_path, file_expected)
    _set_attributes(folder, folder_expected)

    actual = {
        ICON_FILE_NAME: _get_attributes(ico_path),
        DESKTOP_INI_NAME: _get_attributes(ini_path),
        "folder": _get_attributes(folder),
    }
    drive_type, filesystem = drive_info(folder)
    size, frames = ico_info(ico_path)

    warnings: list[str] = []
    if os.name == "nt":
        for name in (ICON_FILE_NAME, DESKTOP_INI_NAME, "folder"):
            missing = expected[name] & ~actual[name]
            if missing:
                warnings.append(
                    f"Windows did not keep the {_attribute_names(missing)} attribute on "
                    f"{name}; it reports {_attribute_names(actual[name])}."
                )
        if warnings and filesystem.casefold() not in {"ntfs", "unknown", "posix"}:
            warnings.append(
                f"The drive is {filesystem}; hidden/system attributes and folder icons are "
                "only reliable on NTFS. Copy the library to an NTFS drive if the icon stays wrong."
            )
    return IconDiagnostics(
        folder=str(folder),
        drive_type=drive_type,
        filesystem=filesystem,
        windows_version=windows_version(),
        desktop_ini_existed=desktop_ini_existed,
        icon_bytes=size,
        icon_sizes=frames,
        attributes_expected=expected,
        attributes_actual={name: actual[name] for name in expected},
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# Icon creation
# ---------------------------------------------------------------------------


def _square_pad(image: Image.Image, *, min_side: int = 256) -> Image.Image:
    """Pad *image* to a square with a transparent border."""
    image = image.convert("RGBA")
    width, height = image.size
    side = max(width, height, min_side)
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(image, ((side - width) // 2, (side - height) // 2), image)
    return canvas


def _write_text(path: Path, text: str) -> None:
    """Write *text* as ASCII, so the file is locale and script independent."""
    target = Path(fs_path(path))
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target, "w", encoding="ascii", newline="\n") as handle:
        handle.write(text)


def _folder_has_icon(folder: Path) -> bool:
    if path_exists(folder / DESKTOP_INI_NAME) or path_exists(folder / ICON_FILE_NAME):
        return True
    try:
        return any(folder.glob("*.ico"))
    except OSError:
        return True


def set_folder_icon(
    action: PlannedAction,
    *,
    session: Any = None,
    timeout: float = 15.0,
    sizes: tuple[tuple[int, int], ...] | list[tuple[int, int]] | None = None,
    download: Callable[[str, Any, float], bytes] | None = None,
) -> IconOutcome:
    """Create ``folder.ico`` and ``desktop.ini`` for *action*'s folder.

    Returns the files created together with the diagnostics Windows reported.
    Raises :class:`IconError` on any problem (including an already-iconised
    folder) so callers can warn without stopping the move.
    """
    if sizes is None:
        sizes = DEFAULT_ICON_SIZES
    sizes = [tuple(size) for size in sizes]

    folder = Path(action.folder)
    ico_path = folder / ICON_FILE_NAME
    ini_path = folder / DESKTOP_INI_NAME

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
        raise IconError(
            "No poster is available for this movie.",
            diagnostics=diagnose_folder(folder),
        )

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
        raise IconError(
            f"Could not download the poster: {exc}",
            diagnostics=diagnose_folder(folder),
        ) from exc

    try:
        with Image.open(io.BytesIO(data)) as opened:
            image = opened.copy()
    except Exception as exc:  # noqa: BLE001
        raise IconError(
            f"The poster is not a valid image: {exc}",
            diagnostics=diagnose_folder(folder),
        ) from exc

    square = _square_pad(image)
    try:
        square.save(fs_path(ico_path), format="ICO", sizes=sizes)
    except Exception as exc:  # noqa: BLE001
        raise IconError(
            f"Could not write the icon file: {exc}",
            diagnostics=diagnose_folder(folder),
        ) from exc

    try:
        _write_text(ini_path, DESKTOP_INI_TEXT)
    except OSError as exc:
        # Remove the half-written icon so a retry is clean.
        with contextlib.suppress(OSError):
            os.unlink(fs_path(ico_path))
        raise IconError(
            f"Could not write desktop.ini: {exc}",
            diagnostics=diagnose_folder(folder),
        ) from exc

    diagnostics = _apply_icon_attributes(folder, ico_path, ini_path, desktop_ini_existed=False)
    SHChangeNotify(folder)
    return IconOutcome(
        files=[ico_path, ini_path],
        diagnostics=diagnostics,
        warnings=list(diagnostics.warnings),
    )


def make_icon_setter(
    *,
    session: Any = None,
    timeout: float = 15.0,
    sizes: tuple[tuple[int, int], ...] | list[tuple[int, int]] | None = None,
    download: Callable[..., bytes] | None = None,
) -> Callable[[PlannedAction], IconOutcome]:
    """Return an :data:`IconSetter` usable by :func:`apply_plan`."""
    if sizes is None:
        sizes = DEFAULT_ICON_SIZES

    def setter(action: PlannedAction) -> IconOutcome:
        kwargs: dict[str, Any] = {
            "session": session,
            "timeout": timeout,
            "sizes": sizes,
        }
        if download is not None:
            kwargs["download"] = download
        return set_folder_icon(action, **kwargs)

    return setter


# ---------------------------------------------------------------------------
# Refreshing and repairing
# ---------------------------------------------------------------------------


def _default_runner(command: list[str]) -> int:
    completed = subprocess.run(command, capture_output=True, timeout=15)
    return int(completed.returncode)


def run_ie4uinit(*, runner: Callable[[list[str]], int] | None = None) -> str:
    """Run the documented safe ``ie4uinit.exe -show`` refresh; return a status."""
    if os.name != "nt":
        return "not available (not Windows)"
    command = ["ie4uinit.exe", "-show"]
    if runner is not None:
        try:
            code = runner(command)
        except Exception as exc:  # noqa: BLE001 - a refresh is best effort
            return f"failed: {exc}"
        return "ran" if code == 0 else f"failed (exit {code})"
    try:
        code = _default_runner(command)
    except FileNotFoundError:
        return "not available on this system"
    except subprocess.TimeoutExpired:
        return "failed (timed out)"
    except OSError as exc:
        return f"failed: {exc}"
    return "ran" if code == 0 else f"failed (exit {code})"


def refresh_icons(
    folder: Path,
    *,
    include_subfolders: bool = True,
    ie4uinit: bool = True,
    runner: Callable[[list[str]], int] | None = None,
) -> RefreshResult:
    """Ask Explorer to refresh *folder* (and its subfolders), then ie4uinit.

    The icon cache is never deleted: that belongs to the user. A missing
    ``ie4uinit.exe`` is reported, not treated as an error.
    """
    folder = Path(folder)
    if not path_exists(folder):
        raise IconError(f"The folder does not exist: {folder}")

    folders: list[Path] = [folder] if not include_subfolders else []
    if include_subfolders:
        for dirpath, _dirnames, _files in os.walk(fs_path(folder)):
            if len(folders) >= REFRESH_MAX_FOLDERS:
                break
            path = Path(dirpath)
            if path not in folders:
                folders.append(path)
    for path in folders:
        SHChangeNotify(path)

    warnings: list[str] = []
    status = "skipped" if not ie4uinit else run_ie4uinit(runner=runner)
    if status.startswith("failed"):
        warnings.append(f"The Explorer refresh helper could not run: {status}.")
    return RefreshResult(folders=len(folders), ie4uinit=status, warnings=warnings)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _ini_points_elsewhere(text: str) -> bool:
    """Return True when a desktop.ini clearly belongs to another icon."""
    if ICON_FILE_NAME in text:
        return False
    return "IconFile=" in text or "IconResource=" in text


def iconed_folders(log_dir: Path | None = None) -> list[Path]:
    """Return folders this tool set icons on, newest run first.

    Only run logs written by CineFold are read; no folder is guessed.
    """
    from cinefold.core.runlog import read_log, runs_dir

    folder = Path(log_dir) if log_dir is not None else runs_dir()
    if not folder.is_dir():
        return []
    found: dict[str, Path] = {}
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            data = read_log(path)
        except (OSError, ValueError):
            continue
        for entry in data.get("entries") or []:
            if not isinstance(entry, dict):
                continue
            for icon_file in entry.get("icon_files") or []:
                icon_path = Path(str(icon_file))
                if icon_path.name in {ICON_FILE_NAME, DESKTOP_INI_NAME}:
                    found.setdefault(str(icon_path.parent).casefold(), icon_path.parent)
    return list(found.values())


def repair_icons(
    folders: Iterable[Path] | None = None,
    *,
    log_dir: Path | None = None,
) -> RepairResult:
    """Re-apply the icon attributes of folders this tool already iconised.

    The poster is never downloaded again: the existing ``folder.ico`` is reused.
    A folder whose icon file is gone, or whose ``desktop.ini`` was written by
    something else, is skipped with a note.
    """
    targets = list(folders) if folders is not None else iconed_folders(log_dir)
    result = RepairResult()
    for folder in targets:
        folder = Path(folder)
        ico_path = folder / ICON_FILE_NAME
        ini_path = folder / DESKTOP_INI_NAME
        if not path_exists(folder):
            result.outcomes.append(RepairOutcome(folder, "skipped", "The folder no longer exists."))
            continue
        if not path_exists(ico_path):
            result.outcomes.append(
                RepairOutcome(
                    folder,
                    "skipped",
                    "folder.ico is missing; scan the folder and set the icon again.",
                )
            )
            continue
        ini_text = _read_text(ini_path)
        if _ini_points_elsewhere(ini_text):
            result.outcomes.append(
                RepairOutcome(
                    folder,
                    "skipped",
                    "A desktop.ini written by something else is present; left untouched.",
                )
            )
            continue
        try:
            _write_text(ini_path, DESKTOP_INI_TEXT)
        except OSError as exc:
            result.outcomes.append(
                RepairOutcome(folder, "failed", f"Could not write desktop.ini: {exc}")
            )
            continue
        diagnostics = _apply_icon_attributes(
            folder, ico_path, ini_path, desktop_ini_existed=bool(ini_text)
        )
        SHChangeNotify(folder)
        message = "\n".join(diagnostics.warnings)
        result.outcomes.append(
            RepairOutcome(folder, "failed" if diagnostics.warnings else "repaired", message)
        )
    return result


# Backwards/alternative names that tests or callers may use.
set_icon = set_folder_icon
apply_icon = set_folder_icon
create_folder_icon = set_folder_icon
icon_setter_factory = make_icon_setter
build_icon_setter = make_icon_setter
make_setter = make_icon_setter
