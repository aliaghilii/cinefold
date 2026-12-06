"""Manual TMDb matching, shared by the GUI dialog and the CLI.

The planner picks a movie for every file; these helpers let the user replace
that pick with one TMDb result, either from a search or from a pasted movie id
or link. Nothing here touches the filesystem: re-planning an action only
computes a new folder name and file target.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from typing import Any, Protocol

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
_TMDB_TV_PATH = re.compile(r"/tv/(\d+)")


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

    def search_tv(self, title: str, year: int | None = None) -> list[Any]: ...

    def get_tv(self, show_id: int) -> Any: ...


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


def search_tv_candidates(
    tmdb: Any,
    title: str,
    year: int | None = None,
    *,
    limit: int = MANUAL_RESULT_LIMIT,
) -> list[MatchCandidate]:
    query = (title or "").strip()
    if not query:
        return []
    try:
        shows = tmdb.search_tv(query, year)
    except Exception:  # noqa: BLE001
        shows = []
    if not shows and year is not None:
        try:
            shows = tmdb.search_tv(query)
        except Exception:  # noqa: BLE001
            shows = []
    unique: list[Any] = []
    seen: set[int] = set()
    for show in shows:
        show_id = getattr(show, "tmdb_id", None)
        if show_id in seen:
            continue
        seen.add(show_id)
        unique.append(show)
        if len(unique) >= limit:
            break
    candidates: list[MatchCandidate] = []
    for show in unique:
        # Reuse MatchCandidate.movie slot for the show record; director is None for TV.
        movie = TmdbMovie(
            tmdb_id=show.tmdb_id,
            title=getattr(show, "title", ""),
            original_title=getattr(show, "original_title", None),
            year=getattr(show, "year", None),
            poster_path=getattr(show, "poster_path", None),
        )
        candidates.append(MatchCandidate(movie=movie, director=None))
    return candidates


def parse_tmdb_tv_input(text: str) -> int | None:
    value = (text or "").strip()
    if not value:
        return None
    if value.isdigit():
        show_id = int(value)
        return show_id if show_id > 0 else None
    found = _TMDB_TV_PATH.search(value)
    if found is None:
        return None
    show_id = int(found.group(1))
    return show_id if show_id > 0 else None


def lookup_tv_input(tmdb: Any, text: str) -> MatchCandidate:
    show_id = parse_tmdb_tv_input(text)
    if show_id is None:
        raise CineFoldError("Enter a TMDb TV id or a themoviedb.org tv link, for example 1396.")
    try:
        show = tmdb.get_tv(show_id)
    except TmdbAuthError:
        raise
    except TmdbNotFoundError as exc:
        raise CineFoldError(f"TMDb has no TV show with id {show_id}.") from exc
    except TmdbError as exc:
        raise CineFoldError(f"TMDb id {show_id} could not be loaded: {exc}") from exc
    movie = TmdbMovie(
        tmdb_id=getattr(show, "tmdb_id", show_id),
        title=getattr(show, "title", ""),
        original_title=getattr(show, "original_title", None),
        year=getattr(show, "year", None),
        poster_path=getattr(show, "poster_path", None),
    )
    return MatchCandidate(movie=movie, director=None)


def apply_manual_tv_match(
    action: PlannedAction,
    settings: Settings,
    show: Any,
    director: str | None = None,
    *,
    reason: str = MANUAL_REASON,
) -> PlannedAction:
    """Re-plan one episode action around a hand-picked TV show."""
    from cinefold.core.models import TmdbMovie

    show_title = (
        getattr(show, "title", None) or getattr(show, "name", None) or action.media.parsed.title
    )
    show_year = getattr(show, "year", None)
    if show_year is None:
        first_air = getattr(show, "first_air_date", None)
        if isinstance(first_air, str) and len(first_air) >= 4 and first_air[:4].isdigit():
            show_year = int(first_air[:4])
    show_poster = getattr(show, "poster_path", None)
    show_original = getattr(show, "original_title", None) or getattr(show, "original_name", None)
    show_tmdb_id = getattr(show, "tmdb_id", None) or getattr(show, "id", None)

    series_template = getattr(settings, "series_folder_template", "{title} ({year})")
    show_folder_name = render_folder_name(
        series_template,
        title=show_title,
        year=show_year,
        original_title=show_original,
        tmdb_id=show_tmdb_id,
    )
    season_folder_name = action.folder.name
    show_folder = action.media.path.parent / show_folder_name
    season_folder = show_folder / season_folder_name

    movie = TmdbMovie(
        tmdb_id=show_tmdb_id,
        title=show_title,
        original_title=show_original,
        year=show_year,
        poster_path=show_poster,
    )
    match = MovieMatch(movie=movie, director=director, score=1.0, reason=reason)

    updated = replace(
        action,
        folder=season_folder,
        target=season_folder / action.target.name,
        folder_name=season_folder_name,
        status=PlanStatus.READY,
        reason=reason,
        match=match,
        show_match=match,
        season_poster_path=show_poster,
        manual=True,
    )
    updated.show_folder = show_folder
    if show_folder_name in ("", "Untitled"):
        updated.status = PlanStatus.ERROR
        updated.reason = "The folder name template produced an empty name."
        return updated
    return mark_collision(updated)
