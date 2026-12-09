"""Phase B: confidence tiers, stricter hints, runtime, and alternatives.

Every test uses fake TMDb records and a monkeypatched duration probe, so no
test touches the network or opens a real video file.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from cinefold.core.library import scan_library
from cinefold.core.matching import apply_show_match_to_group
from cinefold.core.models import (
    ActionType,
    MatchTier,
    MediaFile,
    PlanStatus,
    TmdbEpisode,
    TmdbSeason,
    TmdbShow,
)
from cinefold.core.naming import parse_filename
from cinefold.core.planner import _tier_for, build_plan, plan_file
from cinefold.core.settings import Settings
from conftest import FakeTmdb, make_movie, write_media

FRENZY_1972 = replace(make_movie(1, "Frenzy", 1972), runtime=116)
FRENZY_2019 = replace(make_movie(2, "Frenzy", 2019), runtime=97)


def media(path: Path) -> MediaFile:
    return MediaFile(path=path, parsed=parse_filename(path.name))


def two_frenzies() -> FakeTmdb:
    return FakeTmdb({"Frenzy": [FRENZY_1972, FRENZY_2019]})


@pytest.fixture
def duration(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch):
    """Set the duration the planner sees for every file."""
    value = getattr(request, "param", 95)
    if value is not None:
        monkeypatch.setattr("cinefold.core.media_probe.probe_duration_minutes", lambda _path: value)
    else:
        monkeypatch.setattr("cinefold.core.media_probe.probe_duration_minutes", lambda _path: None)
    return value


# ---------------------------------------------------------------------------
# Year hints
# ---------------------------------------------------------------------------


def test_year_in_filename_picks_the_remake(tmp_path: Path, settings: Settings) -> None:
    settings.folder_template = "{title} ({year})"
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.2019.1080p.mkv")
    action = plan_file(media(video), settings, two_frenzies())
    assert action.match is not None
    assert action.match.movie.tmdb_id == 2
    assert action.match.movie.year == 2019
    assert action.tier is MatchTier.MEDIUM
    assert action.status is PlanStatus.READY
    assert any("films named 'Frenzy'" in warning for warning in action.warnings)


def test_year_in_parentheses_is_read(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.(2019).mkv")
    action = plan_file(media(video), settings, two_frenzies())
    assert action.match is not None
    assert action.match.movie.year == 2019


def test_year_in_folder_name_picks_the_remake(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "library"
    movie_folder = root / "Frenzy (2019)"
    movie_folder.mkdir(parents=True)
    write_media(movie_folder, "Frenzy.mkv")
    files = scan_library(root).files
    assert files[0].library_root == root
    action = plan_file(files[0], settings, two_frenzies())
    assert action.match is not None
    assert action.match.movie.year == 2019


# ---------------------------------------------------------------------------
# Runtime disambiguation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("duration", [95], indirect=True)
def test_no_year_resolved_by_runtime(tmp_path: Path, settings: Settings, duration) -> None:
    settings.folder_template = "{title} ({year})"
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.mkv")
    action = plan_file(media(video), settings, two_frenzies())
    assert action.match is not None
    assert action.match.movie.year == 2019
    assert action.tier is MatchTier.MEDIUM
    assert any("runtime matches" in warning for warning in action.warnings)


@pytest.mark.parametrize("duration", [96], indirect=True)
def test_runtime_near_tie_stays_for_review(tmp_path: Path, settings: Settings, duration) -> None:
    close = [
        replace(make_movie(1, "Frenzy", 1972), runtime=95),
        replace(make_movie(2, "Frenzy", 2019), runtime=97),
    ]
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.mkv")
    action = plan_file(media(video), settings, FakeTmdb({"Frenzy": close}))
    assert action.status is PlanStatus.REVIEW
    assert action.tier is MatchTier.LOW


@pytest.mark.parametrize("duration", [None], indirect=True)
def test_no_runtime_data_falls_back_to_review(tmp_path: Path, settings: Settings, duration) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.mkv")
    action = plan_file(media(video), settings, two_frenzies())
    assert action.status is PlanStatus.REVIEW
    assert action.tier is MatchTier.LOW


@pytest.mark.parametrize("duration", [95], indirect=True)
def test_runtime_disagreement_is_surfaced(tmp_path: Path, settings: Settings, duration) -> None:
    settings.folder_template = "{title} ({year})"
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.mkv")
    mismatched = replace(make_movie(2, "Frenzy", 2019), runtime=150)
    action = plan_file(media(video), settings, FakeTmdb({"Frenzy": [mismatched]}))
    assert any("runs 95 minutes" in warning for warning in action.warnings), (
        action.warnings,
        action.reason,
    )
    assert action.tier is MatchTier.MEDIUM


# ---------------------------------------------------------------------------
# Original / alternative titles and country hints
# ---------------------------------------------------------------------------


def test_original_title_scores_a_foreign_name(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Angst.2019.mkv")
    movie = replace(
        make_movie(3, "Frenzy", 2019, original_title="Angst"),
        runtime=97,
    )
    action = plan_file(media(video), settings, FakeTmdb({"Angst": [movie]}))
    assert action.match is not None
    assert action.match.movie.tmdb_id == 3


def test_country_hint_breaks_a_same_year_tie(tmp_path: Path, settings: Settings) -> None:
    us = replace(make_movie(4, "Frenzy", 2019), countries=("US",), runtime=97)
    gb = replace(make_movie(5, "Frenzy", 2019), countries=("GB",), runtime=97)
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.2019.UK.mkv")
    action = plan_file(media(video), settings, FakeTmdb({"Frenzy": [us, gb]}))
    assert action.match is not None
    assert action.match.movie.tmdb_id == 5


# ---------------------------------------------------------------------------
# Tier thresholds
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("strictness", "score", "warnings", "expected"),
    [
        ("cautious", 0.90, [], MatchTier.HIGH),
        ("cautious", 0.90, ["note"], MatchTier.MEDIUM),
        ("cautious", 0.80, [], MatchTier.LOW),
        ("balanced", 0.80, [], MatchTier.HIGH),
        ("balanced", 0.70, [], MatchTier.MEDIUM),
        ("balanced", 0.50, [], MatchTier.LOW),
        ("fast", 0.70, [], MatchTier.HIGH),
        ("fast", 0.50, [], MatchTier.MEDIUM),
        ("fast", 0.30, [], MatchTier.LOW),
    ],
)
def test_tier_thresholds(
    strictness: str, score: float, warnings: list[str], expected: MatchTier
) -> None:
    settings = Settings(matching_strictness=strictness)
    tier = _tier_for(
        score,
        ambiguous=False,
        parse_confidence=0.9,
        warnings=warnings,
        settings=settings,
    )
    assert tier is expected


def test_ambiguous_is_always_low() -> None:
    settings = Settings(matching_strictness="fast")
    tier = _tier_for(1.0, ambiguous=True, parse_confidence=0.9, warnings=[], settings=settings)
    assert tier is MatchTier.LOW


# ---------------------------------------------------------------------------
# Alternatives data and show groups
# ---------------------------------------------------------------------------


def test_alternatives_carry_runtime_and_country(tmp_path: Path, settings: Settings) -> None:
    gb = replace(make_movie(5, "Frenzy", 2019), countries=("GB",), runtime=97)
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.2019.mkv")
    action = plan_file(media(video), settings, FakeTmdb({"Frenzy": [gb]}))
    assert action.candidates
    candidate = action.candidates[0]
    assert candidate["tmdb_id"] == 5
    assert candidate["runtime"] == 97
    assert candidate["countries"] == ["GB"]


def _office_fake() -> tuple[FakeTmdb, TmdbShow, TmdbShow]:
    us = TmdbShow(
        tmdb_id=2316,
        title="The Office",
        original_title="The Office",
        year=2005,
        poster_path="/us.jpg",
        countries=("US",),
        seasons=9,
    )
    uk = TmdbShow(
        tmdb_id=2996,
        title="The Office",
        original_title="The Office",
        year=2001,
        poster_path="/uk.jpg",
        countries=("GB",),
        seasons=2,
    )
    fake = FakeTmdb()
    fake.shows = {"the office": [us, uk]}
    fake.seasons = {
        (2316, 1): TmdbSeason(
            season_number=1,
            poster_path="/us_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Pilot")],
        ),
        (2996, 1): TmdbSeason(
            season_number=1,
            poster_path="/uk_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Downsize")],
        ),
    }
    return fake, us, uk


def test_show_group_candidates_and_switching(tmp_path: Path, settings: Settings) -> None:
    fake, us, uk = _office_fake()
    show_folder = tmp_path / "library" / "The Office"
    season = show_folder / "Season 01"
    season.mkdir(parents=True)
    write_media(season, "The.Office.US.S01E01.mkv")
    actions = build_plan(scan_library(tmp_path / "library").files, settings, fake)
    action = next(a for a in actions if a.action_type is ActionType.MOVE)
    assert action.match is not None
    assert action.match.movie.tmdb_id == us.tmdb_id
    assert {candidate["tmdb_id"] for candidate in action.candidates} >= {
        us.tmdb_id,
        uk.tmdb_id,
    }
    assert action.warnings
    assert action.status is PlanStatus.READY

    switched = apply_show_match_to_group(
        [action], settings, fake, uk, reason="Switched to the UK office."
    )
    assert switched[0].match is not None
    assert switched[0].match.movie.tmdb_id == uk.tmdb_id
    assert switched[0].tier is MatchTier.HIGH
    assert switched[0].warnings == []


def test_settings_round_trip_strictness(tmp_path: Path) -> None:
    settings = Settings(matching_strictness="fast", tmdb_api_key="test-key")
    path = settings.save(tmp_path / "config.json")
    loaded = Settings.load(path)
    assert loaded.matching_strictness == "fast"


def test_invalid_strictness_falls_back_to_balanced(tmp_path: Path) -> None:
    path = tmp_path / "config.json"
    path.write_text('{"matching_strictness": "turbo"}', encoding="utf-8")
    assert Settings.load(path).matching_strictness == "balanced"
