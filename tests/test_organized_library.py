"""Already organized libraries: icon-only actions, renames, and undo."""

from __future__ import annotations

from pathlib import Path

from cinefold.core.executor import apply_plan
from cinefold.core.library import scan_library
from cinefold.core.models import ActionType, PlanStatus, TmdbEpisode, TmdbSeason, TmdbShow
from cinefold.core.options import ActionOptions
from cinefold.core.planner import build_plan
from cinefold.core.settings import Settings
from cinefold.core.undo import undo_run
from cinefold.gui.controller import default_selection
from conftest import FakeTmdb, write_media

LOST_ID = 4607


def make_lost() -> TmdbShow:
    return TmdbShow(
        tmdb_id=LOST_ID,
        title="Lost",
        original_title="Lost",
        year=2004,
        poster_path="/lost.jpg",
        vote_average=8.0,
        countries=("US",),
        seasons=6,
    )


def make_fake() -> FakeTmdb:
    fake = FakeTmdb()
    fake.shows = {"lost": [make_lost()]}
    fake.seasons = {
        (LOST_ID, 1): TmdbSeason(
            season_number=1,
            poster_path="/lost_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Pilot"), TmdbEpisode(1, 2, "Tabula Rasa")],
        )
    }
    return fake


def settings_for_tests() -> Settings:
    return Settings(tmdb_api_key="test-key", language="en-US", actions=ActionOptions(rename=False))


def _organized_library(root: Path) -> tuple[Path, Path]:
    show = root / "Lost (2004)"
    season = show / "Season 1"
    season.mkdir(parents=True)
    write_media(season, "Lost.S01E01.mkv")
    write_media(season, "Lost.S01E02.mkv")
    return show, season


class RecordingIconSetter:
    """Write two placeholder icon files per folder and record the calls."""

    def __init__(self) -> None:
        self.folders: list[Path] = []

    def __call__(self, action) -> list[Path]:
        self.folders.append(action.folder)
        created = [action.folder / "cinefold.ico", action.folder / "desktop.ini"]
        for path in created:
            path.write_text("icon", encoding="utf-8")
        return created


def test_already_organized_library_plans_only_icons(tmp_path: Path) -> None:
    show, season = _organized_library(tmp_path)

    actions = build_plan(scan_library(tmp_path).files, settings_for_tests(), make_fake())

    moves = [action for action in actions if action.action_type is ActionType.MOVE]
    icons = [action for action in actions if action.action_type is ActionType.SET_ICON]
    assert moves and all(action.status is PlanStatus.SKIP for action in moves)
    assert all(action.status is PlanStatus.READY for action in icons)
    assert {action.source for action in icons} == {show, season}
    assert not [a for a in actions if a.action_type is ActionType.RENAME_FOLDER]


def test_icon_is_skipped_when_the_folder_already_has_one(tmp_path: Path) -> None:
    show, season = _organized_library(tmp_path)
    (show / "desktop.ini").write_text("mine", encoding="utf-8")

    actions = build_plan(scan_library(tmp_path).files, settings_for_tests(), make_fake())
    icons = {
        action.source: action for action in actions if action.action_type is ActionType.SET_ICON
    }

    assert icons[show].status is PlanStatus.SKIP
    assert "left untouched" in icons[show].reason
    assert icons[season].status is PlanStatus.READY


def test_apply_sets_icons_and_second_scan_proposes_nothing(tmp_path: Path) -> None:
    _organized_library(tmp_path)
    settings = settings_for_tests()
    fake = make_fake()
    actions = build_plan(scan_library(tmp_path).files, settings, fake)
    setter = RecordingIconSetter()

    result = apply_plan(
        actions, root=tmp_path, settings=settings, log_dir=tmp_path / "runs", icon_setter=setter
    )

    assert result.moved == 0
    assert result.icons == 2
    assert result.failed == 0
    assert {path.name for path in setter.folders} == {"Lost (2004)", "Season 1"}

    second = build_plan(scan_library(tmp_path).files, settings, make_fake())

    assert [action.status for action in second if action.status is not PlanStatus.SKIP] == []
    assert not default_selection(second)
    assert all(
        action.action_type is not ActionType.RENAME_FOLDER
        for action in second
        if action.status is PlanStatus.READY
    )


def test_undo_removes_only_the_icons_this_run_created(tmp_path: Path) -> None:
    show, season = _organized_library(tmp_path)
    settings = settings_for_tests()
    actions = build_plan(scan_library(tmp_path).files, settings, make_fake())
    # The user adds their own icon after the scan: undo must not delete it.
    (show / "my-own.ico").write_text("user icon", encoding="utf-8")
    result = apply_plan(
        actions,
        root=tmp_path,
        settings=settings,
        log_dir=tmp_path / "runs",
        icon_setter=RecordingIconSetter(),
    )

    undo_run(result.log_path)

    assert (show / "my-own.ico").exists()
    assert not (show / "cinefold.ico").exists()
    assert not (show / "desktop.ini").exists()
    assert not (season / "cinefold.ico").exists()
    assert not (season / "desktop.ini").exists()


def test_folder_rename_is_proposed_for_review_only(tmp_path: Path) -> None:
    folder = tmp_path / "The Office" / "Season 1"
    folder.mkdir(parents=True)
    write_media(folder, "The.Office.S01E01.mkv")
    fake = FakeTmdb()
    fake.shows = {"the office": [TmdbShow(2996, "The Office", "The Office", 2001, "/uk.jpg")]}
    fake.seasons = {(2996, 1): TmdbSeason(1, "/uk_s1.jpg", [TmdbEpisode(1, 1, "Downsize")])}

    actions = build_plan(scan_library(tmp_path).files, settings_for_tests(), fake)
    renames = [action for action in actions if action.action_type is ActionType.RENAME_FOLDER]

    assert len(renames) == 1
    assert renames[0].status is PlanStatus.REVIEW
    assert renames[0].target == tmp_path / "The Office (2001)"
    assert not default_selection(actions) & {str(renames[0].source)}
