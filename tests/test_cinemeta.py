"""Cinemeta client and provider selection, with a fake HTTP session (no network)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

from cinefold.core.cinemeta import CinemetaClient, id_for_imdb, imdb_id_for
from cinefold.core.errors import TmdbError, TmdbNotFoundError
from cinefold.core.matching import (
    lookup_movie_input,
    lookup_tv_input,
    parse_imdb_input,
    parse_movie_input,
)
from cinefold.core.naming import render_folder_name
from cinefold.core.providers import client_is_ready, create_client
from cinefold.core.settings import Settings
from cinefold.core.tmdb import TmdbClient

MOVIE_META = {
    "meta": {
        "id": "tt0068646",
        "imdb_id": "tt0068646",
        "type": "movie",
        "name": "The Godfather",
        "year": "1972",
        "releaseInfo": "1972",
        "poster": "https://images.metahub.space/poster/small/tt0068646/img",
        "country": "United States",
        "runtime": "175 min",
        "imdbRating": "9.2",
        "director": ["Francis Ford Coppola"],
    }
}

SHOW_META = {
    "meta": {
        "id": "tt0386676",
        "imdb_id": "tt0386676",
        "type": "series",
        "name": "The Office",
        "year": "2005–2013",
        "releaseInfo": "2005–2013",
        "poster": "https://images.metahub.space/poster/small/tt0386676/img",
        "country": "United States",
        "imdbRating": "9.0",
        "videos": [
            {"season": 1, "number": 1, "name": "Pilot"},
            {"season": 1, "number": 2, "name": "Diversity Day"},
            {"season": 2, "number": 1, "name": "The Dundies"},
        ],
    }
}

SEARCH_MOVIES = {
    "metas": [
        {
            "id": "tt0068646",
            "imdb_id": "tt0068646",
            "type": "movie",
            "name": "The Godfather",
            "releaseInfo": "1972",
            "poster": "https://images.metahub.space/poster/small/tt0068646/img",
        },
        {
            "id": "tt0071562",
            "imdb_id": "tt0071562",
            "type": "movie",
            "name": "The Godfather Part II",
            "releaseInfo": "1974",
            "poster": "https://images.metahub.space/poster/small/tt0071562/img",
        },
    ]
}

SEARCH_SHOWS = {
    "metas": [
        {
            "id": "tt0386676",
            "imdb_id": "tt0386676",
            "type": "series",
            "name": "The Office",
            "releaseInfo": "2005–2013",
            "poster": "https://images.metahub.space/poster/small/tt0386676/img",
        }
    ]
}


class FakeResponse:
    def __init__(self, status_code: int, payload: Any = None) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers: dict[str, str] = {}

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[str] = []

    def get(self, url: str, **_kwargs: Any) -> FakeResponse:
        self.calls.append(url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def make_client(session: FakeSession, *, cache_dir: Path) -> CinemetaClient:
    return CinemetaClient(
        cache_dir=cache_dir,
        session=session,  # type: ignore[arg-type]
        max_retries=2,
        sleep=lambda _seconds: None,
    )


# -- ids ---------------------------------------------------------------------


def test_ids_round_trip() -> None:
    assert imdb_id_for(68646) == "tt0068646"
    assert id_for_imdb("tt0068646") == 68646
    # Eight-digit IMDb ids must survive the round trip too.
    assert imdb_id_for(id_for_imdb("tt12345678")) == "tt12345678"


# -- movies ------------------------------------------------------------------


def test_search_movies_maps_results_and_filters_by_year(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SEARCH_MOVIES)])
    client = make_client(session, cache_dir=tmp_path)

    movies = client.search_movies("The Godfather", 1972)

    assert [movie.title for movie in movies] == ["The Godfather"]
    assert movies[0].tmdb_id == 68646
    assert movies[0].imdb_id == "tt0068646"
    assert movies[0].year == 1972
    assert movies[0].poster_path == (
        "https://images.metahub.space/poster/medium/tt0068646/img"
    )
    assert "search=The%20Godfather" in session.calls[0]


def test_search_movies_without_a_year_keeps_every_result(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SEARCH_MOVIES)])
    client = make_client(session, cache_dir=tmp_path)

    assert len(client.search_movies("The Godfather")) == 2


def test_get_movie_maps_details(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, MOVIE_META)])
    client = make_client(session, cache_dir=tmp_path)

    movie = client.get_movie(68646)

    assert movie.title == "The Godfather"
    assert movie.year == 1972
    assert movie.runtime == 175
    assert movie.countries == ("US",)
    assert movie.vote_average == 9.2
    assert movie.imdb_id == "tt0068646"
    assert movie.poster_path.endswith("/poster/medium/tt0068646/img")
    assert session.calls[0].endswith("/meta/movie/tt0068646.json")
    assert client.get_director(68646) == "Francis Ford Coppola"


def test_get_movie_reports_an_empty_record(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, {"meta": {}})])
    client = make_client(session, cache_dir=tmp_path)

    with pytest.raises(TmdbNotFoundError):
        client.get_movie(1234567)


def test_404_is_reported_as_not_found(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(404, {})])
    client = make_client(session, cache_dir=tmp_path)

    with pytest.raises(TmdbNotFoundError):
        client.get_movie(1234567)


def test_server_errors_retry_then_fail(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(500, {}), FakeResponse(500, {}), FakeResponse(500, {})])
    client = make_client(session, cache_dir=tmp_path)

    with pytest.raises(TmdbError):
        client.get_movie(68646)
    assert len(session.calls) == 3


def test_network_errors_retry_then_fail(tmp_path: Path) -> None:
    session = FakeSession(
        [
            requests.ConnectionError("blocked"),
            requests.ConnectionError("blocked"),
            requests.ConnectionError("blocked"),
        ]
    )
    client = make_client(session, cache_dir=tmp_path)

    with pytest.raises(TmdbError):
        client.search_movies("Dune")


def test_responses_are_cached_on_disk(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, MOVIE_META)])
    first = make_client(session, cache_dir=tmp_path)
    first.get_movie(68646)

    second = make_client(FakeSession([]), cache_dir=tmp_path)
    assert second.get_movie(68646).title == "The Godfather"
    assert len(session.calls) == 1


# -- TV ----------------------------------------------------------------------


def test_get_tv_and_season(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SHOW_META)])
    client = make_client(session, cache_dir=tmp_path)

    show = client.get_tv(386676)
    assert show.title == "The Office"
    assert show.year == 2005
    assert show.countries == ("US",)
    assert show.seasons == 2

    season = client.get_season(386676, 1)
    assert [episode.episode for episode in season.episodes] == [1, 2]
    assert [episode.title for episode in season.episodes] == ["Pilot", "Diversity Day"]
    # The show meta is fetched once and reused for the season.
    assert len(session.calls) == 1


def test_search_tv_maps_results(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SEARCH_SHOWS)])
    client = make_client(session, cache_dir=tmp_path)

    shows = client.search_tv("The Office", 2005)

    assert [show.title for show in shows] == ["The Office"]
    assert shows[0].imdb_id == "tt0386676"


# -- manual matching ---------------------------------------------------------


def test_pasted_imdb_ids_are_accepted_for_cinemeta(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, MOVIE_META)])
    client = make_client(session, cache_dir=tmp_path)

    assert parse_imdb_input("tt0068646") == 68646
    assert parse_imdb_input("https://www.imdb.com/title/tt0068646/") == 68646
    assert parse_movie_input(client, "tt0068646") == 68646

    candidate = lookup_movie_input(client, "https://www.imdb.com/title/tt0068646/")
    assert candidate.movie.title == "The Godfather"


def test_a_tmdb_client_still_wants_tmdb_ids() -> None:
    client = TmdbClient("key", cache_dir=Path("."))
    assert parse_movie_input(client, "68646") == 68646
    assert parse_movie_input(client, "tt0068646") is None


def test_lookup_tv_input_accepts_imdb(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SHOW_META)])
    client = make_client(session, cache_dir=tmp_path)

    candidate = lookup_tv_input(client, "tt0386676")

    assert candidate.movie.title == "The Office"
    assert candidate.movie.imdb_id == "tt0386676"


# -- templates ---------------------------------------------------------------


def test_imdb_id_template_field() -> None:
    assert (
        render_folder_name("{title} [{imdb_id}]", title="The Godfather", imdb_id="tt0068646")
        == "The Godfather [tt0068646]"
    )


# -- provider selection ------------------------------------------------------


def test_cinemeta_is_the_default_provider(tmp_path: Path) -> None:
    settings = Settings()
    assert settings.provider == "cinemeta"
    assert isinstance(create_client(settings), CinemetaClient)
    assert client_is_ready(settings) == (True, "")


def test_tmdb_provider_is_optional_and_needs_a_key() -> None:
    assert isinstance(create_client(Settings(provider="tmdb", tmdb_api_key="k")), TmdbClient)

    ready, message = client_is_ready(Settings(provider="tmdb"))
    assert ready is False
    assert "API key" in message


def test_unknown_provider_falls_back_to_cinemeta(tmp_path: Path) -> None:
    path = Settings(provider="nope").save(tmp_path / "config.json")
    assert Settings.load(path).provider == "cinemeta"
