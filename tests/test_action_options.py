"""The action switches: presets, persistence, and what the planner skips."""

from __future__ import annotations

import json
from pathlib import Path

from cinefold.core.library import scan_library
from cinefold.core.models import (
    ActionType,
    MediaFile,
    PlanStatus,
    TmdbEpisode,
    TmdbSeason,
    TmdbShow,
)
from cinefold.core.naming import parse_filename
from cinefold.core.options import ActionOptions, OptionsPreset
from cinefold.core.planner import build_plan
from cinefold.core.settings import Settings
from conftest import FakeTmdb, make_movie, write_media

LOST_ID = 4607


def _fake_lost() -> FakeTmdb:
    fake = FakeTmdb()
    fake.shows = {"lost": [TmdbShow(LOST_ID, "Lost", "Lost", 2004, "/lost.jpg")]}
    fake.seasons = {
        (LOST_ID, 1): TmdbSeason(
            season_number=1,
            poster_path="/lost_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Pilot"), TmdbEpisode(1, 2, "Tabula Rasa")],
        )
    }
    return fake


def _flat_episode(tmp_path: Path) -> Path:
    root = tmp_path / "shows"
    root.mkdir()
    write_media(root, "Lost.S01E01.1080p.WEB-DL.mkv")
    return root


def _movie_plan(tmp_path: Path, options: ActionOptions):
    movies = tmp_path / "movies"
    movies.mkdir()
    path = write_media(movies, "Frenzy.1972.mkv")
    media = [MediaFile(path=path, parsed=parse_filename(path.name), library_root=movies)]
    fake = FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"})
    return build_plan(media, Settings(tmdb_api_key="k", actions=options), fake)


def test_defaults_are_all_on() -> None:
    options = ActionOptions()
    assert options.to_dict() == {
        "move": True,
        "rename": True,
        "icons": True,
        "subtitles": True,
        "quality_tag": True,
        "separate_library": True,
        "info_page": False,
        "reorganize_existing": False,
    }
    assert options.preset() is OptionsPreset.EVERYTHING


def test_presets_turn_the_expected_switches_on() -> None:
    icons = ActionOptions.for_preset("icons")
    assert (icons.move, icons.rename, icons.icons) == (False, False, True)
    assert (icons.subtitles, icons.quality_tag) == (False, False)

    rename = ActionOptions.for_preset("rename")
    assert (rename.move, rename.rename, rename.icons) == (False, True, False)
    assert rename.subtitles and rename.quality_tag

    move = ActionOptions.for_preset("move")
    assert (move.move, move.rename, move.icons) == (True, False, False)


def test_preset_detection_and_custom() -> None:
    assert ActionOptions(icons=False, move=False).preset() is OptionsPreset.CUSTOM
    assert ActionOptions.for_preset("rename").preset() is OptionsPreset.RENAME_ONLY
    assert ActionOptions().with_switch("notification", False) == ActionOptions()


def test_from_mapping_ignores_unknown_and_non_bool_values() -> None:
    options = ActionOptions.from_mapping({"move": False, "icons": "yes", "nope": True})
    assert options.move is False
    assert options.icons is True


def test_settings_roundtrip_persists_the_switches(tmp_path: Path) -> None:
    original = Settings(
        tmdb_api_key="key-123456789",
        actions=ActionOptions(icons=False, quality_tag=False),
    )
    path = original.save(tmp_path / "config.json")
    data = json.loads(path.read_text(encoding="utf-8"))

    assert data["actions"]["icons"] is False
    assert data["actions"]["quality_tag"] is False
    assert Settings.load(path) == original


def test_legacy_flat_switches_still_load(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text(
        json.dumps({"set_folder_icon": False, "rename_episode_files": False}),
        encoding="utf-8",
    )

    settings = Settings.load(path)

    assert settings.set_folder_icon is False
    assert settings.actions.rename is False


def test_move_off_does_not_plan_a_movie_move(tmp_path: Path) -> None:
    actions = _movie_plan(tmp_path, ActionOptions(move=False))

    assert len(actions) == 1
    assert actions[0].action_type is ActionType.MOVE
    assert actions[0].status is PlanStatus.SKIP
    assert "turned off" in actions[0].reason
    assert actions[0].target == actions[0].source


def test_icons_off_plans_no_icon_rows(tmp_path: Path) -> None:
    root = tmp_path / "Lost (2004)" / "Season 1"
    root.mkdir(parents=True)
    write_media(root, "Lost.S01E01.mkv")

    actions = build_plan(
        scan_library(tmp_path).files,
        Settings(tmdb_api_key="k", actions=ActionOptions(icons=False, rename=False)),
        _fake_lost(),
    )

    assert not [a for a in actions if a.action_type is ActionType.SET_ICON]


def test_only_icons_preset_plans_icons_and_no_ready_moves(tmp_path: Path) -> None:
    root = tmp_path / "Lost (2004)" / "Season 1"
    root.mkdir(parents=True)
    write_media(root, "Lost.S01E01.mkv")

    actions = build_plan(
        scan_library(tmp_path).files,
        Settings(tmdb_api_key="k", actions=ActionOptions.for_preset("icons")),
        _fake_lost(),
    )

    ready = [action for action in actions if action.status is PlanStatus.READY]
    assert ready
    assert all(action.action_type is ActionType.SET_ICON for action in ready)
    assert not [
        action
        for action in actions
        if action.action_type is ActionType.RENAME_FOLDER and action.status is PlanStatus.READY
    ]


def test_only_rename_renames_in_place(tmp_path: Path) -> None:
    root = _flat_episode(tmp_path)

    actions = build_plan(
        scan_library(root).files,
        Settings(tmdb_api_key="k", actions=ActionOptions.for_preset("rename")),
        _fake_lost(),
    )

    moves = [action for action in actions if action.action_type is ActionType.MOVE]
    assert len(moves) == 1
    assert moves[0].status is PlanStatus.READY
    assert moves[0].folder == root
    # Phase C (C3): the quality tag now carries resolution, source and codec
    # hints the name provides (``1080p WEB-DL`` here).
    assert moves[0].target == root / "Lost - S01E01 - Pilot [1080p WEB-DL].mkv"


def test_quality_tag_can_be_switched_off(tmp_path: Path) -> None:
    root = _flat_episode(tmp_path)

    actions = build_plan(
        scan_library(root).files,
        Settings(
            tmdb_api_key="k",
            actions=ActionOptions(rename=True, quality_tag=False),
        ),
        _fake_lost(),
    )

    moves = [action for action in actions if action.action_type is ActionType.MOVE]
    assert moves[0].target.name == "Lost - S01E01 - Pilot.mkv"


def test_subtitles_off_leaves_sidecars_behind(tmp_path: Path) -> None:
    root = _flat_episode(tmp_path)
    write_media(root, "Lost.S01E01.1080p.WEB-DL.srt")

    with_subtitles = build_plan(
        scan_library(root).files,
        Settings(tmdb_api_key="k", actions=ActionOptions(rename=False)),
        _fake_lost(),
    )
    without = build_plan(
        scan_library(root).files,
        Settings(tmdb_api_key="k", actions=ActionOptions(rename=False, subtitles=False)),
        _fake_lost(),
    )

    assert with_subtitles[0].sidecars
    assert without[0].sidecars == []
