"""Planning: match scoring, review flags, collisions, and duplicates."""

from __future__ import annotations

from pathlib import Path

import pytest

from cinefold.core.errors import TmdbAuthError, TmdbError
from cinefold.core.models import MediaFile, ParsedName, PlanStatus
from cinefold.core.naming import parse_filename
from cinefold.core.planner import build_plan, plan_file, plan_folder, summarize
from cinefold.core.settings import Settings
from conftest import FakeTmdb, make_movie, write_media

FRENZY = "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv"


def media(path: Path) -> MediaFile:
    return MediaFile(path=path, parsed=parse_filename(path.name))


def frenzy_tmdb() -> FakeTmdb:
    return FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"})


def test_ready_action(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    action = plan_file(media(video), settings, frenzy_tmdb())
    assert action.status is PlanStatus.READY
    assert action.folder_name == "Alfred Hitchcock- Frenzy 1972"
    # Phase C (C4): loose items are separated under Movies/.
    assert action.folder == folder / "Movies" / "Alfred Hitchcock- Frenzy 1972"
    # Phase C (C3): the file is renamed to the canonical movie name with a
    # quality tag, instead of keeping its release name.
    assert action.target == action.folder / "Frenzy (1972) [720p BluRay x264-YIFY].mkv"
    assert action.match is not None
    assert action.match.director == "Alfred Hitchcock"
    assert action.match.score >= 0.85


def test_low_confidence_match_needs_review(tmp_path: Path, settings: Settings) -> None:
    settings.matching_strictness = "cautious"
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    tmdb = FakeTmdb({"Frenzy": [make_movie(9, "Totally Different Movie", 1972)]})
    action = plan_file(media(video), settings, tmdb)
    assert action.status is PlanStatus.REVIEW
    assert "confidence" in action.reason.lower()


def test_ambiguous_match_needs_review(tmp_path: Path, settings: Settings) -> None:
    settings.matching_strictness = "cautious"
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    tmdb = FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972), make_movie(2, "Frenzy", 1972)]})
    action = plan_file(media(video), settings, tmdb)
    assert action.status is PlanStatus.REVIEW
    assert "plausible" in action.reason.lower()


def test_missing_director_needs_review(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    tmdb = FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]})
    action = plan_file(media(video), settings, tmdb)
    assert action.status is PlanStatus.REVIEW
    assert "director" in action.reason.lower()


def test_missing_director_is_fine_without_director_placeholder(tmp_path: Path) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    settings = Settings(folder_template="{title} ({year})")
    tmdb = FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]})
    action = plan_file(media(video), settings, tmdb)
    assert action.status is PlanStatus.READY
    assert action.folder_name == "Frenzy (1972)"


def test_year_mismatch_needs_review(tmp_path: Path, settings: Settings) -> None:
    settings.matching_strictness = "cautious"
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Spider-Man.2002.1080p.mkv")
    tmdb = FakeTmdb({"Spider-Man": [make_movie(1, "Spider-Man", 2004)]}, {1: "Sam Raimi"})
    action = plan_file(media(video), settings, tmdb)
    assert action.status is PlanStatus.REVIEW


def test_existing_folder_is_skipped(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    # Phase C (C4): the canonical folder now lives under Movies/.
    (folder / "Movies" / "Alfred Hitchcock- Frenzy 1972").mkdir(parents=True)
    action = plan_file(media(video), settings, frenzy_tmdb())
    assert action.status is PlanStatus.SKIP
    assert "already exists" in action.reason


def test_sidecars_are_attached(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.1972.720p.mkv")
    sidecar = write_media(folder, "Frenzy.1972.720p.srt")
    write_media(folder, "unrelated.srt")
    action = plan_file(media(video), settings, frenzy_tmdb())
    assert action.sidecars == [sidecar]


def test_duplicate_targets_are_skipped(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    first = write_media(folder, "Frenzy.1972.720p.mkv")
    second = write_media(folder, "Frenzy.1972.720p.BluRay.mkv")
    # ``720p`` vs ``720p BluRay`` differ, so give both the same tag by using
    # a second file whose name resolves to the same quality tag ``720p``:
    second = write_media(folder, "Frenzy.1972.720p.10bit.mkv")
    actions = build_plan([media(first), media(second)], settings, frenzy_tmdb())
    # Same canonical name, so the second file is skipped instead of
    # overwriting the first.
    assert actions[0].status is PlanStatus.READY
    assert actions[1].status is PlanStatus.SKIP
    assert "same target name" in actions[1].reason


def test_same_movie_different_quality_coexists(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    first = write_media(folder, "Frenzy.1972.720p.mkv")
    second = write_media(folder, "Frenzy.1972.1080p.mkv")
    actions = build_plan([media(first), media(second)], settings, frenzy_tmdb())
    # Phase C (C3): two qualities of one movie share a folder without clash.
    assert actions[0].status is PlanStatus.READY
    assert actions[1].status is PlanStatus.READY
    assert actions[0].folder == actions[1].folder
    assert actions[0].target != actions[1].target


def test_no_match_is_an_error(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    action = plan_file(media(video), settings, FakeTmdb())
    assert action.status is PlanStatus.ERROR
    assert "No metadata match" in action.reason


def test_tmdb_failure_marks_the_file_as_error(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    tmdb = FakeTmdb(fail_with=TmdbError("TMDb is unavailable"))
    action = plan_file(media(video), settings, tmdb)
    assert action.status is PlanStatus.ERROR
    assert "unavailable" in action.reason


def test_auth_failure_stops_the_plan(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    tmdb = FakeTmdb(fail_with=TmdbAuthError("bad key"))
    with pytest.raises(TmdbAuthError):
        plan_file(media(video), settings, tmdb)


def test_low_parse_confidence_needs_review(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.1972.mkv")
    parsed = ParsedName(title="Frenzy", year=1972, confidence=0.3, source="fallback")
    action = plan_file(MediaFile(path=video, parsed=parsed), settings, frenzy_tmdb())
    assert action.status is PlanStatus.REVIEW
    assert "hard to parse" in action.reason


def test_plan_folder_ignores_non_video_files(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    write_media(folder, "notes.txt")
    actions = plan_folder(folder, settings, frenzy_tmdb())
    assert len(actions) == 1
    assert actions[0].source.name == FRENZY


def test_summarize(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, FRENZY)
    counts = summarize([plan_file(media(video), settings, frenzy_tmdb())])
    assert counts == {"ready": 1, "review": 0, "skip": 0, "error": 0}


def test_build_plan_reports_progress(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    first = write_media(folder, FRENZY)
    second = write_media(folder, "The.Body.2012.720p.BluRay.YIFY.mkv")
    updates: list[tuple[int, int, str]] = []

    build_plan(
        [media(first), media(second)],
        settings,
        frenzy_tmdb(),
        on_progress=lambda done, total, name: updates.append((done, total, name)),
    )

    assert updates == [(1, 2, first.name), (2, 2, second.name)]


def test_build_plan_stops_when_cancelled(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    first = write_media(folder, FRENZY)
    second = write_media(folder, "The.Body.2012.720p.BluRay.YIFY.mkv")
    updates: list[int] = []

    actions = build_plan(
        [media(first), media(second)],
        settings,
        frenzy_tmdb(),
        on_progress=lambda done, _total, _name: updates.append(done),
        cancelled=lambda: bool(updates),
    )

    assert len(actions) == 1
    assert updates == [1]
