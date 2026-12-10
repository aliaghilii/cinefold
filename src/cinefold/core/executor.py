"""Apply a plan: move files, set icons, rename folders, and write an undo log.

Safety rules enforced here:

* Only ``READY`` actions are touched; ``REVIEW``/``SKIP`` items need explicit approval.
* An existing target folder or file is never overwritten.
* The log is written before the first change and updated after every item, so a
  crash still leaves a complete record of what was done.
* Icon failures are warnings and never block a move.
"""

from __future__ import annotations

import contextlib
import errno
import os
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import requests

from cinefold.core.icons import IconOutcome
from cinefold.core.infopage import INFO_FILE_NAME, POSTER_FILE_NAME, render_info_page
from cinefold.core.models import ActionType, MediaKind, PlannedAction, PlanStatus
from cinefold.core.paths import fs_path, make_dirs, path_exists
from cinefold.core.runlog import new_log, new_run_id, runs_dir, write_log
from cinefold.core.settings import Settings

#: Callable that sets the folder icon and returns what it created.
IconSetter = Callable[[PlannedAction], "IconOutcome | list[Path]"]

#: Order in which action types run: a rename must precede moves inside it.
_ACTION_ORDER = {
    ActionType.RENAME_FOLDER: 0,
    ActionType.MOVE: 1,
    ActionType.SET_ICON: 2,
    ActionType.INFO_PAGE: 3,
}


@dataclass
class ActionOutcome:
    """Result of applying one planned action."""

    action: PlannedAction
    status: str
    message: str = ""


@dataclass
class ApplyResult:
    """Summary of an apply run."""

    run_id: str
    log_path: Path | None
    outcomes: list[ActionOutcome] = field(default_factory=list)
    #: Every warning recorded in the run log, including icon diagnostics.
    warnings: list[str] = field(default_factory=list)

    @property
    def moved(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status in ("moved", "renamed"))

    @property
    def icons(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "iconed")

    @property
    def info_pages(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "infoed")

    @property
    def failed(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "failed")


def _describe_os_error(exc: OSError) -> str:
    if isinstance(exc, PermissionError):
        return "Access denied. The file may be open in another program or read-only."
    if getattr(exc, "winerror", None) == 32 or exc.errno == errno.EACCES:
        return "The file is in use by another program."
    if exc.errno == errno.ENOSPC:
        return "There is not enough free disk space."
    return str(exc) or exc.__class__.__name__


def _move_file(source: Path, target: Path) -> None:
    """Move one file without ever overwriting the target."""
    if path_exists(target):
        raise FileExistsError(f"Target already exists: {target}")
    shutil.move(fs_path(source), fs_path(target))


def _remove_empty_folder(folder: Path) -> None:
    try:
        if os.listdir(fs_path(folder)):
            return
    except OSError:
        return
    try:
        os.rmdir(fs_path(folder))
    except OSError:
        return


def _new_entry(action: PlannedAction, root: Path) -> dict:
    return {
        "kind": action.action_type.value,
        "source": str(action.source),
        "target": str(action.target),
        "folder": str(action.folder),
        "root": str(root),
        "folder_created": False,
        "sidecars": [],
        "icon_files": [],
        "info_files": [],
        "icon_diagnostics": None,
        "warnings": [],
        "status": "failed",
        "error": "",
        "unit_folder": str(action.unit_folder) if getattr(action, "unit_folder", None) else None,
        "unit_extras": [str(p) for p in getattr(action, "unit_extras", [])],
        "renames": [],
    }


def _record_icon_result(entry: dict, created: object) -> None:
    """Add the files and diagnostics of one icon attempt to *entry*."""
    entry["warnings"].extend(getattr(created, "warnings", []) or [])
    diagnostics = getattr(created, "diagnostics", None)
    if diagnostics is not None:
        entry["icon_diagnostics"] = diagnostics.to_dict()
    files = getattr(created, "files", created)
    if isinstance(files, (list, tuple)):
        entry["icon_files"].extend(str(path) for path in files)


def _record_icon_error(entry: dict, exc: Exception) -> None:
    """Keep the diagnostics of an icon failure in the run log."""
    diagnostics = getattr(exc, "diagnostics", None)
    if diagnostics is not None:
        entry["icon_diagnostics"] = diagnostics.to_dict()


def apply_plan(
    actions: list[PlannedAction],
    *,
    root: Path,
    settings: Settings,
    log_dir: Path | None = None,
    icon_setter: IconSetter | None = None,
) -> ApplyResult:
    """Apply every ``READY`` action and return the run summary."""
    applicable = [
        action
        for action in actions
        if action.status == PlanStatus.READY
        and not (action.action_type is ActionType.SET_ICON and icon_setter is None)
    ]
    if not applicable:
        return ApplyResult(run_id="", log_path=None)
    applicable.sort(key=lambda action: _ACTION_ORDER.get(action.action_type, 1))

    log_folder = Path(log_dir) if log_dir is not None else runs_dir()
    log_folder.mkdir(parents=True, exist_ok=True)
    run_id = new_run_id(log_folder)
    log_path = log_folder / f"{run_id}.json"
    log = new_log(run_id=run_id, root=root, template=settings.folder_template)
    write_log(log_path, log)

    result = ApplyResult(run_id=run_id, log_path=log_path)
    # Folders this very run creates (Phase C, C3 multi-quality): a second
    # quality of the same movie merges into its sibling's folder, while
    # hand-made folders still refuse.
    created_folders: set[str] = set()
    for action in applicable:
        entry, outcome = _apply_one(
            action,
            root=root,
            settings=settings,
            icon_setter=icon_setter,
            created_folders=created_folders,
        )
        if entry.get("folder_created"):
            created_folders.add(str(action.folder))
        log.entries.append(entry)
        write_log(log_path, log)
        result.outcomes.append(outcome)
        result.warnings.extend(entry.get("warnings") or [])

    log.finished_at = datetime.now().isoformat(timespec="seconds")
    write_log(log_path, log)
    return result


def _sidecar_target_name(sidecar: Path, video_source: Path, video_target: Path) -> str:
    source_stem = video_source.stem
    sidecar_stem = sidecar.stem
    remainder = ""
    lowered_source = source_stem.casefold()
    lowered_sidecar = sidecar_stem.casefold()
    if lowered_sidecar == lowered_source:
        remainder = ""
    elif lowered_sidecar.startswith(lowered_source + "."):
        remainder = sidecar_stem[len(source_stem) :]
    return video_target.stem + remainder + sidecar.suffix


def _remove_empty_parents(folder: Path, root: Path) -> None:
    current = folder.parent
    while current != root and current != current.parent:
        if not path_exists(current):
            break
        try:
            if os.listdir(fs_path(current)):
                break
        except OSError:
            break
        _remove_empty_folder(current)
        current = current.parent


def _apply_one(
    action: PlannedAction,
    *,
    root: Path,
    settings: Settings,
    icon_setter: IconSetter | None,
    created_folders: set[str] | None = None,
) -> tuple[dict, ActionOutcome]:
    if action.action_type is ActionType.SET_ICON:
        return _apply_icon(action, root=root, icon_setter=icon_setter)
    if action.action_type is ActionType.RENAME_FOLDER:
        return _apply_rename(action, root=root)
    if action.action_type is ActionType.INFO_PAGE:
        return _apply_info(action, root=root)
    return _apply_move(
        action,
        root=root,
        settings=settings,
        icon_setter=icon_setter,
        created_folders=created_folders or set(),
    )


def _apply_icon(
    action: PlannedAction,
    *,
    root: Path,
    icon_setter: IconSetter | None,
) -> tuple[dict, ActionOutcome]:
    entry = _new_entry(action, root)
    folder = action.folder
    if not path_exists(folder):
        entry["error"] = "The folder does not exist; no icon was set."
        return entry, ActionOutcome(action, "failed", entry["error"])
    if icon_setter is None:
        entry["status"] = "skipped"
        entry["error"] = "Folder icons are turned off."
        return entry, ActionOutcome(action, "skipped", entry["error"])
    try:
        created = icon_setter(action)
    except Exception as exc:  # noqa: BLE001 - report, never crash the run
        entry["error"] = f"Folder icon could not be set: {exc}"
        entry["warnings"].append(entry["error"])
        _record_icon_error(entry, exc)
        return entry, ActionOutcome(action, "failed", entry["error"])
    _record_icon_result(entry, created)
    entry["status"] = "iconed"
    return entry, ActionOutcome(action, "iconed")


def _apply_rename(action: PlannedAction, *, root: Path) -> tuple[dict, ActionOutcome]:
    entry = _new_entry(action, root)
    source = action.source
    target = action.folder
    if not path_exists(source):
        entry["error"] = "The folder to rename no longer exists."
        return entry, ActionOutcome(action, "failed", entry["error"])
    if path_exists(target):
        entry["error"] = "A folder with the new name already exists; nothing was renamed."
        return entry, ActionOutcome(action, "failed", entry["error"])
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(fs_path(source), fs_path(target))
    except OSError as exc:
        entry["error"] = f"Could not rename the folder: {_describe_os_error(exc)}"
        return entry, ActionOutcome(action, "failed", entry["error"])
    entry["status"] = "renamed"
    return entry, ActionOutcome(action, "renamed")


def _write_text_atomic(path: Path, text: str) -> None:
    """Write *text* without leaving a half-written page behind."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix="cinefold-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        raise


def _download_poster(url: str, target: Path, *, timeout: float = 20.0) -> bool:
    """Download the poster next to the page so it works offline."""
    if path_exists(target):
        return True
    try:
        response = requests.get(url, timeout=timeout)
        response.raise_for_status()
        content = response.content
    except requests.RequestException:
        return False
    if not content:
        return False
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix="poster-", suffix=".tmp")
        with os.fdopen(fd, "wb") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, target)
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(tmp_name)
        return False
    return True


def _apply_info(action: PlannedAction, *, root: Path) -> tuple[dict, ActionOutcome]:
    """Write CineFold.html (and the poster) into the action's folder."""
    entry = _new_entry(action, root)
    folder = action.folder
    target = folder / INFO_FILE_NAME
    info = action.info if isinstance(action.info, dict) else {}
    if not path_exists(folder):
        entry["status"] = "skipped"
        entry["error"] = "The folder does not exist yet; no info page was written."
        return entry, ActionOutcome(action, "skipped", entry["error"])
    if path_exists(target):
        entry["status"] = "skipped"
        entry["error"] = f"A {INFO_FILE_NAME} already exists; it was left untouched."
        return entry, ActionOutcome(action, "skipped", entry["error"])

    poster_name: str | None = None
    poster_url = info.get("poster_url")
    if isinstance(poster_url, str) and poster_url.strip():
        poster_path = folder / POSTER_FILE_NAME
        if _download_poster(poster_url.strip(), poster_path):
            poster_name = POSTER_FILE_NAME
            entry["info_files"].append(str(poster_path))
        else:
            entry["warnings"].append(
                "The poster could not be downloaded; the page links to it online."
            )
    try:
        html = render_info_page(
            info,
            poster_src=poster_name or (poster_url if isinstance(poster_url, str) else None),
            language=str(info.get("language") or "en-US"),
        )
        _write_text_atomic(target, html)
    except OSError as exc:
        entry["error"] = f"Could not write the info page: {_describe_os_error(exc)}"
        return entry, ActionOutcome(action, "failed", entry["error"])
    entry["info_files"].append(str(target))
    entry["status"] = "infoed"
    return entry, ActionOutcome(action, "infoed")


def _rename_inside(entry: dict, src: Path, dst: Path) -> bool:
    """Rename *src* to *dst* inside a unit folder, recording it for undo."""
    if src == dst:
        return True
    if path_exists(dst):
        entry["warnings"].append(f"Kept in place to avoid overwriting: {dst.name}")
        return False
    try:
        shutil.move(fs_path(src), fs_path(dst))
    except OSError as exc:
        entry["warnings"].append(f"Could not rename {src.name}: {_describe_os_error(exc)}")
        return False
    entry["renames"].append({"source": str(src), "target": str(dst), "status": "renamed"})
    return True


def _apply_unit(
    action: PlannedAction,
    entry: dict,
    *,
    root: Path,
    settings: Settings,
    icon_setter: IconSetter | None,
) -> tuple[dict, ActionOutcome]:
    """Move/rename the whole folder as one unit, renaming contents inside."""
    unit = action.unit_folder
    warnings: list[str] = entry["warnings"]
    if unit is None or not path_exists(unit):
        entry["error"] = "The folder to move no longer exists."
        return entry, ActionOutcome(action, "failed", entry["error"])
    target_folder = action.folder
    # Moving the folder itself: rename when the parent is the same, else move.
    folder_moved = unit != target_folder
    if folder_moved:
        if path_exists(target_folder):
            entry["error"] = "The target folder already exists; nothing was moved."
            return entry, ActionOutcome(action, "failed", entry["error"])
        try:
            target_folder.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(fs_path(unit), fs_path(target_folder))
        except OSError as exc:
            entry["error"] = f"Could not move the folder: {_describe_os_error(exc)}"
            return entry, ActionOutcome(action, "failed", entry["error"])
        entry["folder_created"] = True
    current_folder = target_folder
    video_now = current_folder / action.source.name
    if action.target.name != action.source.name:
        _rename_inside(entry, video_now, current_folder / action.target.name)
    planned_names = list(getattr(action, "sidecar_target_names", []) or [])
    for index, sidecar in enumerate(action.sidecars):
        planned_name = planned_names[index] if index < len(planned_names) else ""
        try:
            rel_inside = sidecar.relative_to(unit)
        except ValueError:
            rel_inside = None
        if rel_inside is not None:
            rel = rel_inside
            src_now = current_folder / rel
            fallback = _sidecar_target_name(sidecar, action.source, action.target)
            dst = current_folder / rel.parent / (planned_name or fallback)
            ok = _rename_inside(entry, src_now, dst)
            entry["sidecars"].append(
                {
                    "source": str(sidecar),
                    "target": str(dst),
                    "status": "renamed" if ok else "skipped",
                    "error": "" if ok else "kept in place",
                }
            )
        else:
            # Orphan subtitle outside the unit: move it into the unit folder.
            fallback = planned_name or _sidecar_target_name(sidecar, action.source, action.target)
            dst = current_folder / fallback
            sidecar_entry = {
                "source": str(sidecar),
                "target": str(dst),
                "status": "failed",
                "error": "",
            }
            if path_exists(dst):
                sidecar_entry["status"] = "skipped"
                sidecar_entry["error"] = "A file with that name already exists."
            else:
                try:
                    _move_file(sidecar, dst)
                    sidecar_entry["status"] = "moved"
                except OSError as exc:
                    sidecar_entry["error"] = _describe_os_error(exc)
            if sidecar_entry["status"] != "moved":
                warnings.append(f"Subtitle not moved: {sidecar.name} ({sidecar_entry['error']})")
            entry["sidecars"].append(sidecar_entry)
    if settings.set_folder_icon and icon_setter is not None:
        try:
            created = icon_setter(action)
            _record_icon_result(entry, created)
        except Exception as exc:  # noqa: BLE001 - icons must never block a move
            warnings.append(f"Folder icon could not be set: {exc}")
            _record_icon_error(entry, exc)
    entry["status"] = "moved"
    return entry, ActionOutcome(action, "moved")


def _apply_move(
    action: PlannedAction,
    *,
    root: Path,
    settings: Settings,
    icon_setter: IconSetter | None,
    created_folders: set[str] | None = None,
) -> tuple[dict, ActionOutcome]:
    entry = _new_entry(action, root)
    warnings: list[str] = entry["warnings"]

    # Folder-as-unit (Phase C): rename/move the whole folder, then rename the
    # video and its subtitles inside it. Unknown extras simply travel along.
    if getattr(action, "unit_folder", None) is not None:
        return _apply_unit(action, entry, root=root, settings=settings, icon_setter=icon_setter)

    # For episodes, show/season folders may already exist (merge). Create all needed.
    is_episode = (
        getattr(action.media, "kind", None) == MediaKind.EPISODE
        or getattr(action.media.parsed, "media_kind", None) == MediaKind.EPISODE
    )
    folders_to_create = [action.folder]
    show_folder = getattr(action, "show_folder", None)
    if show_folder is not None and show_folder != action.folder:
        folders_to_create.insert(0, show_folder)
    # Movies must never merge into a *foreign* existing folder — but two
    # qualities of the same movie planned in one batch share their canonical
    # folder (Phase C, C3): apply_plan records every folder it creates in
    # ``created_folders`` and passes it here, so the second move of the
    # batch merges into the folder the first move just created, while a
    # hand-made folder still refuses.
    if not is_episode and path_exists(action.folder):
        in_batch = str(action.folder) in created_folders
        try:
            same_parent = action.folder.resolve() == action.source.parent.resolve()
        except OSError:
            same_parent = False
        if not in_batch and not same_parent:
            entry["error"] = "The target folder already exists; nothing was moved."
            return entry, ActionOutcome(action, "failed", entry["error"])
        if path_exists(action.target):
            entry["error"] = "The target folder already exists; nothing was moved."
            return entry, ActionOutcome(action, "failed", entry["error"])
        entry["folder_created"] = False
    folder_created = False
    for folder in folders_to_create:
        if path_exists(folder):
            continue
        try:
            make_dirs(folder)
            folder_created = True
        except OSError as exc:
            entry["error"] = f"Could not create the folder: {_describe_os_error(exc)}"
            return entry, ActionOutcome(action, "failed", entry["error"])
    entry["folder_created"] = folder_created

    # Never overwrite: if the target file already exists, fail.
    if path_exists(action.target):
        entry["error"] = "A file with that name already exists; nothing was moved."
        return entry, ActionOutcome(action, "failed", entry["error"])

    try:
        _move_file(action.source, action.target)
    except FileExistsError:
        entry["error"] = "A file with that name already exists; nothing was moved."
        _remove_empty_folder(action.folder)
        return entry, ActionOutcome(action, "failed", entry["error"])
    except OSError as exc:
        entry["error"] = _describe_os_error(exc)
        _remove_empty_folder(action.folder)
        return entry, ActionOutcome(action, "failed", entry["error"])

    planned_names = list(getattr(action, "sidecar_target_names", []) or [])
    for index, sidecar in enumerate(action.sidecars):
        planned_name = planned_names[index] if index < len(planned_names) else ""
        sidecar_target_name = planned_name or _sidecar_target_name(
            sidecar, action.source, action.target
        )
        sidecar_target = action.folder / sidecar_target_name
        sidecar_entry = {
            "source": str(sidecar),
            "target": str(sidecar_target),
            "status": "failed",
            "error": "",
        }
        if path_exists(sidecar_target):
            sidecar_entry["status"] = "skipped"
            sidecar_entry["error"] = "A file with that name already exists."
            warnings.append(f"Subtitle not moved: {sidecar.name} ({sidecar_entry['error']})")
            entry["sidecars"].append(sidecar_entry)
            continue
        try:
            _move_file(sidecar, sidecar_target)
            sidecar_entry["status"] = "moved"
        except FileExistsError:
            sidecar_entry["status"] = "skipped"
            sidecar_entry["error"] = "A file with that name already exists."
        except OSError as exc:
            sidecar_entry["error"] = _describe_os_error(exc)
        if sidecar_entry["status"] != "moved":
            warnings.append(f"Subtitle not moved: {sidecar.name} ({sidecar_entry['error']})")
        entry["sidecars"].append(sidecar_entry)

    # Remove now-empty source folders (torrent containers), never the root.
    _remove_empty_parents(action.source, root)

    if settings.set_folder_icon and icon_setter is not None:
        try:
            created = icon_setter(action)
            _record_icon_result(entry, created)
        except Exception as exc:  # noqa: BLE001 - icons must never block a move
            warnings.append(f"Folder icon could not be set: {exc}")
            _record_icon_error(entry, exc)
        show_folder = getattr(action, "show_folder", None)
        show_match = getattr(action, "show_match", None)
        if show_folder is not None and show_match is not None and show_folder != action.folder:
            try:
                fake = PlannedAction(
                    media=action.media,
                    folder=show_folder,
                    target=show_folder / action.target.name,
                    folder_name=show_folder.name,
                    status=action.status,
                    match=show_match,
                )
                created = icon_setter(fake)
                _record_icon_result(entry, created)
            except Exception as exc:  # noqa: BLE001
                warnings.append(f"Folder icon could not be set: {exc}")
                _record_icon_error(entry, exc)

    entry["status"] = "moved"
    return entry, ActionOutcome(action, "moved")
