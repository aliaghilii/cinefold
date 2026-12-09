"""Build a reviewable plan from scanned files.

Every file is parsed, looked up on TMDb, scored, and checked for collisions.
Anything uncertain is marked ``REVIEW`` and is not applied unless the user
approves it explicitly.

Episodes are planned together: one TMDb show is chosen per show identity, so a
group of files from one show is never split across mismatched TMDb records.
Folders that already exist keep their names, and a correctly organized folder
produces icon-only and folder-rename items instead of moves.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, Protocol

from cinefold.core.errors import TmdbAuthError, TmdbError
from cinefold.core.library import season_number_from_name
from cinefold.core.models import (
    ActionType,
    MatchTier,
    MediaFile,
    MediaKind,
    MovieMatch,
    ParsedName,
    PlannedAction,
    PlanStatus,
    TmdbMovie,
)
from cinefold.core.naming import (
    add_quality_tag,
    detect_quality_tag,
    render_episode_filename,
    render_folder_name,
    render_season_folder_name,
)
from cinefold.core.options import ActionOptions
from cinefold.core.paths import find_sidecars, path_exists
from cinefold.core.settings import Settings, normalize_strictness
from cinefold.core.shows import (
    AMBIGUITY_MARGIN,
    identity_for_media,
    normalize_country,
    resolve_show,
)

#: Minimum score for a TMDb match to be applied without review under Cautious.
ACCEPT_SCORE = 0.85
#: Parsed names below this confidence are always reviewed by hand.
MIN_PARSE_CONFIDENCE = 0.5

#: ``strictness -> (HIGH threshold, MEDIUM threshold)``.
#: Cautious keeps today's behaviour: only scores at or above 0.85 are accepted.
MATCH_THRESHOLDS: dict[str, tuple[float, float]] = {
    "cautious": (ACCEPT_SCORE, ACCEPT_SCORE),
    "balanced": (0.78, 0.62),
    "fast": (0.62, 0.42),
}
#: How many top candidates get TMDb details (runtime, countries, alt titles).
DETAIL_CANDIDATE_LIMIT = 5
#: Runtime counts as a match within the larger of 8 minutes or 10%.
RUNTIME_TOLERANCE_MINUTES = 8
RUNTIME_TOLERANCE_RATIO = 0.10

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
    tier: MatchTier = MatchTier.LOW
    warnings: list[str] | None = None
    candidates: list[dict[str, Any]] | None = None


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


def runtime_matches(duration: int, runtime: int) -> bool:
    """Return True when two runtimes agree within the matching tolerance."""
    tolerance = max(RUNTIME_TOLERANCE_MINUTES, round(runtime * RUNTIME_TOLERANCE_RATIO))
    return abs(runtime - duration) <= tolerance


def _score_candidate(
    title: str,
    year: int | None,
    movie: TmdbMovie,
    *,
    country: str | None = None,
    duration: int | None = None,
) -> float:
    """Score how well *movie* matches a parsed title and the available hints.

    Title similarity is the base. A year match dominates a title collision,
    while runtime and country are soft signals: they help break a tie and can
    lower a score, but they never filter a candidate out.
    """
    candidates = [movie.title, movie.original_title, *movie.alternative_titles]
    score = max((_similarity(title, value) for value in candidates if value), default=0.0)
    if year is not None and movie.year is not None:
        if movie.year == year:
            score += 0.20
        elif str(year) in movie.title:
            # "2001 A Space Odyssey": the number is part of the title.
            score += 0.05
        elif abs(movie.year - year) <= 1:
            score += 0.05
        else:
            score -= 0.35
    hint = normalize_country(country)
    if hint and movie.countries:
        score += 0.10 if hint in movie.countries else -0.08
    if duration is not None and movie.runtime:
        score += 0.08 if runtime_matches(duration, movie.runtime) else -0.08
    return max(0.0, min(1.0, score))


def thresholds_for(settings: Settings) -> tuple[float, float]:
    """Return the ``(HIGH, MEDIUM)`` score thresholds for *settings*."""
    name = normalize_strictness(getattr(settings, "matching_strictness", "balanced"))
    return MATCH_THRESHOLDS[name]


def _tier_for(
    score: float,
    *,
    ambiguous: bool,
    parse_confidence: float,
    warnings: list[str],
    settings: Settings,
) -> MatchTier:
    """Map a score and its warnings to a confidence tier."""
    high, medium = thresholds_for(settings)
    if ambiguous or parse_confidence < MIN_PARSE_CONFIDENCE or score < medium:
        return MatchTier.LOW
    if warnings or score < high:
        return MatchTier.MEDIUM
    return MatchTier.HIGH


def _context_year(media: MediaFile) -> int | None:
    """Return the year from the file name or the folder that holds it."""
    if media.parsed.year is not None:
        return media.parsed.year
    folder = media.path.parent
    library_root = media.library_root
    if library_root is None or folder == library_root:
        # Without a known scan root, a parent folder name is not a safe year hint.
        return None
    from cinefold.core.library import folder_hint

    _, hint_year = folder_hint(folder)
    return hint_year


def _probe_duration(media: MediaFile) -> int | None:
    """Read the file's duration, returning None when it is unknown."""
    from cinefold.core.media_probe import probe_duration_minutes

    try:
        return probe_duration_minutes(media.path)
    except Exception:  # noqa: BLE001 - a probe must never break planning
        return None


def _detail_cache(tmdb: TmdbLookup) -> dict[int, TmdbMovie]:
    """Return a per-client cache of enriched TMDb movie records."""
    cache = getattr(tmdb, "_cinefold_movie_detail_cache", None)
    if not isinstance(cache, dict):
        cache = {}
        import contextlib

        with contextlib.suppress(Exception):
            tmdb._cinefold_movie_detail_cache = cache
    return cache


def _enrich_movie(tmdb: TmdbLookup, movie: TmdbMovie) -> TmdbMovie:
    """Load runtime, countries and alternative titles for one candidate.

    Only the top few candidates are enriched, and every failure (auth aside)
    silently falls back to the search record. Alternative titles are requested
    lazily and cached with the same client.
    """
    cache = _detail_cache(tmdb)
    if movie.tmdb_id in cache:
        return cache[movie.tmdb_id]

    detail = movie
    get_movie = getattr(tmdb, "get_movie", None)
    if callable(get_movie):
        try:
            detail = get_movie(movie.tmdb_id)
        except TmdbAuthError:
            raise
        except TmdbError:
            detail = movie

    titles: tuple[str, ...] = detail.alternative_titles or movie.alternative_titles

    enriched = replace(
        movie,
        title=detail.title or movie.title,
        original_title=detail.original_title or movie.original_title,
        year=detail.year if detail.year is not None else movie.year,
        poster_path=detail.poster_path or movie.poster_path,
        runtime=detail.runtime or movie.runtime,
        countries=detail.countries or movie.countries,
        alternative_titles=titles,
    )
    cache[movie.tmdb_id] = enriched
    return enriched


def _hint_key(
    movie: TmdbMovie,
    year: int | None,
    country: str | None,
    duration: int | None,
) -> tuple[int, ...]:
    """Return a tie-breaking key so saturated scores still prefer the right film.

    Two remakes can both score 1.0; the year, runtime and country hits decide
    which one is actually picked, and rows with identical hints stay ambiguous.
    """
    year_hit = year is not None and movie.year == year
    year_near = year is not None and movie.year is not None and abs(movie.year - year) <= 1
    runtime_hit = (
        duration is not None
        and movie.runtime is not None
        and runtime_matches(duration, movie.runtime)
    )
    runtime_miss = (
        duration is not None
        and movie.runtime is not None
        and not runtime_matches(duration, movie.runtime)
    )
    hint = normalize_country(country)
    country_hit = bool(hint and movie.countries and hint in movie.countries)
    country_miss = bool(hint and movie.countries and hint not in movie.countries)
    return (
        int(year_hit),
        int(year_near),
        int(runtime_hit),
        int(country_hit),
        int(not runtime_miss),
        int(not country_miss),
    )


def _candidate_dict(
    movie: TmdbMovie,
    *,
    score: float,
    director: str | None = None,
) -> dict[str, Any]:
    """Return the JSON-ready candidate the alternatives picker shows."""
    return {
        "tmdb_id": movie.tmdb_id,
        "title": movie.title,
        "year": movie.year,
        "director": director,
        "countries": list(movie.countries),
        "runtime": movie.runtime,
        "seasons": None,
        "poster_path": movie.poster_path,
        "score": round(score, 3),
    }


def _same_title(movie: TmdbMovie, wanted: str) -> bool:
    target = _normalize(wanted)
    if not target:
        return False
    titles = [movie.title, movie.original_title, *movie.alternative_titles]
    return any(_normalize(value) == target for value in titles if value)


def _resolve(media: MediaFile, tmdb: TmdbLookup, settings: Settings) -> _Resolution:
    parsed = media.parsed
    year = _context_year(media)
    # Only read the duration when the name has no year: that is the case runtime
    # was added for, and it keeps a scan from opening every file needlessly.
    duration = _probe_duration(media) if year is None else None

    candidates = tmdb.search_movies(parsed.title, year)
    if not candidates and year is not None:
        candidates = tmdb.search_movies(parsed.title)
    if not candidates:
        return _Resolution(reason="No TMDb match was found.")

    seen: set[int] = set()
    unique: list[TmdbMovie] = []
    for movie in candidates:
        if movie.tmdb_id in seen:
            continue
        seen.add(movie.tmdb_id)
        unique.append(movie)

    initial = sorted(
        (
            (
                _score_candidate(
                    parsed.title, year, movie, country=parsed.country, duration=duration
                ),
                _hint_key(movie, year, parsed.country, duration),
                movie,
            )
            for movie in unique
        ),
        key=lambda item: (item[0], item[1]),
        reverse=True,
    )

    # Load details only for the few candidates that could still win.
    enriched: list[tuple[float, tuple[int, ...], TmdbMovie]] = []
    for _score, _hint, movie in initial[:DETAIL_CANDIDATE_LIMIT]:
        detailed = _enrich_movie(tmdb, movie)
        enriched.append(
            (
                _score_candidate(
                    parsed.title,
                    year,
                    detailed,
                    country=parsed.country,
                    duration=duration,
                ),
                _hint_key(detailed, year, parsed.country, duration),
                detailed,
            )
        )
    ranked = sorted(
        enriched + initial[DETAIL_CANDIDATE_LIMIT:],
        key=lambda item: (item[0], item[1]),
        reverse=True,
    )

    best_score, best_hint, best_movie = ranked[0]
    ambiguous = False
    reason = ""
    if len(ranked) > 1:
        runner_score, runner_hint, runner_movie = ranked[1]
        if (
            best_score - runner_score < AMBIGUITY_MARGIN
            and best_hint == runner_hint
            and runner_movie.tmdb_id != best_movie.tmdb_id
        ):
            ambiguous = True
            runner_year = runner_movie.year or "?"
            best_year = best_movie.year or "?"
            reason = (
                f"Two TMDb movies are equally plausible: "
                f"{best_movie.title} ({best_year}) and {runner_movie.title} ({runner_year})."
            )

    warnings: list[str] = []
    collisions = [movie for _score, _hint, movie in ranked if _same_title(movie, parsed.title)]
    if len(collisions) > 1:
        basis: list[str] = []
        if year is not None and best_movie.year == year:
            basis.append("year")
        if (
            duration is not None
            and best_movie.runtime is not None
            and runtime_matches(duration, best_movie.runtime)
        ):
            basis.append("runtime")
        if not basis:
            basis.append("the closest title match")
        years = ", ".join(str(movie.year or "?") for movie in collisions[:5])
        warnings.append(
            f"{len(collisions)} films named '{best_movie.title}' ({years}); "
            f"picked {best_movie.year or '?'} by {' and '.join(basis)}."
        )
    if year is not None and best_movie.year is not None and best_movie.year != year:
        warnings.append(f"The name or folder says {year}, but TMDb matched {best_movie.year}.")
    if duration is not None:
        if best_movie.runtime is None:
            warnings.append("The file's runtime could not be compared because TMDb has no runtime.")
        elif runtime_matches(duration, best_movie.runtime):
            if year is None:
                warnings.append(
                    f"No year in the name; picked {best_movie.year or '?'} because the "
                    f"{duration}-minute runtime matches TMDb ({best_movie.runtime} min)."
                )
        else:
            warnings.append(
                f"The file runs {duration} minutes but TMDb's match runs "
                f"{best_movie.runtime} minutes."
            )
    hint = normalize_country(parsed.country)
    if hint and best_movie.countries and hint not in best_movie.countries:
        warnings.append(f"The name hints {hint}, but TMDb lists {', '.join(best_movie.countries)}.")
    if year is None and duration is None and len(ranked) > 1:
        warnings.append("No year or runtime was available; the closest title match was picked.")

    director: str | None = None
    try:
        director = tmdb.get_director(best_movie.tmdb_id)
    except TmdbAuthError:
        raise
    except TmdbError:
        director = None

    tier = _tier_for(
        best_score,
        ambiguous=ambiguous,
        parse_confidence=parsed.confidence,
        warnings=warnings,
        settings=settings,
    )
    if ambiguous:
        low_reason = reason
    elif parsed.confidence < MIN_PARSE_CONFIDENCE:
        low_reason = "The file name is hard to parse; check the match before applying."
    elif tier is MatchTier.LOW:
        low_reason = f"Low TMDb confidence ({best_score:.2f}); check the match before applying."
    else:
        low_reason = "; ".join(warnings) or "Check the match before applying."

    listed = [
        _candidate_dict(
            movie,
            score=score,
            director=director if movie.tmdb_id == best_movie.tmdb_id else None,
        )
        for score, _hint, movie in ranked[:DETAIL_CANDIDATE_LIMIT]
    ]
    return _Resolution(
        movie=best_movie,
        director=director,
        score=best_score,
        ambiguous=ambiguous,
        reason=low_reason,
        tier=tier,
        warnings=warnings,
        candidates=listed,
    )


def _season_cache(tmdb: TmdbLookup) -> dict:
    cache = getattr(tmdb, "_cinefold_season_cache", None)
    if not isinstance(cache, dict):
        cache = {}
    import contextlib

    with contextlib.suppress(Exception):
        tmdb._cinefold_season_cache = cache
    return cache


def _get_season_cached(tmdb: TmdbLookup, show_id: int, season_number: int):
    cache = _season_cache(tmdb)
    key = (show_id, season_number)
    if key in cache:
        return cache[key]
    try:
        season = tmdb.get_season(show_id, season_number)
    except Exception:  # noqa: BLE001 - a missing season is handled by the caller
        season = None
    cache[key] = season
    return season


def _options(settings: Settings) -> ActionOptions:
    """Return the action switches of *settings* (defaulting to all on)."""
    options = getattr(settings, "actions", None)
    return options if isinstance(options, ActionOptions) else ActionOptions()


def _sidecars(media: MediaFile, options: ActionOptions) -> list[Path]:
    """Return the subtitles that travel with *media* under *options*."""
    if not options.subtitles:
        return []
    return find_sidecars(media.path)


def plan_file(media: MediaFile, settings: Settings, tmdb: TmdbLookup) -> PlannedAction:
    """Build the planned action for a single file."""
    parsed = media.parsed
    root = media.library_root or media.path.parent
    options = _options(settings)
    sidecars = _sidecars(media, options)

    if getattr(media, "kind", None) == MediaKind.EPISODE or parsed.media_kind == MediaKind.EPISODE:
        return _plan_episode(media, settings, tmdb, parsed, root, sidecars)

    if not options.move:
        return PlannedAction(
            media=media,
            folder=media.path.parent,
            target=media.path,
            folder_name=media.path.parent.name,
            status=PlanStatus.SKIP,
            reason="Not planned: moving into organized folders is turned off in the options.",
        )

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
        resolution = _resolve(media, tmdb, settings)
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
        candidates=list(resolution.candidates or []),
        tier=resolution.tier,
        warnings=list(resolution.warnings or []),
    )

    if folder_name in ("", "Untitled"):
        action.status = PlanStatus.ERROR
        action.tier = MatchTier.LOW
        action.reason = "The folder name template produced an empty name."
    elif action.tier is MatchTier.LOW:
        action.status = PlanStatus.REVIEW
        action.reason = resolution.reason
    elif "{director}" in settings.folder_template and not match.director:
        action.status = PlanStatus.REVIEW
        action.tier = MatchTier.LOW
        action.reason = "TMDb has no director for this movie; the folder name is incomplete."
    elif action.warnings:
        action.reason = "; ".join(action.warnings)

    return mark_collision(action)


def mark_collision(action: PlannedAction) -> PlannedAction:
    """Turn *action* into a skip when its target already exists."""
    if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
        return action
    if action.action_type is not ActionType.MOVE:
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


# ---------------------------------------------------------------------------
# Series helpers
# ---------------------------------------------------------------------------


def _same_folder_title(folder_name: str, show_title: str) -> bool:
    """Return True when a folder name already represents *show_title*."""
    folder = _normalize(folder_name)
    title = _normalize(show_title)
    if not folder or not title:
        return False
    return folder == title or folder.startswith(f"{title} ") or title.startswith(f"{folder} ")


def _show_folder_for(
    media: MediaFile,
    settings: Settings,
    show: Any,
) -> Path:
    """Return the show folder to use, keeping an existing correctly named one."""
    series_template = getattr(settings, "series_folder_template", "{title} ({year})")
    show_title = getattr(show, "title", None) or media.parsed.title
    show_year = getattr(show, "year", None)
    show_original = getattr(show, "original_title", None)
    show_tmdb_id = getattr(show, "tmdb_id", None)

    existing = media.show_folder
    if existing is not None and _same_folder_title(existing.name, show_title):
        return existing
    root = media.library_root or media.path.parent
    folder_name = render_folder_name(
        series_template,
        title=show_title,
        year=show_year,
        original_title=show_original,
        tmdb_id=show_tmdb_id,
    )
    return root / folder_name


def _season_folder_for(
    media: MediaFile,
    show_folder: Path,
    season_number: int,
    template: str,
) -> Path:
    """Return the season folder, preserving an existing season folder name."""
    existing = media.season_folder
    if existing is not None and season_number_from_name(existing.name) == season_number:
        same_show = existing.parent == show_folder or _same_folder_title(
            existing.parent.name, show_folder.name
        )
        if same_show:
            return existing
    return show_folder / render_season_folder_name(template, season_number)


def _episode_number_exists(season: Any, parsed: ParsedName) -> bool:
    season_episodes = getattr(season, "episodes", None) or []
    available = {getattr(episode, "episode", None) for episode in season_episodes}
    wanted = set(parsed.episodes)
    return bool(wanted) and wanted.issubset({number for number in available if number is not None})


def build_episode_action(
    media: MediaFile,
    settings: Settings,
    tmdb: TmdbLookup,
    show: Any,
    *,
    score: float = 1.0,
    ambiguous: bool = False,
    reason: str = "",
    warnings: list[str] | None = None,
    candidates: list[dict[str, Any]] | None = None,
    manual: bool = False,
    manual_reason: str = "",
) -> PlannedAction:
    """Plan one episode around an already chosen show.

    Re-planning after a manual match runs through the same code, so the folder
    name, season folder, episode titles and icon poster stay consistent.
    """
    parsed = media.parsed
    root = media.library_root or media.path.parent
    options = _options(settings)
    sidecars = _sidecars(media, options)
    season_template = getattr(
        settings,
        "season_folder_template",
        getattr(settings, "season_folder_format", "Season {season}"),
    )
    rename = options.rename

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

    show_title = getattr(show, "title", None) or parsed.title
    show_year = getattr(show, "year", None)
    show_original = getattr(show, "original_title", None)
    show_tmdb_id = getattr(show, "tmdb_id", None)
    show_poster = getattr(show, "poster_path", None)

    season_number = parsed.season
    season = _get_season_cached(tmdb, show_tmdb_id, season_number)
    if season is None or not _episode_number_exists(season, parsed):
        return PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.REVIEW,
            reason="The episode number does not exist in TMDb for that season.",
            sidecars=sidecars,
        )

    season_poster = getattr(season, "poster_path", None) or show_poster
    season_episodes = getattr(season, "episodes", None) or []
    title_map = {
        getattr(episode, "episode", None): getattr(episode, "title", None)
        for episode in season_episodes
    }
    episode_titles = [(title_map.get(number) or None) for number in parsed.episodes]
    if len(parsed.episodes) == 1 and not episode_titles:
        episode_titles = [parsed.episode_title]

    if options.move:
        show_folder = _show_folder_for(media, settings, show)
        season_folder = _season_folder_for(media, show_folder, season_number, season_template)
    else:
        # Rename-only mode: the file stays where it is, only its name changes.
        show_folder = media.show_folder
        season_folder = media.season_folder or media.path.parent
    show_folder_name = show_folder.name if show_folder is not None else ""

    show_match = MovieMatch(
        movie=TmdbMovie(
            tmdb_id=show_tmdb_id,
            title=show_title,
            original_title=show_original,
            year=show_year,
            poster_path=show_poster,
        ),
        director=None,
        score=score,
        ambiguous=ambiguous,
        reason=reason,
    )
    season_match = MovieMatch(
        movie=TmdbMovie(
            tmdb_id=show_tmdb_id,
            title=show_title,
            original_title=show_original,
            year=show_year,
            poster_path=season_poster,
        ),
        director=None,
        score=score,
    )

    new_name = render_episode_filename(
        show_title,
        season_number,
        parsed.episodes,
        episode_titles[0] if len(episode_titles) == 1 else None,
        media.path.suffix,
        rename=rename,
        original_name=media.path.name,
        episode_titles=episode_titles,
    )
    if not rename:
        new_name = media.path.name
    elif options.quality_tag:
        quality = detect_quality_tag(media.path.name)
        if quality:
            new_name = add_quality_tag(new_name, quality)

    identity = identity_for_media(media)
    if not identity.title:
        identity = identity.__class__(title=show_title)
    action = PlannedAction(
        media=media,
        folder=season_folder,
        target=season_folder / new_name,
        folder_name=season_folder.name,
        status=PlanStatus.READY,
        reason=manual_reason,
        match=season_match,
        show_match=show_match,
        season_poster_path=season_poster,
        sidecars=sidecars,
        season_number=season_number,
        episode_numbers=parsed.episodes,
        identity=identity.key,
        show_label=identity.label,
        candidates=list(candidates or []),
        manual=manual,
        warnings=list(warnings or []),
    )
    action.show_folder = show_folder

    if manual:
        action.tier = MatchTier.HIGH
        action.warnings = []
        action.reason = manual_reason
    else:
        action.tier = _tier_for(
            score,
            ambiguous=ambiguous,
            parse_confidence=parsed.confidence,
            warnings=action.warnings,
            settings=settings,
        )
    if options.move and show_folder_name in ("", "Untitled"):
        action.status = PlanStatus.ERROR
        action.tier = MatchTier.LOW
        action.reason = "The folder name template produced an empty name."
    elif action.tier is MatchTier.LOW:
        action.status = PlanStatus.REVIEW
        if parsed.confidence < MIN_PARSE_CONFIDENCE:
            action.reason = "The file name is hard to parse; check the match before applying."
        elif ambiguous:
            action.reason = reason or "Several TMDb shows are equally plausible."
        elif not action.reason:
            action.reason = f"Low TMDb confidence ({score:.2f}); check the match before applying."
    elif action.warnings:
        action.reason = "; ".join(action.warnings)

    return mark_collision(action)


def replan_episode_with_show(
    action: PlannedAction,
    settings: Settings,
    tmdb: TmdbLookup,
    show: Any,
    *,
    reason: str,
) -> PlannedAction:
    """Re-plan one episode around a hand-picked show."""
    show_id = getattr(show, "tmdb_id", None)
    full = show
    if show_id is not None:
        try:
            full = tmdb.get_tv(show_id)
        except TmdbAuthError:
            raise
        except TmdbError:
            full = show
    return build_episode_action(
        action.media,
        settings,
        tmdb,
        full,
        score=1.0,
        manual=True,
        manual_reason=reason,
    )


def replan_show_group(
    actions: list[PlannedAction],
    settings: Settings,
    tmdb: TmdbLookup,
    show: Any,
    *,
    reason: str,
) -> list[PlannedAction]:
    """Re-plan every episode of one show group around the hand-picked show."""
    return [
        replan_episode_with_show(action, settings, tmdb, show, reason=reason) for action in actions
    ]


def _plan_episode(media, settings, tmdb, parsed, root, sidecars) -> PlannedAction:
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

    identity = identity_for_media(media)
    resolution = resolve_show(identity, tmdb)
    if resolution.best is None:
        action = PlannedAction(
            media=media,
            folder=root,
            target=media.path,
            folder_name="",
            status=PlanStatus.ERROR,
            reason=resolution.reason or "No TMDb match was found.",
            sidecars=sidecars,
            identity=identity.key,
            show_label=identity.label,
        )
        return mark_collision(action)

    show = resolution.full or resolution.best
    return build_episode_action(
        media,
        settings,
        tmdb,
        show,
        score=resolution.score,
        ambiguous=resolution.ambiguous,
        reason=resolution.reason,
        warnings=getattr(resolution, "warnings", None),
        candidates=resolution.candidates,
    )


# ---------------------------------------------------------------------------
# Icon-only and folder-rename items
# ---------------------------------------------------------------------------


def _already_in_place(action: PlannedAction) -> bool:
    """Return True for a planned episode that already sits at its target path."""
    if action.status is not PlanStatus.SKIP:
        return False
    try:
        return action.source.resolve() == action.target.resolve()
    except OSError:
        return False


def _folder_has_icon(folder: Path) -> bool:
    try:
        if (folder / "desktop.ini").exists():
            return True
        return any(folder.glob("*.ico"))
    except OSError:
        return False


def _synthetic_media(folder: Path, root: Path, show_folder: Path | None) -> MediaFile:
    return MediaFile(
        path=folder,
        parsed=ParsedName(
            title=folder.name,
            year=None,
            confidence=1.0,
            source="folder",
            media_kind=MediaKind.EPISODE,
        ),
        kind=MediaKind.EPISODE,
        library_root=root,
        show_folder=show_folder,
    )


def _icon_action(
    media: MediaFile,
    *,
    poster_path: str | None,
    status: PlanStatus,
    reason: str,
    show_label: str,
    show_folder: Path | None,
    tmdb_id: int | None,
    title: str,
    year: int | None,
) -> PlannedAction:
    match = MovieMatch(
        movie=TmdbMovie(
            tmdb_id=tmdb_id,
            title=title,
            original_title=None,
            year=year,
            poster_path=poster_path,
        ),
        director=None,
        score=1.0,
    )
    return PlannedAction(
        media=media,
        folder=media.path,
        target=media.path,
        folder_name=media.path.name,
        status=status,
        reason=reason,
        match=match,
        action_type=ActionType.SET_ICON,
        show_label=show_label,
        tier=MatchTier.HIGH,
    )


def plan_folder_icons(actions: list[PlannedAction], settings: Settings) -> list[PlannedAction]:
    """Propose icon-only items for existing show and season folders.

    A folder that already has an icon or ``desktop.ini`` is skipped with a note
    and never overwritten. Newly created folders get their icon from the move.
    """
    if not _options(settings).icons:
        return []

    episode_actions = [
        action
        for action in actions
        if action.action_type is ActionType.MOVE
        and (action.status in (PlanStatus.READY, PlanStatus.REVIEW) or _already_in_place(action))
        and (
            action.media.kind is MediaKind.EPISODE
            or action.media.parsed.media_kind is MediaKind.EPISODE
        )
    ]

    show_folders: dict[Path, dict[str, Any]] = {}
    season_folders: dict[Path, dict[str, Any]] = {}
    for action in episode_actions:
        ready = action.status in (PlanStatus.READY, PlanStatus.REVIEW) or _already_in_place(action)
        show_folder = action.media.show_folder
        show_match = action.show_match
        if show_folder is not None and show_match is not None:
            entry = show_folders.get(show_folder)
            if entry is None:
                entry = {
                    "poster": show_match.movie.poster_path,
                    "ready": ready,
                    "show_label": action.show_label,
                    "tmdb_id": show_match.movie.tmdb_id,
                    "title": show_match.movie.title,
                    "year": show_match.movie.year,
                    "show_folder": show_folder,
                }
                show_folders[show_folder] = entry
            else:
                entry["ready"] = entry["ready"] or ready
                entry["poster"] = entry["poster"] or show_match.movie.poster_path
        season_folder = action.media.season_folder
        if season_folder is not None and show_match is not None:
            entry = season_folders.get(season_folder)
            poster = action.season_poster_path or show_match.movie.poster_path
            if entry is None:
                entry = {
                    "poster": poster,
                    "ready": ready,
                    "show_label": action.show_label,
                    "tmdb_id": show_match.movie.tmdb_id,
                    "title": show_match.movie.title,
                    "year": show_match.movie.year,
                    "show_folder": show_folder,
                }
                season_folders[season_folder] = entry
            else:
                entry["ready"] = entry["ready"] or ready
                entry["poster"] = entry["poster"] or poster

    items: list[PlannedAction] = []
    for folder, entry in sorted(
        show_folders.items(), key=lambda pair: str(pair[0]).casefold()
    ) + sorted(season_folders.items(), key=lambda pair: str(pair[0]).casefold()):
        if not path_exists(folder):
            continue
        status = PlanStatus.READY if entry["ready"] else PlanStatus.REVIEW
        if entry["poster"] is None:
            status = PlanStatus.SKIP
            reason = "No poster is available for this folder."
        elif _folder_has_icon(folder):
            status = PlanStatus.SKIP
            reason = "The folder already has an icon or desktop.ini; it was left untouched."
        else:
            reason = "Set the poster as this folder's icon."
        media = _synthetic_media(folder, folder, entry["show_folder"])
        items.append(
            _icon_action(
                media,
                poster_path=entry["poster"],
                status=status,
                reason=reason,
                show_label=entry["show_label"],
                show_folder=entry["show_folder"],
                tmdb_id=entry["tmdb_id"],
                title=entry["title"],
                year=entry["year"],
            )
        )
    return items


def plan_folder_renames(actions: list[PlannedAction], settings: Settings) -> list[PlannedAction]:
    """Propose renaming an existing show folder to the canonical TMDb name.

    Renames of folders the user created are always ``REVIEW`` and never
    pre-selected. Files are still planned inside the existing folder, so
    applying them without approving the rename stays safe.
    """
    if not _options(settings).move:
        return []
    series_template = getattr(settings, "series_folder_template", "{title} ({year})")
    seen: set[Path] = set()
    items: list[PlannedAction] = []
    for action in actions:
        if action.action_type is not ActionType.MOVE:
            continue
        folder = action.media.show_folder
        show_match = action.show_match
        if folder is None or show_match is None or folder in seen:
            continue
        seen.add(folder)
        if not path_exists(folder):
            continue
        canonical = render_folder_name(
            series_template,
            title=show_match.movie.title,
            year=show_match.movie.year,
            original_title=show_match.movie.original_title,
            tmdb_id=show_match.movie.tmdb_id,
        )
        if _normalize(folder.name) == _normalize(canonical):
            continue
        target = folder.parent / canonical
        if path_exists(target):
            continue
        media = _synthetic_media(folder, folder.parent, folder)
        items.append(
            PlannedAction(
                media=media,
                folder=target,
                target=target,
                folder_name=canonical,
                status=PlanStatus.REVIEW,
                reason=(
                    f"The show folder is named '{folder.name}', but TMDb calls the show "
                    f"'{canonical}'. Tick this row only if you want the folder renamed."
                ),
                match=show_match,
                action_type=ActionType.RENAME_FOLDER,
                show_label=action.show_label,
                tier=MatchTier.HIGH,
            )
        )
    return items


def build_plan(
    files: list[MediaFile],
    settings: Settings,
    tmdb: TmdbLookup,
    *,
    on_progress: ProgressCallback | None = None,
    cancelled: CancelCheck | None = None,
) -> list[PlannedAction]:
    """Plan every file, then add icon-only and rename items.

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
        if action.action_type is not ActionType.MOVE:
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

    renames = plan_folder_renames(actions, settings)
    icons = plan_folder_icons(actions, settings)
    return actions + renames + icons


def plan_folder(
    root: Path,
    settings: Settings,
    tmdb: TmdbLookup,
    *,
    recursive: bool | None = None,
) -> list[PlannedAction]:
    """Scan *root* and build a plan for it.

    Recursion defaults to on for series-looking layouts and off for a flat
    folder of loose movie files. Warnings from the scan are not returned here;
    callers that show them use :func:`cinefold.core.library.scan_library`.
    """
    from cinefold.core.library import scan_library

    files = scan_library(root, recursive=recursive).files
    return build_plan(files, settings, tmdb)


def summarize(actions: list[PlannedAction]) -> dict[str, int]:
    """Count actions per status, including zeroes."""
    counts = {status.value: 0 for status in PlanStatus}
    for action in actions:
        counts[action.status.value] += 1
    return counts
