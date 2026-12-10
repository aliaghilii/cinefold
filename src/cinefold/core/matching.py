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

from cinefold.core.cinemeta import CinemetaClient, id_for_imdb
from cinefold.core.errors import CineFoldError, TmdbAuthError, TmdbError, TmdbNotFoundError
from cinefold.core.models import MatchTier, MovieMatch, PlannedAction, PlanStatus, TmdbMovie
from cinefold.core.naming import detect_quality_tag, render_folder_name, render_movie_filename
from cinefold.core.paths import SUBTITLE_EXTENSIONS
from cinefold.core.planner import _attach_unit, _options, mark_collision, replan_show_group
from cinefold.core.settings import Settings
from cinefold.core.subtitles import parse_subtitle_name, target_name_for

#: Reason recorded on a row whose TMDb movie the user picked by hand.
MANUAL_REASON = "Matched by hand; tick the row to apply it."
#: How many TMDb results the manual match dialog offers.
MANUAL_RESULT_LIMIT = 8

_TMDB_MOVIE_PATH = re.compile(r"/movie/(\d+)")
_TMDB_TV_PATH = re.compile(r"/tv/(\d+)")
_IMDB_TITLE_PATH = re.compile(r"/title/(tt\d{7,10})", re.IGNORECASE)
_IMDB_ID = re.compile(r"\b(tt\d{7,10})\b", re.IGNORECASE)


def _uses_imdb_ids(tmdb: Any) -> bool:
    """True when *tmdb* is a provider keyed on IMDb ids (Cinemeta)."""
    return isinstance(tmdb, CinemetaClient)


def _provider_name(tmdb: Any) -> str:
    return "Cinemeta" if _uses_imdb_ids(tmdb) else "TMDb"


@dataclass(frozen=True)
class MatchCandidate:
    """One TMDb search result offered for manual selection."""

    movie: TmdbMovie
    director: str | None = None
    #: TV only: origin countries and season count shown in the picker.
    countries: tuple[str, ...] = ()
    seasons: int | None = None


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


def parse_imdb_input(text: str) -> int | None:
    """Return the numeric id for an IMDb id or link (``tt0068646``)."""
    value = (text or "").strip()
    if not value:
        return None
    found = _IMDB_TITLE_PATH.search(value) or _IMDB_ID.search(value)
    if found is None:
        return None
    movie_id = id_for_imdb(found.group(1))
    return movie_id if movie_id > 0 else None


def parse_movie_input(tmdb: Any, text: str) -> int | None:
    """Parse a pasted movie id or link for the provider in *tmdb*."""
    return parse_imdb_input(text) if _uses_imdb_ids(tmdb) else parse_tmdb_input(text)


def lookup_movie_input(tmdb: TmdbBrowser, text: str) -> MatchCandidate:
    """Load a single movie from a pasted TMDb id or link.

    Raises :class:`CineFoldError` with a message meant for the user when the
    text is not an id, the id does not exist, or TMDb cannot be reached.
    """
    movie_id = parse_movie_input(tmdb, text)
    if movie_id is None:
        if _uses_imdb_ids(tmdb):
            raise CineFoldError(
                "Enter an IMDb movie id or link, for example tt0068646 "
                "or imdb.com/title/tt0068646."
            )
        raise CineFoldError(
            "Enter a TMDb movie id or a themoviedb.org movie link, for example 10719."
        )
    try:
        movie = tmdb.get_movie(movie_id)
    except TmdbAuthError:
        raise
    except TmdbNotFoundError as exc:
        raise CineFoldError(
            f"{_provider_name(tmdb)} has no movie with id {movie_id}."
        ) from exc
    except TmdbError as exc:
        raise CineFoldError(
            f"{_provider_name(tmdb)} id {movie_id} could not be loaded: {exc}"
        ) from exc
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
        imdb_id=getattr(movie, "imdb_id", None),
    )
    options = _options(settings)
    root = action.media.library_root or action.media.path.parent
    if options.move and options.separate_library:
        from cinefold.core.naming import sanitize_folder_name
        from cinefold.core.planner import _separate_root_for

        bucket = sanitize_folder_name(
            str(getattr(settings, "movies_folder_name", "Movies") or "Movies")
        )
        folder = _separate_root_for(settings, root) / bucket / folder_name
    else:
        folder = action.media.path.parent / folder_name
    if options.rename:
        quality = (
            detect_quality_tag(action.media.path.name, action.media.path)
            if options.quality_tag
            else None
        )
        target_name = render_movie_filename(
            movie.title,
            movie.year,
            action.media.path.suffix,
            quality_tag=quality,
            template=getattr(settings, "file_template", "") or None,
        )
    else:
        target_name = action.media.path.name
    updated = replace(
        action,
        folder=folder,
        target=folder / target_name,
        folder_name=folder_name,
        status=PlanStatus.READY,
        reason=reason,
        match=MovieMatch(movie=movie, director=director, score=1.0, reason=reason),
        manual=True,
        tier=MatchTier.HIGH,
        warnings=[],
        candidates=[],
    )
    _attach_unit(updated, settings, options)
    if updated.sidecars:
        taken: set[str] = set()
        for extra in updated.unit_extras:
            if extra.suffix.lower() in SUBTITLE_EXTENSIONS:
                taken.add(extra.name.casefold())
        updated.sidecar_target_names = [
            target_name_for(parse_subtitle_name(s), updated.target, taken)
            if options.rename
            else s.name
            for s in updated.sidecars
        ]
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
        detail = _tv_detail(tmdb, show)
        # Reuse MatchCandidate.movie slot for the show record; director is None for TV.
        movie = TmdbMovie(
            tmdb_id=detail.tmdb_id,
            title=getattr(detail, "title", ""),
            original_title=getattr(detail, "original_title", None),
            year=getattr(detail, "year", None),
            poster_path=getattr(detail, "poster_path", None),
            imdb_id=getattr(detail, "imdb_id", None),
        )
        candidates.append(
            MatchCandidate(
                movie=movie,
                director=None,
                countries=tuple(getattr(detail, "countries", ()) or ()),
                seasons=getattr(detail, "seasons", None),
            )
        )
    return candidates


def _tv_detail(tmdb: Any, show: Any) -> Any:
    """Load the full record so the picker can show country and seasons."""
    if getattr(show, "countries", None) and getattr(show, "seasons", None) is not None:
        return show
    show_id = getattr(show, "tmdb_id", None)
    if show_id is None:
        return show
    try:
        return tmdb.get_tv(show_id)
    except Exception:  # noqa: BLE001 - search results are still usable without detail
        return show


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


def parse_tv_input(tmdb: Any, text: str) -> int | None:
    """Parse a pasted show id or link for the provider in *tmdb*."""
    return parse_imdb_input(text) if _uses_imdb_ids(tmdb) else parse_tmdb_tv_input(text)


def lookup_tv_input(tmdb: Any, text: str) -> MatchCandidate:
    show_id = parse_tv_input(tmdb, text)
    if show_id is None:
        if _uses_imdb_ids(tmdb):
            raise CineFoldError(
                "Enter an IMDb show id or link, for example tt0386676 "
                "or imdb.com/title/tt0386676."
            )
        raise CineFoldError("Enter a TMDb TV id or a themoviedb.org tv link, for example 1396.")
    try:
        show = tmdb.get_tv(show_id)
    except TmdbAuthError:
        raise
    except TmdbNotFoundError as exc:
        raise CineFoldError(
            f"{_provider_name(tmdb)} has no TV show with id {show_id}."
        ) from exc
    except TmdbError as exc:
        raise CineFoldError(
            f"{_provider_name(tmdb)} id {show_id} could not be loaded: {exc}"
        ) from exc
    movie = TmdbMovie(
        tmdb_id=getattr(show, "tmdb_id", show_id),
        title=getattr(show, "title", ""),
        original_title=getattr(show, "original_title", None),
        year=getattr(show, "year", None),
        poster_path=getattr(show, "poster_path", None),
        imdb_id=getattr(show, "imdb_id", None),
    )
    return MatchCandidate(
        movie=movie,
        director=None,
        countries=tuple(getattr(show, "countries", ()) or ()),
        seasons=getattr(show, "seasons", None),
    )


def apply_show_match_to_group(
    actions: list[PlannedAction],
    settings: Settings,
    tmdb: Any,
    show: Any,
    *,
    reason: str = "Matched by hand for the whole show group.",
) -> list[PlannedAction]:
    """Re-plan every episode of one show group around the picked TMDb show."""
    return replan_show_group(actions, settings, tmdb, show, reason=reason)
