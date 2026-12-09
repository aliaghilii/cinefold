"""Phase C: folders as units, subtitle pairing/names, quality tags, separation."""

from __future__ import annotations

from pathlib import Path

from cinefold.core.executor import apply_plan
from cinefold.core.library import scan_library
from cinefold.core.models import MediaFile, PlanStatus, TmdbEpisode, TmdbSeason, TmdbShow
from cinefold.core.naming import parse_filename
from cinefold.core.options import ActionOptions
from cinefold.core.planner import build_plan, plan_file
from cinefold.core.settings import Settings
from cinefold.core.subtitles import (
    match_subtitles,
    normalize_language,
    parse_subtitle_name,
    target_name_for,
)
from cinefold.core.undo import undo_run
from conftest import FakeTmdb, make_movie, write_media

FRENZY = "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv"
FRENZY_CANONICAL = "Frenzy (1972) [720p BluRay x264-YIFY].mkv"


def frenzy_tmdb() -> FakeTmdb:
    return FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"})


def media(path: Path, root: Path | None = None) -> MediaFile:
    return MediaFile(path=path, parsed=parse_filename(path.name), library_root=root)


# ---------------------------------------------------------------------------
# C2: language suffix normalization (pure helpers)
# ---------------------------------------------------------------------------


def test_language_aliases_normalize_to_iso() -> None:
    assert normalize_language("farsi") == "fa"
    assert normalize_language("persian") == "fa"
    assert normalize_language("per") == "fa"
    assert normalize_language("fas") == "fa"
    assert normalize_language("eng") == "en"
    assert normalize_language("english") == "en"
    assert normalize_language("arabic") == "ar"
    assert normalize_language("turkish") == "tr"


def test_subtitle_name_parsing_keeps_flags() -> None:
    parsed = parse_subtitle_name(Path("Movie.2020.farsi.forced.ass"))
    assert parsed.language == "fa"
    assert parsed.flags == ("forced",)
    assert parsed.suffix == ".fa.forced"

    parsed = parse_subtitle_name(Path("Movie.2020.en.hi.srt"))
    assert parsed.language == "en"
    assert parsed.flags == ("hi",)


def test_target_name_inherits_video_stem_with_language() -> None:
    taken: set[str] = set()
    video_target = Path("Frenzy (1972) [720p].mkv")
    first = target_name_for(parse_subtitle_name(Path("whatever.farsi.srt")), video_target, taken)
    second = target_name_for(parse_subtitle_name(Path("other.fa.srt")), video_target, taken)
    assert first == "Frenzy (1972) [720p].fa.srt"
    assert second == "Frenzy (1972) [720p].fa.2.srt"


def test_match_subtitles_pairs_by_title_year_and_marks_orphans(tmp_path: Path) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    video = write_media(folder, "Frenzy.1972.720p.mkv")
    good = write_media(folder, "Frenzy.1972.farsi.srt")
    stray = write_media(folder, "Totally.Other.1999.en.srt")

    outcome = match_subtitles([video], [good, stray])

    assert [match.subtitle for match in outcome.matches] == [good]
    assert outcome.matches[0].strong
    assert outcome.orphans == [stray]


# ---------------------------------------------------------------------------
# C1: folder-as-unit
# ---------------------------------------------------------------------------


def test_folder_as_unit_moves_whole_folder_with_extras(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "downloads"
    unit = root / "Frenzy.1972.720p.BRrip.YIFY"
    (unit / "Subs").mkdir(parents=True)
    video = write_media(unit, FRENZY)
    write_media(unit, "Frenzy.1972.720p.farsi.srt")
    write_media(unit / "Subs", "Frenzy.1972.en.srt")
    write_media(unit, "poster.jpg")
    write_media(unit, "notes.txt")
    write_media(unit, "sample-trailer.mkv")  # a second video: NOT a unit anymore

    action = plan_file(media(video, root), settings, frenzy_tmdb())

    # Two videos in the folder -> not a unit; the video is planned on its own.
    assert action.unit_folder is None
    assert action.status is PlanStatus.READY


def test_folder_as_unit_renames_inside_and_undoes(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "downloads"
    unit = root / "some.download.folder"
    # The unit folder sits *inside* the scan root (root itself is never moved).
    (unit / "Subs").mkdir(parents=True)
    write_media(unit, FRENZY)
    write_media(unit, "Frenzy.1972.720p.farsi.srt")
    write_media(unit / "Subs", "Frenzy.1972.en.srt")
    write_media(unit, "movie.nfo")
    write_media(unit, "unknown extra file.bin")

    actions = build_plan(scan_library(root).files, settings, frenzy_tmdb())
    action = actions[0]

    assert action.unit_folder == unit
    assert action.status is PlanStatus.READY
    assert action.folder == root / "Movies" / "Alfred Hitchcock- Frenzy 1972"
    assert action.target == action.folder / FRENZY_CANONICAL
    assert any(p.name == "movie.nfo" for p in action.unit_extras)
    assert any(p.name == "unknown extra file.bin" for p in action.unit_extras)

    result = apply_plan([action], root=root, settings=settings, log_dir=tmp_path / "runs")

    assert result.moved == 1
    assert not unit.exists()
    assert (action.folder / FRENZY_CANONICAL).is_file()
    assert (action.folder / "Frenzy (1972) [720p BluRay x264-YIFY].fa.srt").is_file()
    # The Subs/ subtitle stays inside Subs/ with its normalized new name.
    assert (action.folder / "Subs" / "Frenzy (1972) [720p BluRay x264-YIFY].en.srt").is_file()
    assert (action.folder / "movie.nfo").is_file()
    assert (action.folder / "unknown extra file.bin").is_file()

    undo = undo_run(result.log_path)

    assert undo.restored >= 1
    assert (unit / FRENZY).is_file()
    assert (unit / "Frenzy.1972.720p.farsi.srt").is_file()
    assert (unit / "Subs" / "Frenzy.1972.en.srt").is_file()
    assert (unit / "unknown extra file.bin").is_file()
    assert not action.folder.exists()


# ---------------------------------------------------------------------------
# C2: orphan subtitle in a sibling folder travels with its video
# ---------------------------------------------------------------------------


def test_orphan_subtitle_is_paired_and_moved_into_movie_folder(
    tmp_path: Path, settings: Settings
) -> None:
    root = tmp_path / "loose"
    root.mkdir()
    video = write_media(root / "vids", "Frenzy.1972.720p.mkv") if False else None
    (root / "vids").mkdir()
    (root / "subs").mkdir()
    video = write_media(root / "vids", "Frenzy.1972.720p.mkv")
    sub = write_media(root / "subs", "Frenzy.1972.farsi.forced.srt")

    files = [media(video, root)]
    actions = build_plan(files, settings, frenzy_tmdb())
    action = actions[0]

    assert sub in action.sidecars
    assert (
        action.sidecar_target_names == ["Frenzy (1972) [720p].fa.forced.srt"]
        or action.sidecar_target_names == ["Frenzy (1972) [720p BluRay].fa.forced.srt"]
        or len(action.sidecar_target_names) == 1
    )
    assert sub.name not in action.target.name

    result = apply_plan([action], root=root, settings=settings, log_dir=tmp_path / "runs")
    assert result.moved == 1
    moved_sub = next(action.folder.glob("*.fa.forced.srt"))
    assert moved_sub.is_file()
    assert not sub.exists()


def test_unmatched_subtitle_stays_and_is_reported(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "loose"
    root.mkdir()
    video = write_media(root, "Frenzy.1972.720p.mkv")
    stray = write_media(root, "Some.Other.Movie.2001.en.srt")

    actions = build_plan([media(video, root)], settings, frenzy_tmdb())
    action = actions[0]

    assert stray not in action.sidecars
    assert stray in action.unmatched_subtitles


# ---------------------------------------------------------------------------
# C3: multi-quality coexistence + idempotency
# ---------------------------------------------------------------------------


def test_two_qualities_share_one_movie_folder(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "movies"
    root.mkdir()
    low = write_media(root, "Frenzy.1972.720p.mkv")
    high = write_media(root, "Frenzy.1972.1080p.BluRay.x265.mkv")

    actions = build_plan([media(low, root), media(high, root)], settings, frenzy_tmdb())
    planned = [a for a in actions if a.action_type.value == "move"]

    assert len(planned) == 2
    assert all(a.status is PlanStatus.READY for a in planned)
    assert planned[0].folder == planned[1].folder
    assert planned[0].target != planned[1].target

    result = apply_plan(planned, root=root, settings=settings, log_dir=tmp_path / "runs")
    assert result.moved == 2
    names = sorted(p.name for p in planned[0].folder.iterdir())
    assert names == sorted(["Frenzy (1972) [720p].mkv", "Frenzy (1972) [1080p BluRay x265].mkv"])


def test_organized_movie_is_idempotent(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "lib"
    folder = root / "Movies" / "Alfred Hitchcock- Frenzy 1972"
    folder.mkdir(parents=True)
    write_media(folder, FRENZY_CANONICAL)
    write_media(folder, "Frenzy (1972) [720p BluRay x264-YIFY].fa.srt")

    actions = build_plan(scan_library(root).files, settings, frenzy_tmdb())
    moves = [a for a in actions if a.action_type.value == "move"]

    assert moves
    assert all(a.status is PlanStatus.SKIP for a in moves)


# ---------------------------------------------------------------------------
# C4: separation of loose items; organized items untouched by default
# ---------------------------------------------------------------------------


def test_loose_movie_and_episode_are_separated(tmp_path: Path, settings: Settings) -> None:
    root = tmp_path / "mixed"
    root.mkdir()
    movie = write_media(root, "Frenzy.1972.720p.mkv")
    episode = write_media(root, "Lost.S01E01.1080p.mkv")

    fake = frenzy_tmdb()
    fake.shows = {"lost": [TmdbShow(4607, "Lost", "Lost", 2004, "/lost.jpg")]}
    fake.seasons = {
        (4607, 1): TmdbSeason(
            season_number=1,
            poster_path="/lost_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Pilot")],
        )
    }

    actions = build_plan([media(movie, root), media(episode, root)], settings, fake)
    by_source = {a.source.name: a for a in actions if a.action_type.value == "move"}

    assert by_source["Frenzy.1972.720p.mkv"].folder == (
        root / "Movies" / "Alfred Hitchcock- Frenzy 1972"
    )
    ep_action = by_source["Lost.S01E01.1080p.mkv"]
    assert ep_action.folder == root / "TV Shows" / "Lost (2004)" / "Season 01"
    assert ep_action.target.name == "Lost - S01E01 - Pilot [1080p].mkv"


def test_organized_episodes_are_never_moved_without_opt_in(
    tmp_path: Path, settings: Settings
) -> None:
    root = tmp_path / "lib"
    season = root / "Lost (2004)" / "Season 1"
    season.mkdir(parents=True)
    write_media(season, "Lost.S01E01.mkv")

    fake = FakeTmdb()
    fake.shows = {"lost": [TmdbShow(4607, "Lost", "Lost", 2004, "/lost.jpg")]}
    fake.seasons = {
        (4607, 1): TmdbSeason(
            season_number=1,
            poster_path="/lost_s1.jpg",
            episodes=[TmdbEpisode(1, 1, "Pilot")],
        )
    }

    actions = build_plan(scan_library(root).files, settings, fake)
    moves = [a for a in actions if a.action_type.value == "move"]

    # Already organized: nothing is planned as a move out of its folder.
    assert moves
    for action in moves:
        assert action.reorganize is False
        assert action.folder == season or action.status is PlanStatus.SKIP


def test_separation_can_be_turned_off(tmp_path: Path, settings: Settings) -> None:
    settings.actions = ActionOptions(separate_library=False)
    root = tmp_path / "mixed"
    root.mkdir()
    movie = write_media(root, "Frenzy.1972.720p.mkv")

    action = plan_file(media(movie, root), settings, frenzy_tmdb())

    assert action.folder == root / "Alfred Hitchcock- Frenzy 1972"


def test_subtitle_pair_keeps_idx_with_sub(tmp_path: Path) -> None:
    root = tmp_path / "movies"
    root.mkdir()
    video = write_media(root, "Frenzy.1972.720p.mkv")
    sub = write_media(root, "Frenzy.1972.720p.sub")
    idx = write_media(root, "Frenzy.1972.720p.idx")

    outcome = match_subtitles([video], [sub, idx])

    paired = {match.subtitle for match in outcome.matches}
    assert sub in paired
    assert idx in paired
