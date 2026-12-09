"""Show grouping: one TMDb show per group, hints split shows, groups re-plan."""

from __future__ import annotations

from pathlib import Path

import pytest

from cinefold.core.library import scan_library
from cinefold.core.matching import apply_show_match_to_group
from cinefold.core.models import PlanStatus, TmdbEpisode, TmdbSeason, TmdbShow
from cinefold.core.options import ActionOptions
from cinefold.core.planner import build_plan
from cinefold.core.settings import Settings
from cinefold.core.shows import find_group, group_actions
from conftest import FakeTmdb, write_media

US_ID = 2316
UK_ID = 2996


def make_shows() -> tuple[TmdbShow, TmdbShow]:
    us = TmdbShow(
        tmdb_id=US_ID,
        title="The Office",
        original_title="The Office",
        year=2005,
        poster_path="/us.jpg",
        vote_average=8.0,
        countries=("US",),
        seasons=9,
    )
    uk = TmdbShow(
        tmdb_id=UK_ID,
        title="The Office",
        original_title="The Office",
        year=2001,
        poster_path="/uk.jpg",
        vote_average=8.2,
        countries=("GB",),
        seasons=2,
    )
    return us, uk


def make_fake() -> FakeTmdb:
    us, uk = make_shows()
    fake = FakeTmdb()
    fake.shows = {"the office": [us, uk]}
    fake.seasons = {
        (US_ID, 1): TmdbSeason(
            season_number=1,
            poster_path="/us_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Pilot"), TmdbEpisode(1, 2, "Diversity Day")],
        ),
        (UK_ID, 1): TmdbSeason(
            season_number=1,
            poster_path="/uk_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Downsize"), TmdbEpisode(1, 2, "Work Experience")],
        ),
    }
    return fake


def settings_for_tests() -> Settings:
    # Keep file names untouched so "already organized" cases stay zero-move.
    return Settings(tmdb_api_key="test-key", language="en-US", actions=ActionOptions(rename=False))


def _country_hint_library(root: Path, names: list[str]) -> None:
    for name in names:
        write_media(root, name)


def test_folder_year_hint_keeps_us_and_uk_apart(tmp_path: Path) -> None:
    for name in ("The Office (2005)", "The Office (2001)"):
        folder = tmp_path / name / "Season 1"
        folder.mkdir(parents=True)
        write_media(folder, "The.Office.S01E01.mkv")

    report = scan_library(tmp_path)
    actions = build_plan(report.files, settings_for_tests(), make_fake())
    groups = group_actions(actions)

    assert [group.label for group in groups] == ["The Office (2001)", "The Office (2005)"]
    ids = {
        group.identity.year: {action.show_match.movie.tmdb_id for action in group.actions}
        for group in groups
    }
    assert ids == {2001: {UK_ID}, 2005: {US_ID}}


@pytest.mark.parametrize("order", [("UK", "US"), ("US", "UK")])
def test_country_hint_splits_a_flat_folder(tmp_path: Path, order: tuple[str, str]) -> None:
    names = [f"The.Office.{hint}.S01E01.mkv" for hint in order]
    _country_hint_library(tmp_path, names)

    actions = build_plan(scan_library(tmp_path).files, settings_for_tests(), make_fake())
    groups = {group.label: group for group in group_actions(actions)}

    assert set(groups) == {"The Office (UK)", "The Office (US)"}
    uk = groups["The Office (UK)"].actions[0]
    us = groups["The Office (US)"].actions[0]
    assert uk.show_match.movie.tmdb_id == UK_ID
    assert us.show_match.movie.tmdb_id == US_ID
    # Each group lands in its own show folder, regardless of file order.
    # Phase C (C4): loose episodes are separated under the TV Shows root.
    assert uk.folder == tmp_path / "TV Shows" / "The Office (2001)" / "Season 01"
    assert us.folder == tmp_path / "TV Shows" / "The Office (2005)" / "Season 01"


def test_same_title_without_hints_is_ambiguous_and_reviewed(tmp_path: Path) -> None:
    write_media(tmp_path, "The.Office.S01E01.mkv")
    write_media(tmp_path, "The.Office.S01E02.mkv")

    actions = build_plan(scan_library(tmp_path).files, settings_for_tests(), make_fake())
    groups = group_actions(actions)

    assert len(groups) == 1
    assert groups[0].episode_count == 2
    assert all(action.status is PlanStatus.REVIEW for action in actions)
    assert {candidate["tmdb_id"] for candidate in actions[0].candidates} == {US_ID, UK_ID}
    assert "Change match" in actions[0].reason


def test_group_match_replans_every_episode(tmp_path: Path) -> None:
    write_media(tmp_path, "The.Office.S01E01.mkv")
    write_media(tmp_path, "The.Office.S01E02.mkv")
    settings = settings_for_tests()
    fake = make_fake()
    actions = build_plan(scan_library(tmp_path).files, settings, fake)
    group = group_actions(actions)[0]

    uk = make_shows()[1]
    replanned = apply_show_match_to_group(group.actions, settings, fake, uk)

    assert len(replanned) == 2
    assert {action.folder.name for action in replanned} == {"Season 01"}
    assert {action.folder.parent.name for action in replanned} == {"The Office (2001)"}
    assert {action.show_match.movie.tmdb_id for action in replanned} == {UK_ID}
    assert all(action.status is PlanStatus.READY for action in replanned)
    assert all(action.manual for action in replanned)
    assert {action.folder.parent.name for action in replanned} == {"The Office (2001)"}


def test_find_group_accepts_label_key_and_file_name(tmp_path: Path) -> None:
    _country_hint_library(tmp_path, ["The.Office.UK.S01E01.mkv", "The.Office.US.S01E01.mkv"])
    actions = build_plan(scan_library(tmp_path).files, settings_for_tests(), make_fake())
    groups = group_actions(actions)

    by_label = find_group(groups, "The Office (UK)")
    by_file = find_group(groups, "The.Office.US.S01E01.mkv")
    by_key = find_group(groups, groups[0].key)
    ambiguous_title = find_group(groups, "The Office")
    missing = find_group(groups, "Frasier")

    assert by_label is not None and by_label.label == "The Office (UK)"
    assert by_file is not None and by_file.label == "The Office (US)"
    assert by_key is not None and by_key.key == groups[0].key
    assert ambiguous_title is None
    assert missing is None
