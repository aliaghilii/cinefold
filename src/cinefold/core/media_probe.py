"""Read how long a video file runs, using the optional pymediainfo wrapper.

Runtime is only a matching hint. When pymediainfo or the MediaInfo library is
missing, or the file cannot be parsed, the probe returns ``None`` and matching
continues exactly as before. Nothing here ever raises for a bad file and no
external program (ffmpeg/ffprobe) is started.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["probe_duration_minutes", "probe_quality"]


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


def _resolution_label(height: object) -> str | None:
    """Map a pixel height to the resolution label used in quality tags."""
    try:
        value = int(float(height))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    if value >= 1800:
        return "2160p"
    if value >= 900:
        return "1080p"
    if value >= 600:
        return "720p"
    if value >= 500:
        return "576p"
    return "480p"


def _codec_label(fmt: object) -> str | None:
    """Map a MediaInfo format string to the codec spelling of the tag."""
    text = str(fmt or "").casefold()
    if "avc" in text or "h.264" in text or "h264" in text:
        return "x264"
    if "hevc" in text or "h.265" in text or "h265" in text:
        return "x265"
    if "vp9" in text:
        return "VP9"
    if "av1" in text:
        return "AV1"
    return None


def probe_quality(path: Path | str) -> dict[str, str | None]:
    """Return ``{"resolution": ..., "codec": ...}`` read from *path*.

    Only used when the file name does not already say the resolution or the
    codec. Any failure (no library, unreadable file) yields empty values and
    never raises.
    """
    result: dict[str, str | None] = {"resolution": None, "codec": None}
    try:
        from pymediainfo import MediaInfo
    except Exception:  # noqa: BLE001 - optional dependency
        return result
    try:
        info = MediaInfo.parse(str(path))
    except Exception:  # noqa: BLE001 - unreadable file is simply unknown
        return result
    for track in getattr(info, "tracks", None) or ():
        if getattr(track, "track_type", None) != "Video":
            continue
        result["resolution"] = _resolution_label(getattr(track, "height", None))
        result["codec"] = _codec_label(getattr(track, "format", None))
        break
    return result
