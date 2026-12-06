"""Shared test doubles and helpers. No test may touch the network."""

from __future__ import annotations

from pathlib import Path

import pytest

from cinefold.core.errors import TmdbNotFoundError
from cinefold.core.models import TmdbMovie
from cinefold.core.settings import Settings


def make_movie(
    tmdb_id: int,
    title: str,
    year: int | None,
    *,
    poster_path: str | None = "/poster.jpg",
    original_title: str | None = None,
) -> TmdbMovie:
    return TmdbMovie(
        tmdb_id=tmdb_id,
        title=title,
        original_title=original_title or title,
        year=year,
        poster_path=poster_path,
        vote_average=7.5,
    )


class FakeTmdb:
    """In-memory stand-in for :class:`cinefold.core.tmdb.TmdbClient`."""

    def __init__(
        self,
        movies: dict[str, list[TmdbMovie]] | None = None,
        directors: dict[int, str] | None = None,
        fail_with: Exception | None = None,
    ) -> None:
        self.movies = {key.casefold(): value for key, value in (movies or {}).items()}
        self.directors = directors or {}
        self.fail_with = fail_with
        self.searches: list[tuple[str, int | None]] = []

    def search_movies(self, title: str, year: int | None = None) -> list[TmdbMovie]:
        self.searches.append((title, year))
        if self.fail_with is not None:
            raise self.fail_with
        return list(self.movies.get(title.casefold(), []))

    def get_director(self, movie_id: int) -> str | None:
        if self.fail_with is not None:
            raise self.fail_with
        return self.directors.get(movie_id)

    def get_movie(self, movie_id: int) -> TmdbMovie:
        if self.fail_with is not None:
            raise self.fail_with
        for movies in self.movies.values():
            for movie in movies:
                if movie.tmdb_id == movie_id:
                    return movie
        raise TmdbNotFoundError(f"TMDb has no movie with id {movie_id}.")


def write_media(folder: Path, name: str, content: str = "video") -> Path:
    path = folder / name
    path.write_text(content, encoding="utf-8")
    return path


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(tmdb_api_key="test-key", language="en-US")
