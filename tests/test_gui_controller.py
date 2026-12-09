"""GUI logic without a display: selection, cancellation, and apply scope."""

from __future__ import annotations

from pathlib import Path

import pytest

from cinefold.core.models import PlanStatus
from cinefold.core.settings import Settings
from cinefold.gui.controller import (
    APPROVED_REASON,
    ScanProgress,
    action_key,
    apply_selected,
    can_select,
    collect_selected,
    default_selection,
    scan_plan,
    selected_counts,
    toggle_selection,
    undo_last_run,
)
from conftest import FakeTmdb, make_movie, write_media

FRENZY = "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv"
BODY = "The.Body.2012.720p.BluRay.YIFY.mkv"


def frenzy_tmdb() -> FakeTmdb:
    return FakeTmdb(
        {
            "Frenzy": [make_movie(1, "Frenzy", 1972)],
            "The Body": [make_movie(2, "The Body", 2012)],
        },
        {1: "Alfred Hitchcock", 2: "A Director"},
    )


def test_scan_plan_reports_progress(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    write_media(folder, BODY)
    updates: list[ScanProgress] = []

    actions = scan_plan(folder, settings, frenzy_tmdb(), on_progress=updates.append)

    assert len(actions) == 2
    assert [(update.done, update.total) for update in updates] == [(0, 2), (1, 2), (2, 2)]
    assert updates[-1].percent == 1.0
    assert updates[-1].name == BODY


def test_scan_plan_stops_when_cancelled(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    write_media(folder, BODY)
    updates: list[ScanProgress] = []

    def cancelled() -> bool:
        return bool(updates) and updates[-1].done >= 1

    actions = scan_plan(
        folder,
        settings,
        frenzy_tmdb(),
        on_progress=updates.append,
        cancelled=cancelled,
    )

    assert len(actions) == 1
    assert updates[-1].done == 1


def test_scan_plan_never_writes_to_the_folder(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    before = sorted(path.name for path in folder.iterdir())

    scan_plan(folder, settings, frenzy_tmdb())

    assert sorted(path.name for path in folder.iterdir()) == before


def test_only_ready_rows_are_selected_by_default(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    write_media(folder, BODY)
    (folder / "Movies" / "Alfred Hitchcock- Frenzy 1972").mkdir(
        parents=True
    )  # Phase C (C4) separated root
    actions = scan_plan(folder, settings, frenzy_tmdb())

    selected = default_selection(actions)
    statuses = {action.source.name: action.status for action in actions}

    assert statuses[FRENZY] is PlanStatus.SKIP
    assert statuses[BODY] is PlanStatus.READY
    assert len(selected) == 1
    assert action_key(actions[1]) in selected


def test_review_rows_are_selectable_but_not_selected(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    tmdb = FakeTmdb({"Frenzy": [make_movie(9, "Something Else", 1990)]})
    action = scan_plan(folder, settings, tmdb)[0]

    assert action.status is PlanStatus.REVIEW
    assert can_select(action) is True
    assert action_key(action) not in default_selection([action])


def test_skip_and_error_rows_cannot_be_selected(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    error_action = scan_plan(folder, settings, FakeTmdb())[0]

    (folder / "Movies" / "Alfred Hitchcock- Frenzy 1972").mkdir(
        parents=True
    )  # Phase C (C4) separated root
    skip_action = scan_plan(folder, settings, frenzy_tmdb())[0]

    assert can_select(error_action) is False
    assert can_select(skip_action) is False
    selected: set[str] = set()
    assert toggle_selection(error_action, selected) is False
    assert selected == set()


def test_toggle_selection_adds_and_removes(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    action = scan_plan(folder, settings, frenzy_tmdb())[0]
    selected: set[str] = set()

    assert toggle_selection(action, selected) is True
    assert action_key(action) in selected
    assert toggle_selection(action, selected) is False
    assert selected == set()


def test_collect_selected_includes_only_ready_and_approved_review(
    tmp_path: Path, settings: Settings
) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    review = scan_plan(
        folder, settings, FakeTmdb({"Frenzy": [make_movie(9, "Something Else", 1990)]})
    )[0]
    key = action_key(review)

    assert collect_selected([review], {key}, set()) == []
    chosen = collect_selected([review], {key}, {key})

    assert len(chosen) == 1
    assert chosen[0].status is PlanStatus.READY
    assert chosen[0].reason == APPROVED_REASON
    assert review.status is PlanStatus.REVIEW


def test_selected_counts_separates_reviewed_rows(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    write_media(folder, BODY)
    (folder / "Movies" / "Alfred Hitchcock- Frenzy 1972").mkdir(
        parents=True
    )  # Phase C (C4) separated root
    actions = scan_plan(folder, settings, frenzy_tmdb())
    selected = {action_key(action) for action in actions if can_select(action)}

    assert selected_counts(actions, selected) == (1, 0)


def test_apply_selected_moves_only_chosen_rows(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    write_media(folder, BODY)
    (folder / "Movies" / "Alfred Hitchcock- Frenzy 1972").mkdir(
        parents=True
    )  # Phase C (C4) separated root
    actions = scan_plan(folder, settings, frenzy_tmdb())
    chosen = [action_key(action) for action in actions if action.source.name == BODY]
    log_dir = tmp_path / "runs"

    result = apply_selected(
        actions,
        set(chosen),
        set(),
        root=folder,
        settings=settings,
        log_dir=log_dir,
    )

    assert result.moved == 1
    assert (folder / FRENZY).exists()
    assert not (folder / BODY).exists()
    # Phase C (C3/C4): separated under Movies/ and renamed canonically.
    assert (
        folder / "Movies" / "A Director- The Body 2012" / "The Body (2012) [720p BluRay YIFY].mkv"
    ).exists()
    assert len(list(log_dir.glob("*.json"))) == 1


def test_apply_selected_with_nothing_chosen_touches_nothing(
    tmp_path: Path, settings: Settings
) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    actions = scan_plan(folder, settings, frenzy_tmdb())

    result = apply_selected(
        actions, set(), set(), root=folder, settings=settings, log_dir=tmp_path / "runs"
    )

    assert result.moved == 0
    assert (folder / FRENZY).exists()


def test_undo_last_run_restores_the_gui_run(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, BODY)
    actions = scan_plan(folder, settings, frenzy_tmdb())
    log_dir = tmp_path / "runs"
    apply_selected(
        actions,
        default_selection(actions),
        set(),
        root=folder,
        settings=settings,
        log_dir=log_dir,
    )

    result = undo_last_run(log_dir)

    assert result.restored == 1
    assert (folder / BODY).exists()
    assert not (folder / "A Director- The Body 2012").exists()


def test_scan_plan_rejects_a_missing_folder(tmp_path: Path, settings: Settings) -> None:
    from cinefold.core.errors import ScanError

    with pytest.raises(ScanError):
        scan_plan(tmp_path / "missing", settings, frenzy_tmdb())
