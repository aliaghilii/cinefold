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
from cinefold.core.infopage import INFO_FILE_NAME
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
    render_movie_filename,
    render_named_stem,
    render_season_folder_name,
    sanitize_folder_name,
)
from cinefold.core.options import ActionOptions
from cinefold.core.paths import SUBTITLE_EXTENSIONS, find_sidecars, path_exists
from cinefold.core.settings import Settings, normalize_strictness
from cinefold.core.shows import (
    AMBIGUITY_MARGIN,
    identity_for_media,
    normalize_country,
    resolve_show,
)
from cinefold.core.subtitles import (
    folder_as_unit,
    match_subtitles,
    parse_subtitle_name,
    subtitle_files_in,
    target_name_for,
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
        "imdb_id": getattr(movie, "imdb_id", None),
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
        return _Resolution(reason="No metadata match was found.")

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
                f"Two movies are equally plausible: "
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
        warnings.append(f"The name or folder says {year}, but the match is {best_movie.year}.")
    if duration is not None:
        if best_movie.runtime is None:
            warnings.append("The file's runtime could not be compared: no runtime is available.")
        elif runtime_matches(duration, best_movie.runtime):
            if year is None:
                warnings.append(
                    f"No year in the name; picked {best_movie.year or '?'} because the "
                    f"{duration}-minute runtime matches the metadata ({best_movie.runtime} min)."
                )
        else:
            warnings.append(
                f"The file runs {duration} minutes but the matched runtime is "
                f"{best_movie.runtime} minutes."
            )
    hint = normalize_country(parsed.country)
    if hint and best_movie.countries and hint not in best_movie.countries:
        countries_text = ", ".join(best_movie.countries)
        warnings.append(f"The name hints {hint}, but the match lists {countries_text}.")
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
        low_reason = f"Low match confidence ({best_score:.2f}); check the match before applying."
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


#: How far above the library root the scan still counts loose subtitles.
_SCAN_DIRS_ABOVE_ROOT = 2


def _all_video_paths(files: list[MediaFile]) -> list[Path]:
    return [media.path for media in files]


def _subtitle_scan_roots(files: list[MediaFile]) -> list[Path]:
    roots: list[Path] = []
    for media in files:
        current = media.path.parent
        root = media.library_root or media.path.parent
        depth = 0
        seen: set[Path] = set()
        while current != current.parent and depth <= _SCAN_DIRS_ABOVE_ROOT and current not in seen:
            seen.add(current)
            if current not in roots:
                roots.append(current)
            if current == root:
                break
            current = current.parent
            depth += 1
    return roots


def _collect_subtitles(files: list[MediaFile]) -> list[Path]:
    collected: list[Path] = []
    seen: set[Path] = set()
    for root in _subtitle_scan_roots(files):
        for path in subtitle_files_in(root, recursive=True):
            key = str(path)
            if key not in seen:
                seen.add(key)
                collected.append(path)
    return collected


def _batch_subtitle_map(
    files: list[MediaFile],
) -> tuple[dict[Path, list[Path]], dict[Path, list[str]], list[Path]]:
    """Pair subtitles with videos for the whole batch (Phase C, C2).

    Returns ``(video -> matched subtitles in pairing order, video -> warnings,
    orphan subtitles)``. Same-folder same-stem sidecars (the classic case)
    are always included, even when the batch pairing would prefer another
    video, because :func:`find_sidecars` already proved that link.
    """
    videos = _all_video_paths(files)
    subtitles = _collect_subtitles(files)
    outcome = match_subtitles(videos, subtitles)
    by_video: dict[Path, list[Path]] = {video: [] for video in videos}
    warnings: dict[Path, list[str]] = {video: [] for video in videos}
    for match in outcome.matches:
        by_video.setdefault(match.video, []).append(match.subtitle)
        if not match.strong:
            warnings.setdefault(match.video, []).append(
                f"Subtitle {match.subtitle.name} matched {match.video.name} weakly "
                f"({match.reason}); check the pairing before applying."
            )
    for warning in outcome.warnings:
        for video, subs in by_video.items():
            if any(warning.startswith(f"Subtitle {sub.name}") for sub in subs):
                if warning not in warnings[video]:
                    warnings[video].append(warning)
                break
    for media in files:
        if media.path not in by_video:
            continue
        for sidecar in find_sidecars(media.path):
            if sidecar not in by_video[media.path]:
                by_video[media.path].append(sidecar)
    claimed = {sub for subs in by_video.values() for sub in subs}
    orphans = [sub for sub in outcome.orphans if sub not in claimed]
    return by_video, warnings, orphans


def _name_for_video(
    media: MediaFile,
    settings: Settings,
    options: ActionOptions,
    *,
    movie_title: str | None = None,
    movie_year: int | None = None,
) -> str:
    """Return the canonical file name for *media* (Phase C, C3)."""
    if not options.rename:
        return media.path.name
    quality = detect_quality_tag(media.path.name, media.path) if options.quality_tag else None
    template = getattr(settings, "file_template", "") or "{title} ({year}) [{quality}]{ext}"
    return render_movie_filename(
        movie_title or media.parsed.title,
        movie_year if movie_year is not None else media.parsed.year,
        media.path.suffix,
        quality_tag=quality,
        template=template,
    )


def _sidecar_names_for(
    action: PlannedAction,
    sidecars: list[Path],
    options: ActionOptions,
) -> list[str]:
    """Return final names for *sidecars*, inheriting the video target stem."""
    if not sidecars:
        return []
    taken: set[str] = set()
    existing = list(getattr(action, "unit_extras", []) or [])
    for extra in existing:
        if extra.suffix.lower() in SUBTITLE_EXTENSIONS:
            taken.add(extra.name.casefold())
    names: list[str] = []
    for sidecar in sidecars:
        if options.rename:
            names.append(target_name_for(parse_subtitle_name(sidecar), action.target, taken))
        else:
            names.append(sidecar.name)
            taken.add(sidecar.name.casefold())
    return names


def _is_path_inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except (ValueError, OSError):
        return False


def _under(path: Path, root: Path) -> bool:
    return _is_path_inside(path, root)


def _attach_unit(
    action: PlannedAction,
    settings: Settings,
    options: ActionOptions,
) -> None:
    """Attach folder-as-unit info and batch sidecars to *action* (C1/C2)."""
    media = action.media
    root = media.library_root or media.path.parent
    # Organized libraries (already in canonical folders) are not units: the
    # classic episode/movie flows handle them, and C4 guards reorganizes.
    # ``show_folder`` is set by the scanner for *any* single-video folder,
    # so it only blocks the unit when it is an actually organized series
    # layout: a season folder present, or the parent chain contains a
    # ``Season NN`` / ``TV Shows`` segment.
    if media.season_folder is not None:
        return
    parent_parts = {part.casefold() for part in media.path.parent.parts}
    if any(part == "season" or part.startswith("season ") for part in parent_parts):
        return
    if "tv shows" in parent_parts:
        return
    try:
        unit, extras = folder_as_unit(media.path, root)
    except Exception:  # noqa: BLE001 - discovery must never break planning
        unit, extras = None, []
    if unit is None:
        return
    if action.folder == unit:
        # Already in its canonical folder: nothing to move as a unit.
        return
    action.unit_folder = unit
    action.unit_extras = [extra for extra in extras if extra != media.path]
    # Only subtitles the batch matcher already paired travel with the unit.
    # A random subtitle sitting in the folder that matches nothing is an
    # extra (it still travels inside the folder), but it is not renamed
    # as a sidecar of this video.
    paired = set(action.sidecars)
    action.sidecars = [
        extra
        for extra in action.unit_extras
        if extra.suffix.lower() in SUBTITLE_EXTENSIONS and extra in paired
    ] + [s for s in action.sidecars if not _under(s, unit)]
    action.sidecar_target_names = _sidecar_names_for(action, action.sidecars, options)


def _separate_root_for(settings: Settings, root: Path) -> Path:
    custom = str(getattr(settings, "separate_root", "") or "").strip()
    return Path(custom) if custom else root


def _is_organized_media(media: MediaFile) -> bool:
    """Return True when *media* already sits in a canonical library layout.

    A season folder always counts, as does a show folder that is part of a
    series layout. ``show_folder`` alone does not prove organization: the
    scanner sets it for any folder holding a single video (a download
    folder), which Phase C treats as loose. A ``Movies``/``TV Shows``
    ancestor only counts when it is not the scan root itself: a folder
    literally named ``movies`` that the user browsed as the root is a
    loose pile, not an organized library (Phase C, C4).
    """
    if media.season_folder is not None:
        return True
    if media.show_folder is not None and _series_layout_ancestor(media):
        return True
    root = media.library_root or media.path.parent
    # An ancestor only counts when it is *strictly below* the scan root:
    # a folder literally named ``movies`` that the user browsed as the
    # root is a loose pile; a ``Movies`` folder *inside* the root is a
    # canonical bucket.
    current = media.path.parent
    while current != current.parent:
        if current == root:
            return False
        if current.name.casefold() in {"movies", "tv shows"}:
            return True
        if current == root.parent:
            break
        current = current.parent
    return False


def _series_layout_ancestor(media: MediaFile) -> bool:
    """True when the parent chain shows a series layout (``Season NN`` /
    ``TV Shows`` segment), as opposed to a lone download folder."""
    parts = {part.casefold() for part in media.path.parent.parts}
    return "tv shows" in parts or any(
        part == "season" or part.startswith("season ") for part in parts
    )


def _apply_separation(
    action: PlannedAction,
    settings: Settings,
    options: ActionOptions,
) -> None:
    """Route loose items under Movies/TV Shows when the switch is on (C4)."""
    if not options.move or not options.separate_library:
        return
    media = action.media
    is_episode = (
        getattr(media, "kind", None) is MediaKind.EPISODE
        or getattr(media.parsed, "media_kind", None) is MediaKind.EPISODE
    )
    separate_root = _separate_root_for(settings, media.library_root or media.path.parent)
    bucket_name = (
        getattr(settings, "tv_folder_name", "TV Shows")
        if is_episode
        else getattr(settings, "movies_folder_name", "Movies")
    )
    organized = _is_organized_media(media)
    if organized and not options.reorganize_existing:
        action.reorganize = False
        # Already organized and reorganize is off (C4): never move it, even
        # if the freshly planned target differs (idempotent libraries).
        # Folder-rename approvals (wrong show name) keep their READY status:
        # they are explicit user choices, applied only when ticked, and do
        # not move the episode out of its organized layout.
        if action.status is PlanStatus.READY:
            try:
                same_place = action.folder.resolve() == media.path.parent.resolve()
            except OSError:
                same_place = False
            # Movies: an organized movie is never moved without the opt-in,
            # even when separation would only add the Movies/ bucket, when
            # the planned folder is the canonical name without the bucket,
            # or when it is already exactly where it belongs.
            # Episodes: in-place renames inside an organized season layout
            # stay READY (Phase B folder-rename approvals); only a complete
            # no-op is left alone.
            is_noop_episode = is_episode and same_place and action.target.name == media.path.name
            is_organized_movie = not is_episode and (
                same_place
                or action.folder.parent == (media.library_root or media.path.parent)
                or action.folder.name == media.path.parent.name
            )
            if is_organized_movie or is_noop_episode:
                action.status = PlanStatus.SKIP
                action.reason = (
                    "Already organized; turn on 'Reorganize existing library' to move it."
                )
        return
    if organized and options.reorganize_existing:
        action.reorganize = True
    if is_episode:
        show_folder = action.show_folder
        if show_folder is not None:
            name = show_folder.name
            if _under(show_folder, separate_root):
                return
            new_show = separate_root / sanitize_folder_name(bucket_name) / name
            prefix = show_folder
            chunks = []
            current = action.folder
            while current != current.parent and current.parent != prefix.parent:
                chunks.append(current.name)
                current = current.parent
            relative = Path(*reversed(chunks)) if chunks else Path(action.folder.name)
            new_folder = (
                new_show / relative.parent
                if relative.parent != Path(".")
                else new_show / relative.name
            )
            if new_folder == action.folder:
                return
            action.folder = new_folder
            action.target = new_folder / action.target.name
            action.show_folder = new_show
            return
    # Movie (or episode without a show folder): place under the bucket.
    root = media.library_root or media.path.parent
    folder_name = action.folder_name or action.folder.name
    if _under(action.folder, separate_root / sanitize_folder_name(bucket_name)):
        return
    if action.folder.parent == root or action.folder == root:
        new_folder = separate_root / sanitize_folder_name(bucket_name) / folder_name
        action.folder = new_folder
        action.target = new_folder / action.target.name
        if action.unit_folder is not None and _under(action.folder, new_folder):
            pass
        return
    action.folder = separate_root / sanitize_folder_name(bucket_name) / folder_name
    action.target = action.folder / action.target.name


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
        imdb_id=getattr(movie, "imdb_id", None),
    )
    separate = options.separate_library
    movies_bucket = sanitize_folder_name(
        str(getattr(settings, "movies_folder_name", "Movies") or "Movies")
    )
    if separate and not _is_organized_media(media):
        base_root = _separate_root_for(settings, root)
        folder = base_root / movies_bucket / folder_name
    else:
        folder = root / folder_name
    target_name = _name_for_video(
        media, settings, options, movie_title=movie.title, movie_year=movie.year
    )
    action = PlannedAction(
        media=media,
        folder=folder,
        target=folder / target_name,
        folder_name=folder_name,
        status=PlanStatus.READY,
        match=match,
        sidecars=sidecars,
        candidates=list(resolution.candidates or []),
        tier=resolution.tier,
        warnings=list(resolution.warnings or []),
    )
    _attach_unit(action, settings, options)
    if separate and _is_organized_media(media):
        if options.reorganize_existing:
            action.reorganize = True
            _apply_separation(action, settings, options)
        else:
            # Already organized and reorganize is off (C4): idempotent.
            action.reorganize = False
            action.status = PlanStatus.SKIP
            action.reason = "Already organized; turn on 'Reorganize existing library' to move it."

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
        action.reason = "No director is available for this movie; the folder name is incomplete."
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
    # Folder-as-unit: an existing canonical folder holding *this* unit's
    # video (different quality file) is expected; only exact target clashes
    # block. Two files of the same movie with different quality tags share
    # one folder (C3) but never the same name.
    if getattr(action, "unit_folder", None) is not None:
        try:
            unit_is_target = action.unit_folder.resolve() == action.folder.resolve()
        except OSError:
            unit_is_target = False
        if unit_is_target:
            return action
        if path_exists(action.target):
            action.status = PlanStatus.SKIP
            action.reason = "A file with that name already exists in the target folder."
        return action
    if not is_episode and path_exists(action.folder):
        # Multi-quality coexistence (C3): an existing canonical folder for
        # the same movie is fine when this file's name does not clash inside
        # it and the file already lives in that folder. A foreign folder
        # created by hand is never merged into (conservative, pre-C rule).
        try:
            already = action.folder.resolve() == action.source.parent.resolve()
        except OSError:
            already = False
        if already and not path_exists(action.target):
            return action
        action.status = PlanStatus.SKIP
        action.reason = "The target folder already exists; it was left untouched."
    elif path_exists(action.target):
        action.status = PlanStatus.SKIP
        action.reason = "A file with that name already exists in the target folder."
    else:
        names = list(getattr(action, "sidecar_target_names", []) or [])
        for index, sidecar in enumerate(action.sidecars):
            planned = names[index] if index < len(names) else sidecar.name
            sidecar_target = action.folder / planned
            if path_exists(sidecar_target) and sidecar_target.resolve() != sidecar.resolve():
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
        # Organized shows stay put unless the user opted into reorganizing
        # them under the TV Shows root (C4); handled by _apply_separation.
        return existing
    root = media.library_root or media.path.parent
    folder_name = render_folder_name(
        series_template,
        title=show_title,
        year=show_year,
        original_title=show_original,
        tmdb_id=show_tmdb_id,
        imdb_id=getattr(show, "imdb_id", None),
    )
    options = _options(settings)
    if options.move and options.separate_library and not _is_organized_media(media):
        base = _separate_root_for(settings, root)
        bucket = sanitize_folder_name(
            str(getattr(settings, "tv_folder_name", "TV Shows") or "TV Shows")
        )
        return base / bucket / folder_name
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
            reason="The episode number does not exist in the metadata for that season.",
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
        episode_titles=[] if len(episode_titles) == 1 and not episode_titles[0] else episode_titles,
    )
    if not rename:
        new_name = media.path.name
    elif options.quality_tag:
        quality = detect_quality_tag(media.path.name, media.path) or detect_quality_tag(
            media.path.name
        )
        if quality:
            new_name = add_quality_tag(new_name, quality)
    # Phase C template rendering (C3): ``{show} - S{season}E{episode} - ...``
    if rename and getattr(settings, "episode_file_template", ""):
        _ep_title = episode_titles[0] if len(episode_titles) == 1 else None
        if _ep_title is None and episode_titles:
            _ep_title = " & ".join(t for t in episode_titles if t) or None
        _quality = detect_quality_tag(media.path.name, media.path) if options.quality_tag else None
        _tpl = settings.episode_file_template
        # The template's ``{episode}`` expects a bare number or list; the
        # renderers add the ``E`` prefix themselves.
        rendered = render_named_stem(
            _tpl,
            title=show_title,
            year=show_year,
            ext=media.path.suffix,
            quality=_quality,
            season=season_number,
            episode=list(parsed.episodes),
            episode_title=_ep_title,
            show=show_title,
            episode_titles=episode_titles,
        )
        if rendered:
            suffix = media.path.suffix
            if "{ext}" in _tpl:
                new_name = (
                    sanitize_folder_name(rendered)
                    if rendered.casefold().endswith(suffix.casefold())
                    else f"{sanitize_folder_name(rendered)}{suffix}"
                )
            else:
                new_name = f"{sanitize_folder_name(rendered)}{suffix}"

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
    _apply_separation(action, settings, options)
    _attach_unit(action, settings, options)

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
            action.reason = reason or "Several shows are equally plausible."
        elif not action.reason:
            action.reason = f"Low match confidence ({score:.2f}); check the match before applying."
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
            reason=resolution.reason or "No metadata match was found.",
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
            imdb_id=getattr(show_match.movie, "imdb_id", None),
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
                    f"The show folder is named '{folder.name}', but the metadata calls the show "
                    f"'{canonical}'. Tick this row only if you want the folder renamed."
                ),
                match=show_match,
                action_type=ActionType.RENAME_FOLDER,
                show_label=action.show_label,
                tier=MatchTier.HIGH,
            )
        )
    return items


def _info_fallback(kind: str, match: Any, action: PlannedAction) -> dict[str, Any]:
    """Build a usable page payload when the provider cannot return details."""
    movie = getattr(match, "movie", None)
    return {
        "kind": kind,
        "title": str(getattr(movie, "title", "") or action.folder_name or ""),
        "year": getattr(movie, "year", None),
        "runtime": getattr(movie, "runtime", None),
        "genres": [],
        "rating": getattr(movie, "vote_average", None),
        "plot": "",
        "director": getattr(match, "director", None),
        "cast": [],
        "countries": list(getattr(movie, "countries", ()) or ()),
        "poster_url": getattr(movie, "poster_path", None),
        "imdb_id": getattr(movie, "imdb_id", None),
        "source": "metadata provider",
        "language": "en-US",
        "seasons": [],
    }


def plan_info_pages(
    actions: list[PlannedAction], settings: Settings, tmdb: TmdbLookup
) -> list[PlannedAction]:
    """Propose one ``CineFold.html`` page per planned movie or show folder."""
    options = _options(settings)
    if not options.info_page or not options.move:
        return []
    language = str(getattr(settings, "info_language", "en-US") or "en-US")
    info_getter = getattr(tmdb, "get_info", None)
    entries: dict[str, dict[str, Any]] = {}
    for action in actions:
        if action.action_type is not ActionType.MOVE:
            continue
        will_create = action.status in (PlanStatus.READY, PlanStatus.REVIEW)
        kind = (
            "show"
            if (
                action.media.kind is MediaKind.EPISODE
                or action.media.parsed.media_kind is MediaKind.EPISODE
            )
            else "movie"
        )
        if kind == "show":
            folder = action.show_folder or action.media.show_folder
            match = action.show_match
        else:
            folder = action.folder
            match = action.match
        if folder is None or match is None:
            continue
        # New folders are created by the move; existing ones can get a page too.
        if not will_create and not path_exists(Path(folder)):
            continue
        key = str(folder).casefold()
        if key in entries:
            continue
        entries[key] = {"folder": folder, "match": match, "kind": kind, "action": action}

    items: list[PlannedAction] = []
    for entry in entries.values():
        folder = entry["folder"]
        match = entry["match"]
        kind = entry["kind"]
        info = None
        if callable(info_getter):
            try:
                info = info_getter(kind, match.movie.tmdb_id, language)
            except Exception:  # noqa: BLE001 - the page falls back to the match itself
                info = None
        if not isinstance(info, dict) or not info:
            info = _info_fallback(kind, match, entry["action"])
        info.setdefault("language", language)
        if kind == "show" and not info.get("seasons"):
            info["seasons"] = []
        target = Path(folder) / INFO_FILE_NAME
        exists = path_exists(target)
        status = (
            PlanStatus.REVIEW
            if entry["action"].status is PlanStatus.REVIEW
            else PlanStatus.READY
        )
        items.append(
            PlannedAction(
                media=_synthetic_media(Path(folder), Path(folder), None),
                folder=Path(folder),
                target=target,
                folder_name=Path(folder).name,
                status=PlanStatus.SKIP if exists else status,
                reason=(
                    f"The folder already has a {INFO_FILE_NAME}; it was left untouched."
                    if exists
                    else f"Write {INFO_FILE_NAME} with the poster, plot and details."
                ),
                match=match,
                action_type=ActionType.INFO_PAGE,
                show_label=entry["action"].show_label,
                tier=MatchTier.HIGH,
                info=info,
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
    # Phase C: pair subtitles with videos for the whole batch *before*
    # per-file planning, so an orphan subtitle next to (or in a sibling
    # folder of) its video travels with it, and unmatched subtitles are
    # reported instead of silently guessed.
    options = _options(settings)
    subtitle_map: dict[Path, list[Path]] = {}
    subtitle_warnings: dict[Path, list[str]] = {}
    orphan_subtitles: list[Path] = []
    if options.subtitles and files:
        try:
            subtitle_map, subtitle_warnings, orphan_subtitles = _batch_subtitle_map(files)
        except Exception:  # noqa: BLE001 - pairing must never break planning
            subtitle_map, subtitle_warnings, orphan_subtitles = {}, {}, []

    actions: list[PlannedAction] = []
    total = len(files)
    for index, media in enumerate(files):
        if cancelled is not None and cancelled():
            break
        actions.append(plan_file(media, settings, tmdb))
        if on_progress is not None:
            on_progress(index + 1, total, media.path.name)

    # Attach batch subtitle pairings, warn on weak (MEDIUM) matches, record
    # unmatched subtitles, and compute final subtitle target names.
    claimed: set[Path] = set()
    for action in actions:
        if action.action_type is not ActionType.MOVE:
            continue
        batch_sidecars = subtitle_map.get(action.source, [])
        if batch_sidecars:
            # Only subtitles the batch matcher actually paired (or the
            # classic same-folder find_sidecars link) travel. Unmatched
            # subtitles are reported, never silently attached.
            merged = list(batch_sidecars)
            action.sidecars = merged
            for warning in subtitle_warnings.get(action.source, []):
                if warning not in action.warnings:
                    action.warnings.append(warning)
            if subtitle_warnings.get(action.source) and action.tier is MatchTier.HIGH:
                action.tier = MatchTier.MEDIUM
                if action.status is PlanStatus.READY:
                    action.reason = "; ".join(action.warnings)
        if orphan_subtitles:
            action.unmatched_subtitles = list(orphan_subtitles)
        claimed.update(action.sidecars)
        _attach_unit(action, settings, options)
        if action.sidecars and not action.sidecar_target_names or action.sidecars:
            action.sidecar_target_names = _sidecar_names_for(action, action.sidecars, options)
        _ = claimed

    # Multi-quality coexistence (C3): two files of the same movie may share
    # one folder when their canonical names differ; only an exact target
    # clash (same name, or a second unit folder for the same target) skips.
    seen_targets: dict[str, PlannedAction] = {}
    seen_units: dict[str, PlannedAction] = {}
    for action in actions:
        if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
            continue
        if action.action_type is not ActionType.MOVE:
            continue
        target_key = str(action.target).casefold()
        if target_key in seen_targets:
            action.status = PlanStatus.SKIP
            action.reason = (
                "Another file in this batch would use the same target name "
                f"({seen_targets[target_key].source.name})."
            )
            continue
        seen_targets[target_key] = action
        if getattr(action, "unit_folder", None) is not None:
            unit_key = str(action.unit_folder).casefold()
            if unit_key in seen_units:
                action.status = PlanStatus.SKIP
                action.reason = (
                    "Another file in this batch uses the same folder "
                    f"({seen_units[unit_key].source.name})."
                )
                continue
            seen_units[unit_key] = action

    renames = plan_folder_renames(actions, settings)
    icons = plan_folder_icons(actions, settings)
    infos = plan_info_pages(actions, settings, tmdb)
    return actions + renames + icons + infos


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
