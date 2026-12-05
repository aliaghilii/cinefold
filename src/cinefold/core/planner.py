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
from typing import Protocol

from cinefold.core.errors import TmdbAuthError, TmdbError
from cinefold.core.models import (
    MediaFile,
    MovieMatch,
    PlannedAction,
    PlanStatus,
    TmdbMovie,
)
from cinefold.core.naming import render_folder_name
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


def plan_file(media: MediaFile, settings: Settings, tmdb: TmdbLookup) -> PlannedAction:
    """Build the planned action for a single file."""
    parsed = media.parsed
    root = media.path.parent
    sidecars = find_sidecars(media.path)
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
        return _mark_collision(action)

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

    return _mark_collision(action)


def _mark_collision(action: PlannedAction) -> PlannedAction:
    """Turn *action* into a skip when its target already exists."""
    if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
        return action
    if path_exists(action.folder):
        action.status = PlanStatus.SKIP
        action.reason = "The target folder already exists; it was left untouched."
    elif path_exists(action.target):
        action.status = PlanStatus.SKIP
        action.reason = "A file with that name already exists in the target folder."
    else:
        for sidecar in action.sidecars:
            if path_exists(action.folder / sidecar.name):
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
