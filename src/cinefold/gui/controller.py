"""The logic behind the GUI, kept free of Tk so it can be tested.

Every function here is read-only until :func:`apply_selected` is called, and
that only receives actions the user selected and (for flagged matches)
approved explicitly.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from pathlib import Path

from cinefold.core.executor import ApplyResult, IconSetter, apply_plan
from cinefold.core.library import (
    DEFAULT_MAX_DEPTH,
    DEFAULT_MAX_FILES,
    ScanResult,
    scan_library,
)
from cinefold.core.models import PlannedAction, PlanStatus
from cinefold.core.planner import CancelCheck, TmdbLookup, build_plan
from cinefold.core.settings import Settings
from cinefold.core.undo import UndoResult, undo_last

#: Reason recorded on a flagged match the user approved in the GUI.
APPROVED_REASON = "Approved in the GUI."


@dataclass(frozen=True)
class ScanProgress:
    """One progress update while scanning and planning."""

    done: int
    total: int
    name: str

    @property
    def percent(self) -> float:
        """Return the fraction done (0..1), safe when nothing was found."""
        if self.total <= 0:
            return 0.0
        return min(1.0, self.done / self.total)


def action_key(action: PlannedAction) -> str:
    """Return the stable key the table uses to remember a row.

    The kind is part of the key because an icon item and a rename item can
    point at the same folder.
    """
    return f"{action.action_type.value}:{action.source}"


def scan_plan_report(
    root: Path,
    settings: Settings,
    tmdb: TmdbLookup,
    *,
    recursive: bool | None = None,
    max_depth: int = DEFAULT_MAX_DEPTH,
    max_files: int = DEFAULT_MAX_FILES,
    on_progress: Callable[[ScanProgress], None] | None = None,
    cancelled: CancelCheck | None = None,
) -> tuple[list[PlannedAction], ScanResult]:
    """Scan *root*, return the plan and the scan report (mode, warnings).

    Scanning and planning only read the folder and the TMDb cache. The result
    is partial when ``cancelled`` returns True, which the GUI discards.
    """

    def report(done: int, total: int, name: str) -> None:
        if on_progress is not None:
            on_progress(ScanProgress(done=done, total=total, name=name))

    result = scan_library(Path(root), recursive=recursive, max_depth=max_depth, max_files=max_files)
    report(0, len(result.files), "")
    actions = build_plan(
        result.files,
        settings,
        tmdb,
        on_progress=report,
        cancelled=cancelled,
    )
    return actions, result


def scan_plan(
    root: Path,
    settings: Settings,
    tmdb: TmdbLookup,
    *,
    recursive: bool | None = None,
    on_progress: Callable[[ScanProgress], None] | None = None,
    cancelled: CancelCheck | None = None,
) -> list[PlannedAction]:
    """Scan *root* and plan every file without writing anything."""
    actions, _report = scan_plan_report(
        root,
        settings,
        tmdb,
        recursive=recursive,
        on_progress=on_progress,
        cancelled=cancelled,
    )
    return actions


def default_selection(actions: Iterable[PlannedAction]) -> set[str]:
    """Return the rows selected after a scan.

    Only ``READY`` rows are pre-selected. Rows flagged for review stay
    unchecked so they can never be applied by accident, and skipped or failed
    rows cannot be selected at all.
    """
    return {action_key(action) for action in actions if action.status == PlanStatus.READY}


def can_select(action: PlannedAction) -> bool:
    """Return True for rows the user may tick (ready or flagged)."""
    return action.status in (PlanStatus.READY, PlanStatus.REVIEW)


def toggle_selection(action: PlannedAction, selected: set[str]) -> bool:
    """Toggle *action* in *selected* and return the new selection state."""
    if not can_select(action):
        return False
    key = action_key(action)
    if key in selected:
        selected.discard(key)
        return False
    selected.add(key)
    return True


def selected_counts(actions: Iterable[PlannedAction], selected: set[str]) -> tuple[int, int]:
    """Return ``(total, reviewed)`` for the rows that would be applied."""
    actions = list(actions)
    total = 0
    reviewed = 0
    for action in actions:
        if action_key(action) not in selected:
            continue
        if action.status == PlanStatus.READY:
            total += 1
        elif action.status == PlanStatus.REVIEW:
            total += 1
            reviewed += 1
    return total, reviewed


def collect_selected(
    actions: Iterable[PlannedAction],
    selected: set[str],
    approved: set[str],
) -> list[PlannedAction]:
    """Return the actions to apply, approving flagged matches explicitly.

    A ``REVIEW`` row is included only when it is both selected and present in
    ``approved``; its copy is marked ``READY`` so the executor accepts it.
    """
    chosen: list[PlannedAction] = []
    for action in actions:
        key = action_key(action)
        if key not in selected:
            continue
        if action.status == PlanStatus.READY:
            chosen.append(action)
        elif action.status == PlanStatus.REVIEW and key in approved:
            chosen.append(replace(action, status=PlanStatus.READY, reason=APPROVED_REASON))
    return chosen


def apply_selected(
    actions: Iterable[PlannedAction],
    selected: set[str],
    approved: set[str],
    *,
    root: Path,
    settings: Settings,
    log_dir: Path | None = None,
    icon_setter: IconSetter | None = None,
) -> ApplyResult:
    """Apply exactly the selected (and approved) actions and log the run."""
    chosen = collect_selected(actions, selected, approved)
    return apply_plan(
        chosen,
        root=Path(root),
        settings=settings,
        log_dir=log_dir,
        icon_setter=icon_setter,
    )


def undo_last_run(log_dir: Path | None = None) -> UndoResult:
    """Undo the newest run that has not been undone yet."""
    return undo_last(log_dir)
