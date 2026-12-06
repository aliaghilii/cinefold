"""Manual TMDb matching, shared by the GUI dialog and the CLI.

The planner picks a movie for every file; these helpers let the user replace
that pick with one TMDb result, either from a search or from a pasted movie id
or link. Nothing here touches the filesystem: re-planning an action only
computes a new folder name and file target.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Protocol

from cinefold.core.errors import CineFoldError, TmdbAuthError, TmdbError, TmdbNotFoundError
from cinefold.core.models import MovieMatch, PlannedAction, PlanStatus, TmdbMovie
from cinefold.core.naming import render_folder_name
from cinefold.core.planner import mark_collision
from cinefold.core.settings import Settings

#: Reason recorded on a row whose TMDb movie the user picked by hand.
MANUAL_REASON = "Matched by hand; tick the row to apply it."
#: How many TMDb results the manual match dialog offers.
MANUAL_RESULT_LIMIT = 8

_TMDB_MOVIE_PATH = re.compile(r"/movie/(\d+)")


@dataclass(frozen=True)
class MatchCandidate:
    """One TMDb search result offered for manual selection."""

    movie: TmdbMovie
    director: str | None = None


class TmdbBrowser(Protocol):
    """The TMDb operations manual matching needs."""

    def search_movies(self, title: str, year: int | None = None) -> list[TmdbMovie]: ...

    def get_director(self, movie_id: int) -> str | None: ...

    def get_movie(self, movie_id: int) -> TmdbMovie: ...


def _director_or_none(tmdb: TmdbBrowser, movie_id: int) -> str | None:
    """Return a director without failing the whole lookup when TMDb is partial."""
    try:
        return tmdb.get_director(movie_id)
    except TmdbAuthError:
        raise
    except TmdbError:
        return None


def search_candidates(
    tmdb: TmdbBrowser,
    title: str,
    year: int | None = None,
    *,
    limit: int = MANUAL_RESULT_LIMIT,
) -> list[MatchCandidate]:
    """Search TMDb for *title* and return at most *limit* candidates.

    A year filter is retried without the year when it finds nothing, matching
    the planner's behaviour. A missing director or a failed credits call only
    leaves that field empty; an invalid API key is still raised.
    """
    query = (title or "").strip()
    if not query:
        return []
    movies = tmdb.search_movies(query, year)
    if not movies and year is not None:
        movies = tmdb.search_movies(query)
    unique: list[TmdbMovie] = []
    seen: set[int] = set()
    for movie in movies:
        if movie.tmdb_id in seen:
            continue
        seen.add(movie.tmdb_id)
        unique.append(movie)
        if len(unique) >= limit:
            break
    return [
        MatchCandidate(movie=movie, director=_director_or_none(tmdb, movie.tmdb_id))
        for movie in unique
    ]


def parse_tmdb_input(text: str) -> int | None:
    """Return the movie id in *text* (a bare id or a TMDb link), else None."""
    value = (text or "").strip()
    if not value:
        return None
    if value.isdigit():
        movie_id = int(value)
        return movie_id if movie_id > 0 else None
    found = _TMDB_MOVIE_PATH.search(value)
    if found is None:
        return None
    movie_id = int(found.group(1))
    return movie_id if movie_id > 0 else None


def lookup_movie_input(tmdb: TmdbBrowser, text: str) -> MatchCandidate:
    """Load a single movie from a pasted TMDb id or link.

    Raises :class:`CineFoldError` with a message meant for the user when the
    text is not an id, the id does not exist, or TMDb cannot be reached.
    """
    movie_id = parse_tmdb_input(text)
    if movie_id is None:
        raise CineFoldError(
            "Enter a TMDb movie id or a themoviedb.org movie link, for example 10719."
        )
    try:
        movie = tmdb.get_movie(movie_id)
    except TmdbAuthError:
        raise
    except TmdbNotFoundError as exc:
        raise CineFoldError(f"TMDb has no movie with id {movie_id}.") from exc
    except TmdbError as exc:
        raise CineFoldError(f"TMDb id {movie_id} could not be loaded: {exc}") from exc
    return MatchCandidate(movie=movie, director=_director_or_none(tmdb, movie.tmdb_id))


def apply_manual_match(
    action: PlannedAction,
    settings: Settings,
    movie: TmdbMovie,
    director: str | None = None,
    *,
    reason: str = MANUAL_REASON,
) -> PlannedAction:
    """Return *action* re-planned around *movie*, ready but not selected.

    The folder name is rendered again from the template, and the movie record
    carries the poster the executor uses for the folder icon. The result is a
    new action; the caller decides whether to tick it.
    """
    folder_name = render_folder_name(
        settings.folder_template,
        title=movie.title,
        director=director,
        year=movie.year,
        original_title=movie.original_title,
        tmdb_id=movie.tmdb_id,
    )
    folder = action.media.path.parent / folder_name
    updated = replace(
        action,
        folder=folder,
        target=folder / action.media.path.name,
        folder_name=folder_name,
        status=PlanStatus.READY,
        reason=reason,
        match=MovieMatch(movie=movie, director=director, score=1.0, reason=reason),
        manual=True,
    )
    if folder_name in ("", "Untitled"):
        updated.status = PlanStatus.ERROR
        updated.reason = "The folder name template produced an empty name."
        return updated
    return mark_collision(updated)
