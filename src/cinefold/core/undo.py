"""Undo an apply run from its JSON log.

Undo is defensive: it never overwrites a file that reappeared at the original
path, never deletes a folder that still holds something, and marks every entry
it touches so running it twice is harmless.
"""

from __future__ import annotations

import os
import shutil
import stat
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from cinefold.core.errors import CineFoldError
from cinefold.core.paths import fs_path, path_exists
from cinefold.core.runlog import read_log, runs_dir, write_json


class UndoError(CineFoldError):
    """Undo could not run (missing log, nothing to undo)."""


@dataclass
class UndoOutcome:
    """Result of restoring one file."""

    source: str
    status: str
    message: str = ""


@dataclass
class UndoResult:
    """Summary of an undo run."""

    run_id: str
    log_path: Path
    outcomes: list[UndoOutcome] = field(default_factory=list)

    @property
    def restored(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "restored")

    @property
    def failed(self) -> int:
        return sum(1 for outcome in self.outcomes if outcome.status == "failed")


def list_runs(log_dir: Path | None = None) -> list[dict[str, Any]]:
    """Return run logs, newest first, with a short summary each."""
    folder = Path(log_dir) if log_dir is not None else runs_dir()
    if not folder.is_dir():
        return []
    runs: list[dict[str, Any]] = []
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            data = read_log(path)
        except (OSError, ValueError):
            continue
        entries = data.get("entries") or []
        runs.append(
            {
                "run_id": data.get("run_id") or path.stem,
                "path": path,
                "started_at": data.get("started_at", ""),
                "moved": sum(1 for entry in entries if entry.get("status") == "moved"),
                "undone_at": data.get("undone_at"),
            }
        )
    return runs


def last_undoable_run(log_dir: Path | None = None) -> Path:
    """Return the newest run log that has not been undone yet."""
    folder = Path(log_dir) if log_dir is not None else runs_dir()
    for path in sorted(folder.glob("*.json"), reverse=True):
        try:
            data = read_log(path)
        except (OSError, ValueError):
            continue
        if not data.get("undone_at"):
            return path
    raise UndoError("There is no run to undo.")


def _clear_readonly(path: Path) -> None:
    try:
        os.chmod(fs_path(path), stat.S_IWRITE | stat.S_IREAD)
    except OSError:
        return
    from cinefold.core.paths import clear_file_attributes

    clear_file_attributes(path)


def _remove_file(path: Path) -> None:
    if not path_exists(path):
        return
    _clear_readonly(path)
    from cinefold.core.paths import clear_file_attributes

    clear_file_attributes(path)
    try:
        os.unlink(fs_path(path))
    except OSError:
        return


def _remove_folder_if_empty(folder: Path) -> None:
    if not path_exists(folder):
        return
    try:
        if os.listdir(fs_path(folder)):
            return
    except OSError:
        return
    _clear_readonly(folder)
    from cinefold.core.paths import clear_file_attributes

    clear_file_attributes(folder)
    try:
        os.rmdir(fs_path(folder))
    except OSError:
        return


def _restore_entry(entry: dict[str, Any], outcomes: list[UndoOutcome]) -> None:
    source = Path(entry["source"])
    target = Path(entry["target"])
    folder = Path(entry["folder"])
    status = entry.get("status")
    entry["undone"] = True
    entry["undone_at"] = datetime.now().isoformat(timespec="seconds")

    if status == "renamed":
        if not path_exists(target):
            entry["undone_status"] = "skipped"
            outcomes.append(UndoOutcome(str(source), "skipped", "The renamed folder is gone."))
        elif path_exists(source):
            entry["undone_status"] = "skipped"
            outcomes.append(
                UndoOutcome(str(source), "skipped", "A folder already exists at the old path.")
            )
        else:
            try:
                shutil.move(fs_path(target), fs_path(source))
            except OSError as exc:
                entry["undone_status"] = "failed"
                outcomes.append(UndoOutcome(str(source), "failed", str(exc)))
            else:
                entry["undone_status"] = "restored"
                outcomes.append(UndoOutcome(str(source), "restored"))
        return

    if status == "iconed":
        entry["undone_status"] = "icon-removed"
        for icon_file in entry.get("icon_files") or []:
            _remove_file(Path(icon_file))
        return

    if status == "infoed":
        entry["undone_status"] = "info-removed"
        for info_file in entry.get("info_files") or []:
            _remove_file(Path(info_file))
        return

    if status != "moved":
        entry["undone_status"] = "skipped"
        return
    # Folder-as-unit entries: first undo the renames made inside the folder,
    # then move the whole folder back, then bring in any moved-in orphans.
    if entry.get("unit_folder"):
        for rename in reversed(entry.get("renames") or []):
            if rename.get("status") != "renamed":
                continue
            ren_target = Path(rename["target"])
            ren_source = Path(rename["source"])
            if not path_exists(ren_target) or path_exists(ren_source):
                continue
            try:
                from cinefold.core.paths import make_dirs as _make_dirs

                _make_dirs(ren_source.parent)
                shutil.move(fs_path(ren_target), fs_path(ren_source))
            except OSError as exc:
                outcomes.append(UndoOutcome(str(ren_source), "failed", str(exc)))
        restored = True
        if folder != source.parent:
            if not path_exists(folder) or path_exists(source.parent):
                restored = False
            else:
                try:
                    shutil.move(fs_path(folder), fs_path(source.parent))
                except OSError as exc:
                    restored = False
                    outcomes.append(UndoOutcome(str(source.parent), "failed", str(exc)))
        entry["undone_status"] = "restored" if restored else "skipped"
        outcomes.append(UndoOutcome(str(source), "restored" if restored else "skipped"))
        for sidecar in reversed(entry.get("sidecars") or []):
            if sidecar.get("status") != "moved":
                continue
            sidecar_source = Path(sidecar["source"])
            sidecar_target = Path(sidecar["target"])
            if not path_exists(sidecar_target) or path_exists(sidecar_source):
                continue
            try:
                from cinefold.core.paths import make_dirs as _make_dirs

                _make_dirs(sidecar_source.parent)
                shutil.move(fs_path(sidecar_target), fs_path(sidecar_source))
            except OSError as exc:
                outcomes.append(UndoOutcome(str(sidecar_source), "failed", str(exc)))
        for icon_file in entry.get("icon_files") or []:
            _remove_file(Path(icon_file))
        return
    if not path_exists(target):
        entry["undone_status"] = "skipped"
        outcomes.append(
            UndoOutcome(str(source), "skipped", "The file is no longer in the target folder.")
        )
    elif path_exists(source):
        entry["undone_status"] = "skipped"
        outcomes.append(
            UndoOutcome(str(source), "skipped", "A file already exists at the original path.")
        )
    else:
        try:
            from cinefold.core.paths import make_dirs as _make_dirs

            _make_dirs(source.parent)
            shutil.move(fs_path(target), fs_path(source))
        except OSError as exc:
            entry["undone_status"] = "failed"
            outcomes.append(UndoOutcome(str(source), "failed", str(exc)))
        else:
            entry["undone_status"] = "restored"
            outcomes.append(UndoOutcome(str(source), "restored"))

    for sidecar in reversed(entry.get("sidecars") or []):
        if sidecar.get("status") != "moved":
            continue
        sidecar_source = Path(sidecar["source"])
        sidecar_target = Path(sidecar["target"])
        if not path_exists(sidecar_target) or path_exists(sidecar_source):
            continue
        try:
            from cinefold.core.paths import make_dirs as _make_dirs

            _make_dirs(sidecar_source.parent)
            shutil.move(fs_path(sidecar_target), fs_path(sidecar_source))
        except OSError as exc:
            outcomes.append(UndoOutcome(str(sidecar_source), "failed", str(exc)))

    # Remove only the icon files this exact run created. A desktop.ini or .ico
    # that existed before (or was created by the user later) must survive undo.
    for icon_file in entry.get("icon_files") or []:
        _remove_file(Path(icon_file))
    if entry.get("folder_created"):
        _remove_folder_if_empty(folder)
        root_text = entry.get("root")
        root_path = Path(root_text) if root_text else None
        parent = folder.parent
        if root_path is None or parent != root_path:
            _remove_folder_if_empty(parent)


def undo_run(log_path: Path) -> UndoResult:
    """Restore every file moved by the run stored in *log_path*."""
    log_path = Path(log_path)
    try:
        data = read_log(log_path)
    except OSError as exc:
        raise UndoError(f"Cannot read run log: {log_path}") from exc
    except ValueError as exc:
        raise UndoError(f"Run log is not valid: {log_path}") from exc

    entries = data.get("entries") or []
    changed_statuses = {"moved", "renamed", "iconed", "infoed"}
    moved_entries = [entry for entry in entries if entry.get("status") in changed_statuses]
    already_undone = all(entry.get("undone") for entry in moved_entries)
    if not moved_entries:
        raise UndoError("That run did not change any files.")
    if already_undone:
        raise UndoError("That run has already been undone.")

    result = UndoResult(run_id=data.get("run_id", log_path.stem), log_path=log_path)
    for entry in reversed(entries):
        if entry.get("undone"):
            continue
        _restore_entry(entry, result.outcomes)
        write_json(log_path, data)

    data["undone_at"] = datetime.now().isoformat(timespec="seconds")
    write_json(log_path, data)
    return result


def undo_last(log_dir: Path | None = None) -> UndoResult:
    """Undo the newest run that has not been undone."""
    return undo_run(last_undoable_run(log_dir))
