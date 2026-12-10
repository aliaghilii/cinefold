"""Group planned episodes by the show they belong to.

Two files named ``The.Office.S01E01`` and ``The.Office.UK.S01E01`` are different
shows even though guessit reads the same title. A group's identity therefore
keeps the country and year hints found in the file or folder name, and groups
are never merged when those hints differ.
"""

from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field
from typing import Any, Protocol

from cinefold.core.errors import TmdbAuthError, TmdbError
from cinefold.core.models import ActionType, MediaKind, PlannedAction

#: Two candidates this close to each other are considered ambiguous.
AMBIGUITY_MARGIN = 0.05

#: Country spellings that appear in file names, mapped to two-letter codes.
COUNTRY_ALIASES = {
    "UK": "GB",
    "GB": "GB",
    "GBR": "GB",
    "US": "US",
    "USA": "US",
    "CA": "CA",
    "CAN": "CA",
    "AU": "AU",
    "AUS": "AU",
    "NZ": "NZ",
    "IE": "IE",
}

#: Short labels used in group headers.
COUNTRY_LABELS = {"GB": "UK", "US": "US", "CA": "CA", "AU": "AU", "NZ": "NZ", "IE": "IE"}

#: How many candidates are stored on an ambiguous row.
MAX_LISTED_CANDIDATES = 6


def normalize_country(value: str | None) -> str | None:
    """Return the two-letter country code for *value*, or None."""
    if not value:
        return None
    text = str(value).strip().upper()
    return COUNTRY_ALIASES.get(text, text if len(text) == 2 and text.isalpha() else None)


def country_label(value: str | None) -> str:
    """Return the label shown to the user for a country code."""
    code = normalize_country(value)
    if code is None:
        return ""
    return COUNTRY_LABELS.get(code, code)


def _normalize_title(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    cleaned = "".join(char if char.isalnum() else " " for char in text)
    return " ".join(cleaned.split())


@dataclass(frozen=True)
class ShowIdentity:
    """The show a group of episodes belongs to, as read from names."""

    title: str
    year: int | None = None
    country: str | None = None

    @property
    def key(self) -> str:
        """Stable key that keeps differently hinted shows apart."""
        return f"{_normalize_title(self.title)}|{self.year or ''}|{self.country or ''}"

    @property
    def label(self) -> str:
        """Human label for the group header, e.g. ``The Office (UK)``."""
        text = self.title.strip() or "Unknown show"
        code = country_label(self.country)
        if code:
            text = f"{text} ({code})"
        if self.year is not None:
            text = f"{text} ({self.year})"
        return text


@dataclass
class ShowGroup:
    """Every planned episode that belongs to one show identity."""

    identity: ShowIdentity
    actions: list[PlannedAction] = field(default_factory=list)

    @property
    def key(self) -> str:
        return self.identity.key

    @property
    def label(self) -> str:
        return self.identity.label

    @property
    def episode_count(self) -> int:
        return len(self.actions)

    @property
    def show_folder(self):
        """Return the existing (or planned) show folder reported by the actions."""
        for action in self.actions:
            folder = action.media.show_folder or action.show_folder
            if folder is not None:
                return folder
        return None


def is_episode_action(action: PlannedAction) -> bool:
    """Return True for a move action that plans an episode."""
    if action.action_type is not ActionType.MOVE:
        return False
    kind = getattr(action.media, "kind", None) or getattr(action.media.parsed, "media_kind", None)
    return kind is MediaKind.EPISODE or getattr(action.media.parsed, "season", None) is not None


def identity_for_media(media: Any) -> ShowIdentity:
    """Read the show identity from a scanned file and the folder around it.

    The year falls back to the show folder name (``The Office (2001)``), so two
    shows with the same title in a library never share one group unless their
    names really carry no distinguishing hint.
    """
    parsed = media.parsed
    year = parsed.year
    if year is None:
        folder = getattr(media, "show_folder", None)
        if folder is not None:
            from cinefold.core.library import folder_hint

            _, hint_year = folder_hint(folder)
            year = hint_year
    return ShowIdentity(
        title=(parsed.title or "").strip(),
        year=year,
        country=normalize_country(parsed.country),
    )


def show_identity_for_action(action: PlannedAction) -> ShowIdentity:
    """Read the show identity from a planned episode action."""
    return identity_for_media(action.media)


def group_actions(actions: list[PlannedAction]) -> list[ShowGroup]:
    """Group episode actions by show identity, keeping first-seen order.

    Actions are annotated with their group key and label so the GUI can show a
    header without recomputing the grouping.
    """
    groups: dict[str, ShowGroup] = {}
    for action in actions:
        if not is_episode_action(action):
            continue
        identity = show_identity_for_action(action)
        group = groups.get(identity.key)
        if group is None:
            group = ShowGroup(identity=identity)
            groups[identity.key] = group
        group.actions.append(action)
        action.identity = identity.key
        action.show_label = identity.label
    return list(groups.values())


class ShowLookup(Protocol):
    """The TMDb operations show matching needs."""

    def search_tv(self, title: str, year: int | None = None) -> list[Any]: ...

    def get_tv(self, show_id: int) -> Any: ...


@dataclass
class ShowResolution:
    """The chosen show for one identity, plus the candidates the user can see."""

    identity: ShowIdentity
    best: Any = None
    full: Any = None
    score: float = 0.0
    ambiguous: bool = False
    reason: str = ""
    warnings: list[str] = field(default_factory=list)
    candidates: list[dict[str, Any]] = field(default_factory=list)


def _similarity(left: str, right: str) -> float:
    from difflib import SequenceMatcher

    first, second = _normalize_title(left), _normalize_title(right)
    if not first or not second:
        return 0.0
    if first == second:
        return 1.0
    return SequenceMatcher(None, first, second).ratio()


def _show_countries(show: Any) -> tuple[str, ...]:
    raw = getattr(show, "countries", None) or getattr(show, "origin_country", None) or ()
    if isinstance(raw, str):
        raw = (raw,)
    codes = (normalize_country(str(item)) for item in raw)
    return tuple(code for code in codes if code)


def _show_year(show: Any) -> int | None:
    year = getattr(show, "year", None)
    if isinstance(year, int):
        return year
    first_air = getattr(show, "first_air_date", None)
    if isinstance(first_air, str) and len(first_air) >= 4 and first_air[:4].isdigit():
        return int(first_air[:4])
    return None


def score_show(identity: ShowIdentity, show: Any) -> float:
    """Score how well *show* fits an identity, including country hints."""
    score = _similarity(identity.title, getattr(show, "title", "") or "")
    original = getattr(show, "original_title", None)
    if original:
        score = max(score, _similarity(identity.title, original))
    for alternative in getattr(show, "alternative_titles", ()) or ():
        score = max(score, _similarity(identity.title, alternative))
    show_year = _show_year(show)
    if identity.year is not None and show_year is not None:
        if show_year == identity.year:
            score += 0.15
        elif abs(show_year - identity.year) <= 1:
            score += 0.05
        else:
            score -= 0.25
    hint = normalize_country(identity.country)
    countries = _show_countries(show)
    if hint and countries:
        score += 0.25 if hint in countries else -0.10
    return max(0.0, min(1.0, score))


def _candidate_entry(show: Any, score: float = 0.0) -> dict[str, Any]:
    return {
        "tmdb_id": getattr(show, "tmdb_id", None),
        "imdb_id": getattr(show, "imdb_id", None),
        "title": getattr(show, "title", ""),
        "year": _show_year(show),
        "director": None,
        "countries": list(_show_countries(show)),
        "runtime": None,
        "seasons": getattr(show, "seasons", None),
        "poster_path": getattr(show, "poster_path", None),
        "score": round(score, 3),
    }


def _detail(tmdb: ShowLookup, show: Any) -> Any:
    """Return the full TMDb record for *show* when the client can provide it."""
    if _show_countries(show) and getattr(show, "seasons", None) is not None:
        return show
    show_id = getattr(show, "tmdb_id", None)
    if show_id is None:
        return show
    try:
        return tmdb.get_tv(show_id)
    except (TmdbError, TmdbAuthError):
        return show


def _cache(tmdb: ShowLookup) -> dict:
    cache = getattr(tmdb, "_cinefold_group_cache", None)
    if not isinstance(cache, dict):
        cache = {}
    import contextlib

    with contextlib.suppress(Exception):
        tmdb._cinefold_group_cache = cache
    return cache


def resolve_show(identity: ShowIdentity, tmdb: ShowLookup) -> ShowResolution:
    """Search TMDb once per identity and pick the best show.

    Country and year hints from the file or folder name break a tie between
    same-title shows (The Office US vs UK). When the hints cannot separate the
    candidates the resolution is marked ambiguous and lists them for review.
    """
    cache = _cache(tmdb)
    if identity.key in cache:
        return cache[identity.key]

    try:
        candidates = tmdb.search_tv(identity.title, identity.year)
    except TmdbAuthError:
        raise
    except TmdbError:
        candidates = []
    if not candidates and identity.year is not None:
        try:
            candidates = tmdb.search_tv(identity.title)
        except TmdbAuthError:
            raise
        except TmdbError:
            candidates = []
    if not candidates:
        resolution = ShowResolution(
            identity=identity, reason="No match was found for this show."
        )
        cache[identity.key] = resolution
        return resolution

    seen: set[Any] = set()
    unique: list[Any] = []
    for show in candidates:
        show_id = getattr(show, "tmdb_id", None)
        if show_id in seen:
            continue
        seen.add(show_id)
        unique.append(show)

    ranked = sorted(
        ((score_show(identity, show), show) for show in unique),
        key=lambda pair: pair[0],
        reverse=True,
    )
    best_score, best = ranked[0]
    ambiguous = False
    reason = ""
    if len(ranked) > 1:
        runner_score, runner = ranked[1]
        if best_score - runner_score < AMBIGUITY_MARGIN and getattr(
            runner, "tmdb_id", None
        ) != getattr(best, "tmdb_id", None):
            ambiguous = True
            reason = (
                "Several shows are equally plausible; pick the right one with Change match."
            )

    warnings: list[str] = []
    wanted = _normalize_title(identity.title)
    collisions = [
        show
        for _score, show in ranked
        if _normalize_title(getattr(show, "title", "")) == wanted
        or _normalize_title(getattr(show, "original_title", "") or "") == wanted
        or any(
            _normalize_title(alt) == wanted
            for alt in (getattr(show, "alternative_titles", ()) or ())
        )
    ]
    best_year = _show_year(best)
    best_countries = _show_countries(best)
    hint = normalize_country(identity.country)
    if len(collisions) > 1:
        basis_parts: list[str] = []
        if identity.year is not None and best_year == identity.year:
            basis_parts.append("year")
        if hint and hint in best_countries:
            basis_parts.append("country")
        basis = " and ".join(basis_parts) or "closest name"
        years = ", ".join(str(_show_year(show) or "?") for show in collisions[:5])
        warnings.append(
            f"{len(collisions)} shows named '{getattr(best, 'title', '')}' ({years}); "
            f"picked {best_year or '?'} by {basis}."
        )
    if identity.year is not None and best_year is not None and best_year != identity.year:
        warnings.append(f"The name or folder says {identity.year}, but the match is {best_year}.")
    if hint and best_countries and hint not in best_countries:
        warnings.append(f"The name hints {hint}, but the match lists {', '.join(best_countries)}.")
    if identity.year is None and not hint and len(ranked) > 1:
        warnings.append("No year or country was available; the closest show name was picked.")

    full = _detail(tmdb, best)
    listed = [_candidate_entry(show, score=score) for score, show in ranked[:MAX_LISTED_CANDIDATES]]
    resolution = ShowResolution(
        identity=identity,
        best=best,
        full=full,
        score=best_score,
        ambiguous=ambiguous,
        reason=reason,
        warnings=warnings,
        candidates=listed,
    )
    cache[identity.key] = resolution
    return resolution


def find_group(groups: list[ShowGroup], text: str) -> ShowGroup | None:
    """Find a group by label, identity key, or one of its file names."""
    wanted = (text or "").strip()
    if not wanted:
        return None
    folded = wanted.casefold()
    for group in groups:
        if folded in {group.key.casefold(), group.label.casefold()}:
            return group
    for group in groups:
        for action in group.actions:
            if action.source.name.casefold() == folded:
                return group
    # Accept the bare title when it is unique.
    matches = [group for group in groups if group.identity.title.casefold() == folded]
    return matches[0] if len(matches) == 1 else None
