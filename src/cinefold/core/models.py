"""Core data structures shared by the CLI, the GUI, and the executor."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class PlanStatus(StrEnum):
    """Outcome of planning a single file."""

    READY = "ready"
    REVIEW = "review"
    SKIP = "skip"
    ERROR = "error"


class MediaKind(StrEnum):
    """What kind of media a scanned file contains."""

    MOVIE = "movie"
    EPISODE = "episode"


class MatchTier(StrEnum):
    """How sure CineFold is about a match.

    ``HIGH`` rows are checked with no warning, ``MEDIUM`` rows are checked but
    carry a short human-readable warning, and ``LOW`` rows stay unchecked and
    are planned as ``REVIEW``.
    """

    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"

    @property
    def label(self) -> str:
        """Return the short label shown next to a row."""
        return {
            MatchTier.HIGH: "High confidence",
            MatchTier.MEDIUM: "Warning",
            MatchTier.LOW: "Needs review",
        }[self]


class ActionType(StrEnum):
    """What a plan item does when applied."""

    MOVE = "move"
    SET_ICON = "set_icon"
    RENAME_FOLDER = "rename_folder"
    INFO_PAGE = "info_page"

    @property
    def label(self) -> str:
        """Return the short human label shown in the GUI and CLI."""
        return {
            ActionType.MOVE: "Move",
            ActionType.SET_ICON: "Set icon",
            ActionType.RENAME_FOLDER: "Rename folder",
            ActionType.INFO_PAGE: "Info page",
        }[self]


@dataclass(frozen=True)
class ParsedName:
    """Title and year extracted from a file name."""

    title: str
    year: int | None
    confidence: float
    source: str
    raw: str = ""
    media_kind: MediaKind = MediaKind.MOVIE
    season: int | None = None
    episodes: tuple[int, ...] = ()
    episode_title: str | None = None
    absolute: bool = False
    #: Two-letter origin country guessed from the name, e.g. ``GB`` for "UK".
    country: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "year": self.year,
            "confidence": self.confidence,
            "source": self.source,
            "media_kind": self.media_kind.value,
            "season": self.season,
            "episodes": list(self.episodes),
            "episode_title": self.episode_title,
            "absolute": self.absolute,
            "country": self.country,
        }


@dataclass(frozen=True)
class MediaFile:
    """A video file found by the scanner."""

    path: Path
    parsed: ParsedName
    kind: MediaKind = MediaKind.MOVIE
    #: Folder the user browsed (the scan root), used for placement.
    library_root: Path | None = None
    #: Detected show folder around this file, when it already exists.
    show_folder: Path | None = None
    #: Detected season folder around this file, when it already exists.
    season_folder: Path | None = None

    def __post_init__(self) -> None:
        # Keep ``kind`` in sync with the parsed name when callers omit it.
        if self.kind is None:
            object.__setattr__(self, "kind", self.parsed.media_kind)


@dataclass(frozen=True)
class TmdbMovie:
    """The subset of a TMDb movie record that CineFold uses."""

    tmdb_id: int
    title: str
    original_title: str | None
    year: int | None
    poster_path: str | None
    vote_average: float | None = None
    #: Runtime in minutes from the TMDb details endpoint, when loaded.
    runtime: int | None = None
    #: Origin/production countries (two-letter codes) from TMDb details.
    countries: tuple[str, ...] = ()
    #: Alternative titles from TMDb, used when the file name is another language.
    alternative_titles: tuple[str, ...] = ()
    #: IMDb id (``tt0137523``) when the provider is keyed on IMDb ids.
    imdb_id: str | None = None


# Aliases used for TV shows so callers can name them either way.
@dataclass(frozen=True)
class TmdbShow:
    """The subset of a TMDb TV show record that CineFold uses."""

    tmdb_id: int
    title: str
    original_title: str | None
    year: int | None
    poster_path: str | None
    vote_average: float | None = None
    #: Origin countries from TMDb (two-letter codes), e.g. ``("GB",)``.
    countries: tuple[str, ...] = ()
    #: Number of seasons TMDb lists for the show, when known.
    seasons: int | None = None
    #: Alternative titles, used when the file name is in another language.
    alternative_titles: tuple[str, ...] = ()
    #: IMDb id (``tt0386676``) when the provider is keyed on IMDb ids.
    imdb_id: str | None = None


TmdbSeries = TmdbShow
TmdbTv = TmdbShow
TmdbTvShow = TmdbShow


@dataclass(frozen=True)
class TmdbEpisode:
    """One episode inside a TMDb season."""

    season: int
    episode: int
    title: str | None = None


@dataclass(frozen=True)
class TmdbSeason:
    """A TMDb season: its poster and episode list."""

    season_number: int
    poster_path: str | None = None
    episodes: list[TmdbEpisode] = field(default_factory=list)


@dataclass
class MovieMatch:
    """A TMDb candidate selected for a parsed file name."""

    movie: Any
    director: str | None
    score: float
    ambiguous: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        movie = self.movie
        poster_path = getattr(movie, "poster_path", None)
        tmdb_id = getattr(movie, "tmdb_id", None)
        title = getattr(movie, "title", None)
        year = getattr(movie, "year", None)
        original_title = getattr(movie, "original_title", None)
        return {
            "tmdb_id": tmdb_id,
            "imdb_id": getattr(movie, "imdb_id", None),
            "title": title,
            "original_title": original_title,
            "year": year,
            "director": self.director,
            "poster_path": poster_path,
            "score": round(self.score, 3),
            "ambiguous": self.ambiguous,
        }


@dataclass
class PlannedAction:
    """What CineFold intends to do with one video file."""

    media: MediaFile
    folder: Path
    target: Path
    folder_name: str
    status: PlanStatus
    reason: str = ""
    match: MovieMatch | None = None
    sidecars: list[Path] = field(default_factory=list)
    #: True when the user picked this TMDb movie by hand instead of the planner.
    manual: bool = False
    # Series-specific fields.
    show_folder: Path | None = None
    season_number: int | None = None
    episode_numbers: tuple[int, ...] = ()
    season_poster_path: str | None = None
    show_match: MovieMatch | None = None
    sidecar_targets: list[str] | None = None
    #: What applying this item does: move a file, set an icon, or rename a folder.
    action_type: ActionType = ActionType.MOVE
    #: Stable identity of the show this episode belongs to (see shows.py).
    identity: str = ""
    #: Human label for the show group, e.g. ``The Office (UK)``.
    show_label: str = ""
    #: TMDb candidates listed on an ambiguous row so the user can pick quickly.
    candidates: list[dict[str, Any]] = field(default_factory=list)
    #: Match confidence tier; LOW items are always planned as REVIEW.
    tier: MatchTier = MatchTier.LOW
    #: Short reasons a HIGH match was downgraded to MEDIUM.
    warnings: list[str] = field(default_factory=list)
    # Phase C: folder-as-unit and subtitle placement.
    #: Source folder that moves as one unit with this video, when detected.
    unit_folder: Path | None = None
    #: Extra files inside *unit_folder* that travel with the video untouched.
    unit_extras: list[Path] = field(default_factory=list)
    #: Final names (inside *folder*) for the subtitle files in *sidecars*.
    sidecar_target_names: list[str] = field(default_factory=list)
    #: Subtitles that could not be paired; they stay in place and are reported.
    unmatched_subtitles: list[Path] = field(default_factory=list)
    #: True when an already organized item would be reorganized (C4 opt-in).
    reorganize: bool = False
    #: Payload for an INFO_PAGE action: plot, cast, poster and so on.
    info: dict[str, Any] | None = None

    @property
    def source(self) -> Path:
        return self.media.path

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": str(self.source),
            "folder": str(self.folder),
            "target": str(self.target),
            "folder_name": self.folder_name,
            "status": self.status.value,
            "reason": self.reason,
            "parsed": self.media.parsed.to_dict(),
            "match": self.match.to_dict() if self.match else None,
            "sidecars": [str(path) for path in self.sidecars],
            "manual": self.manual,
            "show_folder": str(self.show_folder) if self.show_folder is not None else None,
            "season_number": self.season_number,
            "episode_numbers": list(self.episode_numbers),
            "action_type": self.action_type.value,
            "identity": self.identity,
            "show_label": self.show_label,
            "candidates": list(self.candidates),
            "tier": self.tier.value,
            "warnings": list(self.warnings),
            "unit_folder": str(self.unit_folder) if self.unit_folder is not None else None,
            "unit_extras": [str(path) for path in self.unit_extras],
            "sidecar_targets": list(self.sidecar_target_names),
            "unmatched_subtitles": [str(path) for path in self.unmatched_subtitles],
            "reorganize": self.reorganize,
            "info": self.info,
        }


@dataclass
class RunLog:
    """A single apply run, as stored on disk for undo."""

    run_id: str
    started_at: str
    finished_at: str | None
    root: str
    template: str
    app_version: str
    entries: list[dict[str, Any]] = field(default_factory=list)
    undone_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "root": self.root,
            "template": self.template,
            "app_version": self.app_version,
            "entries": self.entries,
            "undone_at": self.undone_at,
        }
