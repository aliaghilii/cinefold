"""Read how long a video file runs, using the optional pymediainfo wrapper.

Runtime is only a matching hint. When pymediainfo or the MediaInfo library is
missing, or the file cannot be parsed, the probe returns ``None`` and matching
continues exactly as before. Nothing here ever raises for a bad file and no
external program (ffmpeg/ffprobe) is started.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["probe_duration_minutes"]


def _minutes(milliseconds: object) -> int | None:
    """Turn a MediaInfo duration in milliseconds into whole minutes."""
    try:
        value = float(milliseconds)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    return max(1, round(value / 60_000))


def probe_duration_minutes(path: Path | str) -> int | None:
    """Return the rounded duration of *path* in minutes, or ``None``.

    The video track is preferred; the general track is a fallback for
    containers that only expose a total duration. Any import, parse, or
    permission problem is treated as "no duration available".
    """
    try:
        from pymediainfo import MediaInfo
    except Exception:  # noqa: BLE001 - an optional dependency must never break a scan
        return None
    try:
        info = MediaInfo.parse(str(path))
    except Exception:  # noqa: BLE001 - an unreadable file is simply unknown
        return None
    tracks = getattr(info, "tracks", None) or ()
    for wanted in ("Video", "General"):
        for track in tracks:
            if getattr(track, "track_type", None) != wanted:
                continue
            minutes = _minutes(getattr(track, "duration", None))
            if minutes is not None:
                return minutes
    return None
