"""TMDb client behaviour with a fake HTTP session (no network)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import requests

from cinefold.core.errors import TmdbAuthError, TmdbError, TmdbNotFoundError
from cinefold.core.tmdb import TmdbClient, poster_url

SEARCH_PAYLOAD = {
    "results": [
        {
            "id": 1,
            "title": "Frenzy",
            "original_title": "Frenzy",
            "release_date": "1972-05-25",
            "poster_path": "/frenzy.jpg",
            "vote_average": 7.2,
        },
        {
            "id": 2,
            "title": "No Release Date",
            "release_date": "",
        },
    ]
}


class FakeResponse:
    def __init__(
        self, status_code: int, payload: Any = None, headers: dict[str, str] | None = None
    ) -> None:
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}

    def json(self) -> Any:
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    def __init__(self, responses: list[Any]) -> None:
        self.responses = list(responses)
        self.calls: list[dict[str, Any]] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"url": url, **kwargs})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_get_info_maps_details_and_requests_the_language(tmp_path: Path) -> None:
    payload = {
        "id": 1,
        "title": "Frenzy",
        "release_date": "1972-05-25",
        "runtime": 116,
        "vote_average": 7.4,
        "overview": "A wrong man is hunted.",
        "genres": [{"name": "Thriller"}],
        "origin_country": ["GB"],
        "poster_path": "/frenzy.jpg",
        "imdb_id": "tt0068611",
        "credits": {
            "crew": [{"job": "Director", "name": "Alfred Hitchcock"}],
            "cast": [{"name": "Jon Finch"}],
        },
    }
    session = FakeSession([FakeResponse(200, payload)])
    client = make_client(session, cache_dir=tmp_path)

    info = client.get_info("movie", 1, "fa-IR")

    assert info["title"] == "Frenzy"
    assert info["year"] == 1972
    assert info["runtime"] == 116
    assert info["genres"] == ["Thriller"]
    assert info["director"] == "Alfred Hitchcock"
    assert info["cast"] == ["Jon Finch"]
    assert info["imdb_id"] == "tt0068611"
    assert info["language"] == "fa-IR"
    assert session.calls[0]["params"]["language"] == "fa-IR"


def make_client(
    session: FakeSession, *, key: str = "test-key", cache_dir: Path, sleep=None
) -> TmdbClient:
    return TmdbClient(
        key,
        cache_dir=cache_dir,
        session=session,  # type: ignore[arg-type]
        max_retries=2,
        sleep=sleep or (lambda _seconds: None),
    )


def test_search_parses_results(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SEARCH_PAYLOAD)])
    client = make_client(session, cache_dir=tmp_path)
    movies = client.search_movies("Frenzy", 1972)
    assert [movie.tmdb_id for movie in movies] == [1, 2]
    assert movies[0].title == "Frenzy"
    assert movies[0].year == 1972
    assert movies[0].poster_path == "/frenzy.jpg"
    assert movies[1].year is None
    assert session.calls[0]["params"]["api_key"] == "test-key"
    assert session.calls[0]["params"]["year"] == "1972"


def test_search_omits_year_when_not_given(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, {"results": []})])
    client = make_client(session, cache_dir=tmp_path)
    assert client.search_movies("Frenzy") == []
    assert "year" not in session.calls[0]["params"]


def test_responses_are_cached(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SEARCH_PAYLOAD)])
    client = make_client(session, cache_dir=tmp_path)
    first = client.search_movies("Frenzy", 1972)
    second = client.search_movies("Frenzy", 1972)
    assert len(session.calls) == 1
    assert first == second
    assert list(tmp_path.glob("*.json"))


def test_expired_cache_is_refreshed(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, SEARCH_PAYLOAD), FakeResponse(200, {"results": []})])
    client = make_client(session, cache_dir=tmp_path)
    client.search_movies("Frenzy")
    for cache_file in tmp_path.glob("*.json"):
        data = json.loads(cache_file.read_text(encoding="utf-8"))
        data["fetched_at"] = 0
        cache_file.write_text(json.dumps(data), encoding="utf-8")
    assert client.search_movies("Frenzy") == []
    assert len(session.calls) == 2


def test_missing_key_raises_auth_error(tmp_path: Path) -> None:
    client = make_client(FakeSession([]), key="", cache_dir=tmp_path)
    with pytest.raises(TmdbAuthError):
        client.search_movies("Frenzy")


def test_401_raises_auth_error_without_retry(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(401, {"status_message": "bad key"})])
    client = make_client(session, cache_dir=tmp_path)
    with pytest.raises(TmdbAuthError):
        client.search_movies("Frenzy")
    assert len(session.calls) == 1


def test_429_is_retried_after_retry_after(tmp_path: Path) -> None:
    sleeps: list[float] = []
    session = FakeSession(
        [FakeResponse(429, {}, {"Retry-After": "2"}), FakeResponse(200, SEARCH_PAYLOAD)]
    )
    client = make_client(session, cache_dir=tmp_path, sleep=sleeps.append)
    movies = client.search_movies("Frenzy")
    assert len(movies) == 2
    assert sleeps == [2.0]
    assert len(session.calls) == 2


def test_429_gives_up_after_retries(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(429, {}) for _ in range(3)])
    client = make_client(session, cache_dir=tmp_path)
    with pytest.raises(TmdbError):
        client.search_movies("Frenzy")
    assert len(session.calls) == 3


def test_server_errors_are_retried(tmp_path: Path) -> None:
    session = FakeSession(
        [FakeResponse(500, {}), FakeResponse(503, {}), FakeResponse(200, SEARCH_PAYLOAD)]
    )
    client = make_client(session, cache_dir=tmp_path)
    assert len(client.search_movies("Frenzy")) == 2
    assert len(session.calls) == 3


def test_network_failure_raises_tmdb_error(tmp_path: Path) -> None:
    session = FakeSession(
        [
            requests.ConnectionError("offline"),
            requests.ConnectionError("offline"),
            requests.ConnectionError("offline"),
        ]
    )
    client = make_client(session, cache_dir=tmp_path)
    with pytest.raises(TmdbError):
        client.search_movies("Frenzy")
    assert len(session.calls) == 3


def test_invalid_json_raises_tmdb_error(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, ValueError("bad json"))])
    client = make_client(session, cache_dir=tmp_path)
    with pytest.raises(TmdbError):
        client.search_movies("Frenzy")


def test_bearer_token_uses_authorization_header(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, {"results": []})])
    client = make_client(session, key="x" * 50, cache_dir=tmp_path)
    client.search_movies("Frenzy")
    assert session.calls[0]["headers"]["Authorization"] == f"Bearer {'x' * 50}"
    assert "api_key" not in session.calls[0]["params"]


def test_get_director(tmp_path: Path) -> None:
    payload = {
        "crew": [
            {"job": "Writer", "name": "Anthony Shaffer"},
            {"job": "Director", "name": "Alfred Hitchcock"},
        ]
    }
    session = FakeSession([FakeResponse(200, payload)])
    client = make_client(session, cache_dir=tmp_path)
    assert client.get_director(123) == "Alfred Hitchcock"
    assert session.calls[0]["url"].endswith("/movie/123/credits")


def test_get_director_returns_none_when_missing(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(200, {"crew": []})])
    client = make_client(session, cache_dir=tmp_path)
    assert client.get_director(123) is None


def test_get_movie_reads_one_record(tmp_path: Path) -> None:
    payload = {
        "id": 10719,
        "title": "Frenzy",
        "original_title": "Frenzy",
        "release_date": "1972-05-25",
        "poster_path": "/frenzy.jpg",
    }
    session = FakeSession([FakeResponse(200, payload)])
    client = make_client(session, cache_dir=tmp_path)

    movie = client.get_movie(10719)

    assert movie.tmdb_id == 10719
    assert movie.title == "Frenzy"
    assert movie.year == 1972
    assert session.calls[0]["url"].endswith("/movie/10719")


def test_get_movie_reports_a_missing_id(tmp_path: Path) -> None:
    session = FakeSession([FakeResponse(404, {"status_message": "not found"})])
    client = make_client(session, cache_dir=tmp_path)

    with pytest.raises(TmdbNotFoundError):
        client.get_movie(1)
    assert len(session.calls) == 1


def test_poster_url() -> None:
    assert poster_url(None) is None
    assert poster_url("/abc.jpg") == "https://image.tmdb.org/t/p/w500/abc.jpg"
    assert poster_url("/abc.jpg", "original") == "https://image.tmdb.org/t/p/original/abc.jpg"
    # Cinemeta returns absolute URLs; they must pass through untouched.
    absolute = "https://images.metahub.space/poster/medium/tt0111161/img"
    assert poster_url(absolute) == absolute


def test_movie_details_parse_runtime_and_countries(tmp_path: Path) -> None:
    payload = {
        "id": 7,
        "title": "Frenzy",
        "original_title": "Frenzy",
        "release_date": "2019-01-01",
        "poster_path": "/frenzy.jpg",
        "runtime": 97,
        "origin_country": ["GB"],
        "production_countries": [{"iso_3166_1": "GB"}, {"iso_3166_1": "US"}],
    }
    session = FakeSession([FakeResponse(200, payload)])
    movie = make_client(session, cache_dir=tmp_path).get_movie(7)
    assert movie.runtime == 97
    assert movie.countries == ("GB", "US")


def test_alternative_titles_are_deduplicated(tmp_path: Path) -> None:
    payload = {"titles": [{"title": "Angst"}, {"title": "Angst"}, {"title": "Panic"}]}
    session = FakeSession([FakeResponse(200, payload)])
    titles = make_client(session, cache_dir=tmp_path).get_alternative_titles(7)
    assert titles == ("Angst", "Panic")
