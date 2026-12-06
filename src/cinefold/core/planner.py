"""Build a reviewable plan from scanned files.

Every file is parsed, looked up on TMDb, scored, and checked for collisions.
Anything uncertain is marked ``REVIEW`` and is not applied unless the user
approves it explicitly.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Protocol

from cinefold.core.errors import TmdbAuthError, TmdbError
from cinefold.core.models import (
    MediaFile,
    MediaKind,
    MovieMatch,
    PlannedAction,
    PlanStatus,
    TmdbMovie,
)
from cinefold.core.naming import (
    render_episode_filename,
    render_folder_name,
    render_season_folder_name,
)
from cinefold.core.paths import find_sidecars, path_exists
from cinefold.core.scanner import scan_folder
from cinefold.core.settings import Settings

#: Minimum score for a TMDb match to be applied without review.
ACCEPT_SCORE = 0.85
#: Two candidates this close to each other are considered ambiguous.
AMBIGUITY_MARGIN = 0.05
#: Parsed names below this confidence are always reviewed by hand.
MIN_PARSE_CONFIDENCE = 0.5

_PUNCTUATION = re.compile(r"[^\w\s]", re.UNICODE)
_SPACES = re.compile(r"\s+")

#: Called after every planned file: ``(done, total, file name)``.
ProgressCallback = Callable[[int, int, str], None]
#: Polled before every file; returning True stops planning.
CancelCheck = Callable[[], bool]


class TmdbLookup(Protocol):
    """The TMDb operations the planner needs."""

    def search_movies(self, title: str, year: int | None = None) -> list[TmdbMovie]: ...

    def get_director(self, movie_id: int) -> str | None: ...

    def search_tv(self, title: str, year: int | None = None) -> list[Any]: ...

    def get_tv(self, show_id: int) -> Any: ...

    def get_season(self, show_id: int, season_number: int) -> Any: ...


@dataclass
class _Resolution:
    movie: TmdbMovie | None = None
    director: str | None = None
    score: float = 0.0
    ambiguous: bool = False
    reason: str = ""


def _normalize(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold().replace("&", " and "))
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = text.replace("_", " ")
    text = _PUNCTUATION.sub(" ", text)
    return _SPACES.sub(" ", text).strip()


def _similarity(left: str, right: str) -> float:
    first, second = _normalize(left), _normalize(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return SequenceMatcher(None, first, second).ratio()


def _score_candidate(title: str, year: int | None, movie: TmdbMovie) -> float:
    """Score how well *movie* matches a parsed title and year (0..1)."""
    score = _similarity(title, movie.title)
    if movie.original_title:
        score = max(score, _similarity(title, movie.original_title))
    if year is not None and movie.year is not None:
        if movie.year == year:
            score += 0.15
        elif str(year) in movie.title:
            # "2001 A Space Odyssey": the number is part of the title.
            score += 0.05
        elif abs(movie.year - year) <= 1:
            score += 0.05
        else:
            score -= 0.25
    return max(0.0, min(1.0, score))


def _resolve(media: MediaFile, tmdb: TmdbLookup) -> _Resolution:
    parsed = media.parsed
    candidates = tmdb.search_movies(parsed.title, parsed.year)
    if not candidates and parsed.year is not None:
        candidates = tmdb.search_movies(parsed.title)
    if not candidates:
        return _Resolution(reason="No TMDb match was found.")

    ranked = sorted(
        ((_score_candidate(parsed.title, parsed.year, movie), movie) for movie in candidates),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best_score, best_movie = ranked[0]
    ambiguous = False
    reason = ""
    if len(ranked) > 1:
        runner_score, runner_movie = ranked[1]
        if (
            best_score - runner_score < AMBIGUITY_MARGIN
            and runner_movie.tmdb_id != best_movie.tmdb_id
        ):
            ambiguous = True
            runner_year = runner_movie.year or "?"
            best_year = best_movie.year or "?"
            reason = (
                f"Two TMDb movies are equally plausible: "
                f"{best_movie.title} ({best_year}) and {runner_movie.title} ({runner_year})."
            )

    director: str | None = None
    try:
        director = tmdb.get_director(best_movie.tmdb_id)
    except TmdbAuthError:
        raise
    except TmdbError:
        director = None

    return _Resolution(
        movie=best_movie,
        director=director,
        score=best_score,
        ambiguous=ambiguous,
        reason=reason,
    )


def _show_cache(tmdb: TmdbLookup) -> dict:
    cache = getattr(tmdb, "_cinefold_show_cache", None)
    if not isinstance(cache, dict):
        cache = {}
    import contextlib

    with contextlib.suppress(Exception):
        tmdb._cinefold_show_cache = cache
    return cache


def _season_cache(tmdb: TmdbLookup) -> dict:
    cache = getattr(tmdb, "_cinefold_season_cache", None)
    if not isinstance(cache, dict):
        cache = {}
    import contextlib

    with contextlib.suppress(Exception):
        tmdb._cinefold_season_cache = cache
    return cache


def _resolve_show(media: MediaFile, settings: Settings, tmdb: TmdbLookup):
    parsed = media.parsed
    cache = _show_cache(tmdb)
    key = (parsed.title.casefold(), parsed.year)
    if key in cache:
        return cache[key]
    try:
        candidates = tmdb.search_tv(parsed.title, parsed.year)
    except Exception:  # noqa: BLE001
        candidates = []
    if not candidates and parsed.year is not None:
        try:
            candidates = tmdb.search_tv(parsed.title)
        except Exception:  # noqa: BLE001
            candidates = []
    if not candidates:
        result = (None, None, 0.0, False, "No TMDb match was found.", None)
        cache[key] = result
        return result

    ranked = sorted(
        ((_similarity(parsed.title, getattr(show, "title", "")), show) for show in candidates),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best_score, best_show = ranked[0]
    # Also consider original_title.
    for score, show in ranked:
        original = getattr(show, "original_title", None)
        if original:
            candidate_score = _similarity(parsed.title, original)
            if candidate_score > score:
                # reorder not needed; just adjust best if this is best_show
                pass
    # Recompute best considering original titles.
    best_score = 0.0
    best_show = ranked[0][1]
    for show in candidates:
        score = _similarity(parsed.title, getattr(show, "title", ""))
        original = getattr(show, "original_title", None)
        if original:
            score = max(score, _similarity(parsed.title, original))
        if score > best_score:
            best_score = score
            best_show = show
    ambiguous = False
    reason = ""
    # ambiguity check
    scores = []
    for show in candidates:
        score = _similarity(parsed.title, getattr(show, "title", ""))
        original = getattr(show, "original_title", None)
        if original:
            score = max(score, _similarity(parsed.title, original))
        scores.append((score, show))
    scores.sort(key=lambda p: p[0], reverse=True)
    if (
        len(scores) > 1
        and scores[0][0] - scores[1][0] < AMBIGUITY_MARGIN
        and getattr(scores[1][1], "tmdb_id", None) != getattr(scores[0][1], "tmdb_id", None)
    ):
        ambiguous = True
        reason = (
            f"Two TMDb shows are equally plausible: "
            f"{getattr(scores[0][1], 'title', '?')} and {getattr(scores[1][1], 'title', '?')}."
        )
    best_score = scores[0][0]
    best_show = scores[0][1]

    # year bonus
    show_year = getattr(best_show, "year", None)
    if parsed.year is not None and show_year is not None:
        if show_year == parsed.year:
            best_score = min(1.0, best_score + 0.15)
        elif abs(show_year - parsed.year) <= 1:
            best_score = min(1.0, best_score + 0.05)
        else:
            best_score = max(0.0, best_score - 0.25)

    # get full show
    show_id = getattr(best_show, "tmdb_id", None)
    full_show = best_show
    try:
        full_show = tmdb.get_tv(show_id)
    except Exception:  # noqa: BLE001
        full_show = best_show

    result = (best_show, full_show, best_score, ambiguous, reason, show_id)
    cache[key] = result
    return result


def _get_season_cached(tmdb: TmdbLookup, show_id: int, season_number: int):
    cache = _season_cache(tmdb)
    key = (show_id, season_number)
    if key in cache:
        return cache[key]
    try:
        season = tmdb.get_season(show_id, season_number)
    except Exception:  # noqa: BLE001
        season = None
    cache[key] = season
    return season


def plan_file(media: MediaFile, settings: Settings, tmdb: TmdbLookup) -> PlannedAction:
    """Build the planned action for a single file."""
    parsed = media.parsed
    root = media.path.parent
    sidecars = find_sidecars(media.path)

    if getattr(media, "kind", None) == MediaKind.EPISODE or parsed.media_kind == MediaKind.EPISODE:
        return _plan_episode(media, settings, tmdb, parsed, root, sidecars)

    fallback_folder_name = render_folder_name(
        settings.folder_template, title=parsed.title, year=parsed.year
    )

    if not parsed.title.strip():
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.ERROR,
            reason="No usable title could be read from the file name.",
            sidecars=sidecars,
        )

    try:
        resolution = _resolve(media, tmdb)
    except TmdbAuthError:
        raise
    except TmdbError as exc:
        return PlannedAction(
            media=media,
            folder=root / fallback_folder_name,
            target=root / fallback_folder_name / media.path.name,
            folder_name=fallback_folder_name,
            status=PlanStatus.ERROR,
            reason=str(exc),
            sidecars=sidecars,
        )

    if resolution.movie is None:
        action = PlannedAction(
            media=media,
            folder=root / fallback_folder_name,
            target=root / fallback_folder_name / media.path.name,
            folder_name=fallback_folder_name,
            status=PlanStatus.ERROR,
            reason=resolution.reason,
            sidecars=sidecars,
        )
        return mark_collision(action)

    movie = resolution.movie
    match = MovieMatch(
        movie=movie,
        director=resolution.director,
        score=resolution.score,
        ambiguous=resolution.ambiguous,
        reason=resolution.reason,
    )
    folder_name = render_folder_name(
        settings.folder_template,
        title=movie.title,
        director=match.director,
        year=movie.year,
        original_title=movie.original_title,
        tmdb_id=movie.tmdb_id,
    )
    folder = root / folder_name
    action = PlannedAction(
        media=media,
        folder=folder,
        target=folder / media.path.name,
        folder_name=folder_name,
        status=PlanStatus.READY,
        match=match,
        sidecars=sidecars,
    )

    if folder_name in ("", "Untitled"):
        action.status = PlanStatus.ERROR
        action.reason = "The folder name template produced an empty name."
    elif parsed.confidence < MIN_PARSE_CONFIDENCE:
        action.status = PlanStatus.REVIEW
        action.reason = "The file name is hard to parse; check the match before applying."
    elif resolution.ambiguous:
        action.status = PlanStatus.REVIEW
        action.reason = resolution.reason
    elif resolution.score < ACCEPT_SCORE:
        action.status = PlanStatus.REVIEW
        action.reason = (
            f"Low TMDb confidence ({resolution.score:.2f}); check the match before applying."
        )
    elif "{director}" in settings.folder_template and not match.director:
        action.status = PlanStatus.REVIEW
        action.reason = "TMDb has no director for this movie; the folder name is incomplete."

    return mark_collision(action)


def mark_collision(action: PlannedAction) -> PlannedAction:
    """Turn *action* into a skip when its target already exists."""
    if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
        return action
    is_episode = (
        getattr(action.media, "kind", None) == MediaKind.EPISODE
        or getattr(action.media.parsed, "media_kind", None) == MediaKind.EPISODE
    )
    # Idempotency: a file already in its planned location is not a change.
    try:
        if action.source.resolve() == action.target.resolve() and path_exists(action.target):
            action.status = PlanStatus.SKIP
            action.reason = "The file is already in the target location."
            return action
    except OSError:
        pass
    if not is_episode and path_exists(action.folder):
        action.status = PlanStatus.SKIP
        action.reason = "The target folder already exists; it was left untouched."
    elif path_exists(action.target):
        action.status = PlanStatus.SKIP
        action.reason = "A file with that name already exists in the target folder."
    else:
        for sidecar in action.sidecars:
            sidecar_target = action.folder / sidecar.name
            if path_exists(sidecar_target):
                action.status = PlanStatus.SKIP
                action.reason = "A subtitle with that name already exists in the target folder."
                break
    return action


def build_plan(
    files: list[MediaFile],
    settings: Settings,
    tmdb: TmdbLookup,
    *,
    on_progress: ProgressCallback | None = None,
    cancelled: CancelCheck | None = None,
) -> list[PlannedAction]:
    """Plan every file, then demote duplicates of the same target folder.

    ``on_progress`` and ``cancelled`` let a GUI report progress and stop early
    without touching any file; planning itself is read-only.
    """
    actions: list[PlannedAction] = []
    total = len(files)
    for index, media in enumerate(files):
        if cancelled is not None and cancelled():
            break
        actions.append(plan_file(media, settings, tmdb))
        if on_progress is not None:
            on_progress(index + 1, total, media.path.name)

    seen: dict[str, PlannedAction] = {}
    for action in actions:
        if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
            continue
        is_episode = (
            getattr(action.media, "kind", None) == MediaKind.EPISODE
            or getattr(action.media.parsed, "media_kind", None) == MediaKind.EPISODE
        )
        if is_episode:
            # Episodes legitimately share a season folder.
            continue
        key = str(action.folder).casefold()
        if key in seen:
            action.status = PlanStatus.SKIP
            action.reason = (
                "Another file in this batch would create the same folder "
                f"({seen[key].source.name})."
            )
        else:
            seen[key] = action
    return actions


def plan_folder(root: Path, settings: Settings, tmdb: TmdbLookup) -> list[PlannedAction]:
    """Scan *root* and build a plan for it."""
    return build_plan(scan_folder(root), settings, tmdb)


def summarize(actions: list[PlannedAction]) -> dict[str, int]:
    """Count actions per status, including zeroes."""
    counts = {status.value: 0 for status in PlanStatus}
    for action in actions:
        counts[action.status.value] += 1
    return counts


def _plan_episode(media, settings, tmdb, parsed, root, sidecars) -> PlannedAction:
    import re as _re

    parent = media.path.parent
    if _re.match(r"Season\s*\d+", parent.name, _re.IGNORECASE):
        root = parent.parent.parent if parent.parent.parent.exists() else parent
    else:
        root = parent
    rename = getattr(settings, "rename_episode_files", getattr(settings, "rename_episodes", True))
    series_template = getattr(settings, "series_folder_template", "{title} ({year})")
    season_template = getattr(
        settings,
        "season_folder_template",
        getattr(settings, "season_folder_format", "Season {season}"),
    )

    ext = media.path.suffix
    original_name = media.path.name

    if not parsed.title.strip():
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.ERROR,
            reason="No usable title could be read from the file name.",
            sidecars=sidecars,
        )

    if parsed.season is None or not parsed.episodes:
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.REVIEW,
            reason=(
                "Absolute or date-based numbering is not supported automatically; review manually."
            ),
            sidecars=sidecars,
        )
    if getattr(parsed, "absolute", False):
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.REVIEW,
            reason="Absolute or anime-style numbering is flagged for review.",
            sidecars=sidecars,
        )

    best_show, full_show, best_score, ambiguous, reason, show_id = _resolve_show(
        media, settings, tmdb
    )

    if best_show is None:
        action = PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.ERROR,
            reason=reason or "No TMDb match was found.",
            sidecars=sidecars,
        )
        return mark_collision(action)

    show_title = getattr(full_show, "title", None) or getattr(best_show, "title", parsed.title)
    show_year = getattr(full_show, "year", None)
    if show_year is None:
        show_year = getattr(best_show, "year", None)
    show_poster = getattr(full_show, "poster_path", None)
    if show_poster is None:
        show_poster = getattr(best_show, "poster_path", None)

    show_tmdb_id = getattr(full_show, "tmdb_id", None)
    if show_tmdb_id is None:
        show_tmdb_id = getattr(best_show, "tmdb_id", None)

    # cross-check episode exists
    season_number = parsed.season
    season = _get_season_cached(tmdb, show_tmdb_id, season_number)
    season_poster = None
    episode_exists = False
    season_episodes = []
    if season is not None:
        season_poster = getattr(season, "poster_path", None)
        season_episodes = getattr(season, "episodes", []) or []
        episode_numbers = set(parsed.episodes)
        available = {getattr(ep, "episode", None) for ep in season_episodes}
        if episode_numbers and episode_numbers.issubset({e for e in available if e is not None}):
            episode_exists = True
    if season is None or not episode_exists:
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.REVIEW,
            reason="The episode number does not exist in TMDb for that season.",
            sidecars=sidecars,
        )

    if ambiguous:
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.REVIEW,
            reason=reason,
            sidecars=sidecars,
        )
    if best_score < ACCEPT_SCORE:
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.REVIEW,
            reason=f"Low TMDb confidence ({best_score:.2f}); check the match before applying.",
            sidecars=sidecars,
        )

    show_match = MovieMatch(
        movie=TmdbMovie(
            tmdb_id=show_tmdb_id,
            title=show_title,
            original_title=getattr(full_show, "original_title", None)
            or getattr(best_show, "original_title", None),
            year=show_year,
            poster_path=show_poster,
        ),
        director=None,
        score=best_score,
        ambiguous=ambiguous,
        reason=reason,
    )

    season_poster_path = season_poster or show_poster
    season_match = MovieMatch(
        movie=TmdbMovie(
            tmdb_id=show_tmdb_id,
            title=show_title,
            original_title=getattr(full_show, "original_title", None)
            or getattr(best_show, "original_title", None),
            year=show_year,
            poster_path=season_poster_path,
        ),
        director=None,
        score=best_score,
    )

    show_folder_name = render_folder_name(
        series_template,
        title=show_title,
        year=show_year,
        original_title=getattr(full_show, "original_title", None)
        or getattr(best_show, "original_title", None),
        tmdb_id=show_tmdb_id,
    )
    show_folder = root / show_folder_name
    season_folder_name = render_season_folder_name(season_template, season_number)
    season_folder = show_folder / season_folder_name

    # episode titles
    title_map = {getattr(ep, "episode", None): getattr(ep, "title", None) for ep in season_episodes}
    episode_titles = [title_map.get(ep) for ep in parsed.episodes]
    # Prefer TMDb episode titles; fall back to the parsed title only when missing.
    episode_titles = [
        (t if t else parsed.episode_title) if len(parsed.episodes) == 1 else t
        for t in episode_titles
    ]
    if not episode_titles:
        episode_titles = [parsed.episode_title]

    new_name = render_episode_filename(
        show_title,
        season_number,
        parsed.episodes,
        episode_titles[0] if len(episode_titles) == 1 else None,
        ext,
        rename=rename,
        original_name=original_name,
        episode_titles=episode_titles,
    )
    if not rename:
        new_name = original_name

    action = PlannedAction(
        media=media,
        folder=season_folder,
        target=season_folder / new_name,
        folder_name=season_folder_name,
        status=PlanStatus.READY,
        match=season_match,
        show_match=show_match,
        season_poster_path=season_poster_path,
        sidecars=sidecars,
        season_number=season_number,
        episode_numbers=parsed.episodes,
    )
    action.show_folder = show_folder

    if show_folder_name in ("", "Untitled"):
        action.status = PlanStatus.ERROR
        action.reason = "The folder name template produced an empty name."
    elif parsed.confidence < MIN_PARSE_CONFIDENCE:
        action.status = PlanStatus.REVIEW
        action.reason = "The file name is hard to parse; check the match before applying."
    elif not rename:
        pass

    return mark_collision(action)
