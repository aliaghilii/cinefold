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


@dataclass(frozen=True)
class ParsedName:
    """Title and year extracted from a file name."""

    title: str
    year: int | None
    confidence: float
    source: str
    raw: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "year": self.year,
            "confidence": self.confidence,
            "source": self.source,
        }


@dataclass(frozen=True)
class MediaFile:
    """A video file found by the scanner."""

    path: Path
    parsed: ParsedName


@dataclass(frozen=True)
class TmdbMovie:
    """The subset of a TMDb movie record that CineFold uses."""

    tmdb_id: int
    title: str
    original_title: str | None
    year: int | None
    poster_path: str | None
    vote_average: float | None = None


@dataclass
class MovieMatch:
    """A TMDb candidate selected for a parsed file name."""

    movie: TmdbMovie
    director: str | None
    score: float
    ambiguous: bool = False
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "tmdb_id": self.movie.tmdb_id,
            "title": self.movie.title,
            "original_title": self.movie.original_title,
            "year": self.movie.year,
            "director": self.director,
            "poster_path": self.movie.poster_path,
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
