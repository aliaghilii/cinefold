"""Manual TMDb matching: candidate search, pasted ids, and re-planning."""

from __future__ import annotations

from pathlib import Path

import pytest

from cinefold.core.errors import CineFoldError, TmdbAuthError, TmdbError
from cinefold.core.matching import (
    MANUAL_REASON,
    apply_manual_match,
    lookup_movie_input,
    parse_tmdb_input,
    search_candidates,
)
from cinefold.core.models import PlanStatus
from cinefold.core.settings import Settings
from cinefold.core.tmdb import poster_url
from cinefold.gui.controller import action_key, apply_selected, collect_selected, scan_plan
from conftest import FakeTmdb, make_movie, write_media

FRENZY = "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv"


def frenzy_tmdb() -> FakeTmdb:
    return FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"})


def test_search_candidates_limits_results_and_adds_directors() -> None:
    movies = [make_movie(index, f"Movie {index}", 2000 + index) for index in range(1, 13)]
    tmdb = FakeTmdb({"Movie": movies}, {index: f"Director {index}" for index in range(1, 13)})

    candidates = search_candidates(tmdb, "Movie", 2005)

    assert len(candidates) == 8
    assert [candidate.movie.tmdb_id for candidate in candidates] == list(range(1, 9))
    assert candidates[0].director == "Director 1"
    assert tmdb.searches == [("Movie", 2005)]


def test_search_candidates_retries_without_the_year() -> None:
    class YearAwareTmdb(FakeTmdb):
        def search_movies(self, title: str, year: int | None = None) -> list:
            self.searches.append((title, year))
            if year is not None:
                return []
            return list(self.movies.get(title.casefold(), []))

    tmdb = YearAwareTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]})

    candidates = search_candidates(tmdb, "Frenzy", 1925)

    assert tmdb.searches == [("Frenzy", 1925), ("Frenzy", None)]
    assert [candidate.movie.tmdb_id for candidate in candidates] == [1]


def test_search_candidates_returns_nothing_for_a_blank_title() -> None:
    tmdb = FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]})

    assert search_candidates(tmdb, "   ") == []
    assert tmdb.searches == []


def test_search_candidates_survives_a_failed_credits_call() -> None:
    class CreditsDownTmdb(FakeTmdb):
        def get_director(self, movie_id: int) -> str | None:
            raise TmdbError("credits are unavailable")

    tmdb = CreditsDownTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]})

    candidates = search_candidates(tmdb, "Frenzy", 1972)

    assert len(candidates) == 1
    assert candidates[0].director is None


def test_search_candidates_does_not_hide_a_bad_api_key() -> None:
    tmdb = FakeTmdb(fail_with=TmdbAuthError("TMDb rejected the API key."))

    with pytest.raises(TmdbAuthError):
        search_candidates(tmdb, "Frenzy", 1972)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("10719", 10719),
        ("  10719  ", 10719),
        ("https://www.themoviedb.org/movie/10719-frenzy", 10719),
        ("themoviedb.org/movie/10719", 10719),
        ("https://www.themoviedb.org/movie/10719?language=fa-IR", 10719),
        ("", None),
        ("   ", None),
        ("frenzy", None),
        ("0", None),
        ("-5", None),
        ("https://www.themoviedb.org/person/123", None),
    ],
)
def test_parse_tmdb_input(text: str, expected: int | None) -> None:
    assert parse_tmdb_input(text) == expected


def test_lookup_movie_input_loads_the_movie_and_its_director() -> None:
    candidate = lookup_movie_input(frenzy_tmdb(), "1")

    assert candidate.movie.tmdb_id == 1
    assert candidate.movie.title == "Frenzy"
    assert candidate.director == "Alfred Hitchcock"


def test_lookup_movie_input_rejects_text_that_is_not_an_id() -> None:
    with pytest.raises(CineFoldError) as error:
        lookup_movie_input(frenzy_tmdb(), "not-a-movie")

    assert "TMDb movie id" in str(error.value)


def test_lookup_movie_input_reports_an_unknown_id() -> None:
    with pytest.raises(CineFoldError) as error:
        lookup_movie_input(frenzy_tmdb(), "999999")

    assert "999999" in str(error.value)
    assert "no movie" in str(error.value)


def test_lookup_movie_input_does_not_hide_a_bad_api_key() -> None:
    tmdb = FakeTmdb({}, fail_with=TmdbAuthError("TMDb rejected the API key."))

    with pytest.raises(TmdbAuthError):
        lookup_movie_input(tmdb, "1")


def _review_action(folder: Path, settings: Settings):
    write_media(folder, FRENZY)
    tmdb = FakeTmdb({"Frenzy": [make_movie(9, "Something Else", 1990)]})
    action = scan_plan(folder, settings, tmdb)[0]
    assert action.status is PlanStatus.REVIEW
    return action


def test_apply_manual_match_updates_the_folder_name_and_icon_poster(
    tmp_path: Path, settings: Settings
) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    action = _review_action(folder, settings)
    chosen = make_movie(42, "Frenzy", 1972, poster_path="/chosen-poster.jpg")

    updated = apply_manual_match(action, settings, chosen, "Alfred Hitchcock")

    assert updated is not action
    assert updated.status is PlanStatus.READY
    assert updated.manual is True
    assert updated.folder_name == "Alfred Hitchcock- Frenzy 1972"
    # Phase C (C4): loose items are separated under the Movies root.
    assert updated.folder == folder / "Movies" / updated.folder_name
    # Phase C (C3): manual re-planning renders the canonical file name too.
    assert updated.target == updated.folder / "Frenzy (1972) [720p BluRay x264-YIFY].mkv"
    assert updated.reason == MANUAL_REASON
    assert updated.match is not None
    assert updated.match.movie == chosen
    assert updated.match.director == "Alfred Hitchcock"
    # The executor builds the folder icon from this poster path.
    assert poster_url(updated.match.movie.poster_path) == (
        "https://image.tmdb.org/t/p/w500/chosen-poster.jpg"
    )
    assert action.status is PlanStatus.REVIEW


def test_manual_match_stays_unchecked_until_the_user_selects_it(
    tmp_path: Path, settings: Settings
) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    action = _review_action(folder, settings)
    updated = apply_manual_match(action, settings, make_movie(42, "Frenzy", 1972))

    assert collect_selected([updated], set(), set()) == []
    assert collect_selected([updated], {action_key(updated)}, set()) == [updated]


def test_manual_match_from_an_error_row_can_be_applied(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    error_action = scan_plan(folder, settings, FakeTmdb())[0]
    assert error_action.status is PlanStatus.ERROR

    updated = apply_manual_match(
        error_action, settings, make_movie(42, "Frenzy", 1972), "Alfred Hitchcock"
    )
    result = apply_selected(
        [updated],
        {action_key(updated)},
        set(),
        root=folder,
        settings=settings,
        log_dir=tmp_path / "runs",
    )

    assert result.moved == 1
    assert not (folder / FRENZY).exists()
    # Phase C (C3/C4): under Movies/ with the canonical file name.
    assert (
        folder
        / "Movies"
        / "Alfred Hitchcock- Frenzy 1972"
        / "Frenzy (1972) [720p BluRay x264-YIFY].mkv"
    ).exists()


def test_manual_match_is_skipped_when_the_folder_already_exists(
    tmp_path: Path, settings: Settings
) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    action = _review_action(folder, settings)
    # Phase C (C4): the separated target folder is the one that collides.
    (folder / "Movies" / "Alfred Hitchcock- Frenzy 1972").mkdir(parents=True)

    updated = apply_manual_match(
        action, settings, make_movie(42, "Frenzy", 1972), "Alfred Hitchcock"
    )

    assert updated.status is PlanStatus.SKIP
    assert "already exists" in updated.reason


def test_manual_match_renders_the_configured_template(tmp_path: Path, settings: Settings) -> None:
    folder = tmp_path / "movies"
    folder.mkdir()
    action = _review_action(folder, settings)
    template_settings = Settings(
        tmdb_api_key=settings.tmdb_api_key, folder_template="{title} [{tmdb_id}]"
    )

    updated = apply_manual_match(
        action, template_settings, make_movie(42, "Frenzy", 1972), "Alfred Hitchcock"
    )

    assert updated.folder_name == "Frenzy [42]"
