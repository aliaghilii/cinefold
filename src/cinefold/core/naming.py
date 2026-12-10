"""Parse movie file names and turn them into safe folder names.

Two parsers run for every file name:

* ``guessit`` understands release tags, groups, and edge cases well.
* a small regex/first-year parser is used as a fallback and to recover titles
  that ``guessit`` truncates (for example ``Spider-Man`` becomes ``Man``).

Both results are combined; the planner then validates the title against TMDb
before anything is moved.
"""

from __future__ import annotations

import datetime as dt
import os
import re
import unicodedata
from string import Formatter
from typing import Any

from guessit import guessit

from cinefold.core.errors import SettingsError
from cinefold.core.models import MediaKind, ParsedName
from cinefold.core.paths import WINDOWS_ILLEGAL_CHARS, WINDOWS_RESERVED_NAMES

DEFAULT_MAX_FOLDER_NAME_LENGTH = 120
MIN_PLAUSIBLE_YEAR = 1888

CONFIDENCE_REGEX_WITH_YEAR = 0.9
CONFIDENCE_GUESSIT = 0.75
CONFIDENCE_GUESSIT_NO_YEAR = 0.7
CONFIDENCE_FALLBACK = 0.4

_SEPARATORS = re.compile(r"[._]+")
_BRACKETS = re.compile(r"[\[\](){}]")
_WHITESPACE = re.compile(r"\s+")
_TITLE_EDGE_CHARS = " \t\r\n-–—,;:|/\\"

#: Tokens that mark the start of release information rather than the title.
_RELEASE_TOKENS = frozenset(
    {
        "480p",
        "576p",
        "720p",
        "1080p",
        "1080i",
        "2160p",
        "4k",
        "uhd",
        "bluray",
        "blu-ray",
        "brrip",
        "bdrip",
        "webrip",
        "web-dl",
        "webdl",
        "hdtv",
        "hdrip",
        "dvdrip",
        "dvd",
        "hdcam",
        "xvid",
        "divx",
        "x264",
        "x265",
        "h264",
        "h265",
        "hevc",
        "avc",
        "10bit",
        "8bit",
        "aac",
        "ac3",
        "eac3",
        "dts",
        "ddp",
        "truehd",
        "atmos",
        "mp3",
        "flac",
        "opus",
        "yify",
        "yts",
        "rarbg",
        "proper",
        "repack",
        "extended",
        "remastered",
        "unrated",
        "imax",
        "hdr",
        "hdr10",
        "dovi",
        "dolby",
        "vision",
        "multi",
        "dual",
        "dubbed",
        "korean",
        "subs",
    }
)


# ---------------------------------------------------------------------------
# Folder names
# ---------------------------------------------------------------------------


def sanitize_folder_name(name: str, max_length: int = DEFAULT_MAX_FOLDER_NAME_LENGTH) -> str:
    """Return *name* as a folder name that Windows accepts.

    Illegal characters and control characters become spaces, whitespace and
    trailing dots/spaces are trimmed, reserved device names are prefixed, and
    overly long names are truncated. Persian and other Unicode text is kept.
    """
    text = unicodedata.normalize("NFC", name or "")
    text = "".join(
        " " if char in WINDOWS_ILLEGAL_CHARS or ord(char) < 32 or ord(char) == 127 else char
        for char in text
    )
    text = _WHITESPACE.sub(" ", text).strip()
    text = text.rstrip(" .")
    if not text:
        return "Untitled"
    if text.split(".")[0].upper() in WINDOWS_RESERVED_NAMES:
        text = f"_{text}"
    if len(text) > max_length:
        text = text[:max_length].rstrip(" .")
    return text or "Untitled"


def validate_template(template: str) -> None:
    """Raise :class:`SettingsError` if *template* is not a usable folder template."""
    if not isinstance(template, str) or not template.strip():
        raise SettingsError("The folder template must not be empty.")
    allowed = ("director", "title", "year", "original_title", "tmdb_id", "imdb_id")
    fields: set[str] = set()
    for _literal, field_name, format_spec, conversion in Formatter().parse(template):
        if field_name is None:
            continue
        if field_name not in allowed:
            allowed_text = ", ".join("{" + name + "}" for name in allowed)
            raise SettingsError(
                f"Unknown template field {{{field_name}}}. Allowed fields: {allowed_text}."
            )
        if format_spec or conversion:
            raise SettingsError("Format specifiers and conversions are not supported.")
        fields.add(field_name)
    if "title" not in fields:
        raise SettingsError("The folder template must contain {title}.")


def render_folder_name(
    template: str,
    *,
    title: str,
    director: str | None = None,
    year: int | None = None,
    original_title: str | None = None,
    tmdb_id: int | None = None,
    imdb_id: str | None = None,
) -> str:
    """Render *template* with the given values and sanitize the result.

    Placeholders with no value are dropped together with the separators that
    would otherwise dangle (``"{director}- {title} {year}"`` with no director
    still yields ``"Frenzy 1972"`` rather than ``"- Frenzy 1972"``).
    """
    values = {
        "director": director or "",
        "title": title or "",
        "year": "" if year is None else str(year),
        "original_title": original_title or "",
        "tmdb_id": "" if tmdb_id is None else str(tmdb_id),
        "imdb_id": imdb_id or "",
    }
    try:
        rendered = template.format_map(values)
    except KeyError as exc:  # pragma: no cover - validate_template blocks this
        raise SettingsError(f"Unknown template field: {exc}") from exc
    text = _WHITESPACE.sub(" ", rendered)
    for empty_pair in (r"\(\s*\)", r"\[\s*\]", r"\{\s*\}"):
        text = re.sub(empty_pair, " ", text)
    text = re.sub(r"\s*[-–—]\s*[-–—]\s*", " - ", text)
    text = re.sub(r"\s*,\s*,+\s*", ", ", text)
    text = text.strip()
    text = re.sub(r"^[\s\-–—,;:|/]+", "", text)
    text = re.sub(r"[\s\-–—,;:|/]+$", "", text)
    text = re.sub(r"\s+([,;:])", r"\1", text)
    text = _WHITESPACE.sub(" ", text).strip()
    return sanitize_folder_name(text)


# ---------------------------------------------------------------------------
# File names
# ---------------------------------------------------------------------------


def _plausible_year(value: int) -> bool:
    return MIN_PLAUSIBLE_YEAR <= value <= dt.date.today().year + 1


def _tokenize(stem: str) -> list[str]:
    text = unicodedata.normalize("NFC", stem)
    text = _SEPARATORS.sub(" ", text)
    text = _BRACKETS.sub(" ", text)
    return text.split()


def _clean_title(text: str) -> str:
    text = _WHITESPACE.sub(" ", text or "").strip()
    text = text.strip(_TITLE_EDGE_CHARS)
    return _WHITESPACE.sub(" ", text).strip()


def _is_release_token(token: str) -> bool:
    normalized = token.lower().strip("-–—")
    if normalized in _RELEASE_TOKENS:
        return True
    base = normalized.split("-")[0]
    return base in _RELEASE_TOKENS


def _strip_trailing_release_tokens(tokens: list[str]) -> list[str]:
    remaining = list(tokens)
    while remaining and _is_release_token(remaining[-1]):
        remaining.pop()
    return remaining


def _find_year(tokens: list[str]) -> tuple[int | None, int | None]:
    """Return ``(index, year)`` of the release year in *tokens*.

    A leading four-digit number is treated as part of the title (for example
    ``2001 A Space Odyssey`` or ``1917``), so the search continues after it.
    """
    for index, token in enumerate(tokens):
        if index == 0 or len(token) != 4 or not token.isdigit():
            continue
        year = int(token)
        if _plausible_year(year):
            return index, year
    return None, None


def _parse_with_regex(stem: str) -> tuple[str, int | None]:
    tokens = _tokenize(stem)
    if not tokens:
        return "", None
    year_index, year = _find_year(tokens)
    if year_index is not None:
        title_tokens = _strip_trailing_release_tokens(tokens[:year_index])
    else:
        title_tokens = _strip_trailing_release_tokens(tokens)
    title = _clean_title(" ".join(title_tokens))
    if not title:
        title = _clean_title(" ".join(tokens))
    return title, year


def _parse_with_guessit(stem: str) -> tuple[str, int | None]:
    try:
        result = guessit(stem)
    except Exception:  # noqa: BLE001 - guessit must never break a scan
        return "", None
    title = result.get("title")
    if isinstance(title, list):
        title = title[0] if title else None
    year = result.get("year")
    if isinstance(year, list):
        year = year[0] if year else None
    cleaned = _clean_title(_SEPARATORS.sub(" ", str(title))) if title else ""
    parsed_year = int(year) if isinstance(year, int) and _plausible_year(year) else None
    return cleaned, parsed_year


def _compare_form(text: str) -> str:
    return _WHITESPACE.sub(" ", text).strip().casefold()


def _prefer_title(guessit_title: str, regex_title: str) -> tuple[str, bool]:
    """Pick the better of two titles; returns ``(title, came_from_regex)``."""
    if not guessit_title:
        return regex_title, True
    if not regex_title:
        return guessit_title, False
    guessit_form = _compare_form(guessit_title)
    regex_form = _compare_form(regex_title)
    if guessit_form == regex_form:
        return guessit_title, False
    if regex_form.endswith(guessit_form) or regex_form.startswith(guessit_form):
        return regex_title, True
    if guessit_form.endswith(regex_form) or guessit_form.startswith(regex_form):
        return guessit_title, False
    return regex_title, True


def _has_explicit_season(stem: str) -> bool:
    return bool(
        re.search(r"S\d{1,2}E\d", stem, re.IGNORECASE)
        or re.search(r"\bSeason\s*\d", stem, re.IGNORECASE)
        or re.search(r"\b\d+x\d+\b", stem, re.IGNORECASE)
    )


def _normalize_country(value: Any) -> str | None:
    """Return a two-letter country code from a guessit country value."""
    if value is None:
        return None
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None:
        return None
    alpha2 = getattr(value, "alpha2", None)
    if isinstance(alpha2, str) and len(alpha2) == 2:
        return alpha2.upper()
    text = str(value).strip().upper()
    return text if len(text) == 2 and text.isalpha() else None


def _normalize_episodes(value: Any) -> tuple[int, ...]:
    if value is None:
        return ()
    if isinstance(value, list):
        result: list[int] = []
        for item in value:
            try:
                result.append(int(item))
            except (TypeError, ValueError):
                continue
        return tuple(result)
    try:
        return (int(value),)
    except (TypeError, ValueError):
        return ()


def parse_filename(filename: str) -> ParsedName:
    """Extract a title and a year from a movie or episode file name.

    Never raises for malformed input; instead a low confidence is reported so
    the planner can flag the file for manual review.
    """
    name = os.path.basename(os.fspath(filename))
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if not stem.strip():
        return ParsedName(title="", year=None, confidence=0.0, source="fallback", raw=filename)

    try:
        guess = guessit(stem)
    except Exception:  # noqa: BLE001 - guessit must never break a scan
        guess = {}

    if isinstance(guess, dict) and guess.get("type") == "episode":
        title = guess.get("title")
        if isinstance(title, list):
            title = title[0] if title else None
        title = _clean_title(_SEPARATORS.sub(" ", str(title))) if title else ""
        year = guess.get("year")
        if isinstance(year, list):
            year = year[0] if year else None
        parsed_year = int(year) if isinstance(year, int) and _plausible_year(year) else None
        season = guess.get("season")
        try:
            season = int(season) if season is not None else None
        except (TypeError, ValueError):
            season = None
        episodes = _normalize_episodes(guess.get("episode"))
        episode_title = guess.get("episode_title")
        if isinstance(episode_title, list):
            episode_title = episode_title[0] if episode_title else None
        episode_title = _clean_title(episode_title) if isinstance(episode_title, str) else None
        country = _normalize_country(guess.get("country"))
        explicit = _has_explicit_season(stem)
        absolute = not explicit
        confidence = CONFIDENCE_GUESSIT if explicit else CONFIDENCE_GUESSIT_NO_YEAR
        if not title:
            confidence = 0.0
        return ParsedName(
            title=title,
            year=parsed_year,
            confidence=confidence,
            source="guessit",
            raw=filename,
            media_kind=MediaKind.EPISODE,
            season=season,
            episodes=episodes,
            episode_title=episode_title,
            absolute=absolute,
            country=country,
        )

    guessit_title, guessit_year = _parse_with_guessit(stem)
    regex_title, regex_year = _parse_with_regex(stem)
    title, used_regex_title = _prefer_title(guessit_title, regex_title)
    year = regex_year if regex_year is not None else guessit_year

    if regex_year is not None:
        confidence = CONFIDENCE_REGEX_WITH_YEAR
        source = "regex"
    elif used_regex_title:
        confidence = CONFIDENCE_GUESSIT
        source = "regex"
    elif guessit_title:
        confidence = CONFIDENCE_GUESSIT if guessit_year else CONFIDENCE_GUESSIT_NO_YEAR
        source = "guessit"
    else:
        confidence = CONFIDENCE_FALLBACK if title else 0.0
        source = "fallback"

    # "2001 A Space Odyssey" is a title, not a release year: a leading number
    # that survived into the title was not a year.
    if regex_year is None and year is not None and title.startswith(str(year)):
        year = None

    if not title:
        confidence = 0.0

    return ParsedName(
        title=title,
        year=year,
        confidence=confidence,
        source=source,
        raw=filename,
        country=_normalize_country(guess.get("country")) if isinstance(guess, dict) else None,
    )


# ---------------------------------------------------------------------------
# Series / episode helpers
# ---------------------------------------------------------------------------


def render_season_folder_name(template: str, season: int | None) -> str:
    """Render a season folder name, zero-padding the season number."""
    number = 0 if season is None else int(season)
    padded = f"{number:02d}"
    text = (
        (template or "Season {season}")
        .replace("{season}", padded)
        .replace("{season_number}", padded)
    )
    return sanitize_folder_name(text)


#: Resolution tokens recognised in release names, normalised to a label.
_QUALITY_LABELS = {
    "2160p": "2160p",
    "1080p": "1080p",
    "1080i": "1080i",
    "720p": "720p",
    "576p": "576p",
    "480p": "480p",
    "4k": "2160p",
    "uhd": "2160p",
}

_QUALITY_PATTERN = re.compile(
    r"(?<![\w])(2160p|1080[pi]|720p|576p|480p|4k|uhd)(?![\w])", re.IGNORECASE
)

#: guessit source names mapped to the spelling used in the quality tag.
_SOURCE_LABELS = {
    "bluray": "BluRay",
    "blu-ray": "BluRay",
    "brrip": "BluRay",
    "bdrip": "BluRay",
    "web": "WEB",
    "web-dl": "WEB-DL",
    "webdl": "WEB-DL",
    "webrip": "WEBRip",
    "hdtv": "HDTV",
    "hdrip": "HDRip",
    "dvd": "DVD",
    "dvdrip": "DVDRip",
    "hdcam": "HDCAM",
    "hd cam": "HDCAM",
    "cam": "CAM",
}

#: guessit video codec names mapped to the spelling used in the tag.
_CODEC_LABELS = {
    "h.264": "x264",
    "h264": "x264",
    "avc": "x264",
    "x264": "x264",
    "h.265": "x265",
    "h265": "x265",
    "hevc": "x265",
    "x265": "x265",
    "vp9": "VP9",
    "av1": "AV1",
    "xvid": "XviD",
    "divx": "DivX",
}


def _guessit_first(guess: Any, key: str) -> Any:
    value = guess.get(key) if isinstance(guess, dict) else None
    if isinstance(value, list):
        value = value[0] if value else None
    return value


def _clean_tag_token(value: Any, mapping: dict[str, str] | None = None) -> str | None:
    text = str(value or "").strip()
    if not text:
        return None
    if mapping is not None:
        mapped = mapping.get(text.casefold())
        if mapped:
            return mapped
    cleaned = re.sub(r"[^\w.+-]", "", text).strip(".+-")
    return cleaned or None


def build_quality_tag(
    *,
    resolution: str | None = None,
    source: str | None = None,
    codec: str | None = None,
    group: str | None = None,
) -> str | None:
    """Join the quality parts that exist, e.g. ``720p BluRay x264-YIFY``.

    Missing parts collapse away entirely, so a file that only knows its
    resolution yields ``1080p`` and a file with nothing yields ``None``.
    """
    parts: list[str] = []
    resolution_clean = _clean_tag_token(resolution)
    if resolution_clean:
        parts.append(_QUALITY_LABELS.get(resolution_clean.casefold(), resolution_clean))
    source_clean = _clean_tag_token(source, _SOURCE_LABELS)
    if source_clean:
        parts.append(source_clean)
    codec_clean = _clean_tag_token(codec, _CODEC_LABELS)
    group_clean = _clean_tag_token(group)
    if codec_clean and group_clean:
        parts.append(f"{codec_clean}-{group_clean}")
    elif codec_clean:
        parts.append(codec_clean)
    elif group_clean:
        parts.append(group_clean)
    return " ".join(parts) or None


def detect_quality_tag(filename: str, media_path: Any = None) -> str | None:
    """Return the quality tag (``720p BluRay x264-YIFY``) for *filename*.

    guessit supplies resolution, source, codec and release group. When the
    name has neither resolution nor codec, MediaInfo is asked for those two
    facts (``media_path``); a missing probe simply leaves the tag shorter.
    A name that already carries the tag (``Frenzy (1972) [720p ...]``) parses
    back to the same tag, which is what keeps a second run idempotent.
    """
    name = os.path.basename(os.fspath(filename))
    stem = name.rsplit(".", 1)[0] if "." in name else name
    resolution: str | None = None
    source: str | None = None
    codec: str | None = None
    group: str | None = None
    try:
        guess = guessit(stem)
    except Exception:  # noqa: BLE001 - guessit must never break a scan
        guess = {}
    if isinstance(guess, dict):
        resolution = _clean_tag_token(_guessit_first(guess, "screen_size"))
        source = _clean_tag_token(_guessit_first(guess, "source"), _SOURCE_LABELS)
        codec = _clean_tag_token(_guessit_first(guess, "video_codec"), _CODEC_LABELS)
        group = _clean_tag_token(_guessit_first(guess, "release_group"))
        if group:
            # guessit sometimes swallows the next token (``YIFY.Sermovie``).
            group = group.split(".")[0] or None
    if source == "WEB" and re.search(r"WEB[-_. ]?DL", stem, re.IGNORECASE):
        source = "WEB-DL"
    if resolution is None:
        match = _QUALITY_PATTERN.search(stem)
        if match is not None:
            resolution = _QUALITY_LABELS.get(match.group(1).casefold())
    if media_path is not None and (resolution is None or codec is None):
        from cinefold.core.media_probe import probe_quality

        probed = probe_quality(media_path) or {}
        resolution = resolution or probed.get("resolution")
        codec = codec or probed.get("codec")
    return build_quality_tag(resolution=resolution, source=source, codec=codec, group=group)


def render_movie_filename(
    title: str,
    year: int | None,
    ext: str,
    *,
    quality_tag: str | None = None,
    template: str | None = None,
) -> str:
    """Return ``Frenzy (1972) [720p BluRay x264-YIFY].mkv`` (parts collapse)."""
    stem = f"{title} ({year})" if year is not None else str(title or "")
    if template:
        stem = render_named_stem(
            template,
            title=title,
            year=year,
            ext=ext,
            quality=quality_tag,
            season=None,
            episode=None,
            episode_title=None,
            show=title,
        )
        suffix = ext if str(ext).startswith(".") else f".{ext}"
        # A template that already contains ``{ext}`` rendered the extension;
        # appending it again would duplicate it (``.mkv.mkv``).
        if "{ext}" in template:
            cleaned = sanitize_folder_name(stem)
            if cleaned.casefold().endswith(suffix.casefold()):
                return cleaned
            return f"{cleaned}{suffix}"
        return f"{sanitize_folder_name(stem)}{suffix}"
    if quality_tag:
        stem = f"{stem} [{quality_tag}]"
    suffix = ext if str(ext).startswith(".") else f".{ext}"
    return f"{sanitize_folder_name(stem)}{suffix}"


def render_named_stem(
    template: str,
    *,
    title: str,
    year: int | None,
    ext: str,
    quality: str | None,
    season: int | None,
    episode: int | tuple[int, ...] | list[int] | None,
    episode_title: str | None,
    show: str | None = None,
    episode_titles: list[str | None] | None = None,
) -> str:
    """Render a file-name template, collapsing tokens whose value is missing.

    ``{quality}`` disappears together with its brackets when the tag is empty,
    ``{year}`` with its parentheses, and ``{episode_title}`` with its dash.
    """
    if isinstance(episode, (list, tuple)):
        episode_text = ""
        if episode:
            episode_text = f"E{int(episode[0]):02d}" + "".join(
                f"-E{int(e):02d}" for e in episode[1:]
            )
    elif episode is None:
        episode_text = ""
    else:
        episode_text = f"E{int(episode):02d}"
    if episode_title is None and episode_titles:
        joined = " & ".join(t for t in episode_titles if t)
        episode_title = joined or None
    values = {
        "title": title or "",
        "year": "" if year is None else str(year),
        "quality": quality or "",
        "ext": ext if str(ext).startswith(".") else f".{ext}",
        "season": "" if season is None else f"{int(season):02d}",
        "ss": "" if season is None else f"{int(season):02d}",
        # ``{episode}`` is the bare number so ``S{season}E{episode}`` renders
        # ``S01E01``; ``{ee}`` is the same number; ``{ep}`` carries the ``E``.
        "episode": episode_text[1:].replace("-E", "-") if episode_text else "",
        "ee": episode_text[1:].replace("-E", "-") if episode_text else "",
        "ep": episode_text,
        "episode_title": episode_title or "",
        "show": show or title or "",
        "director": "",
    }
    rendered = (template or "").format_map(values)
    for empty_pair in (r"\(\s*\)", r"\[\s*\]", r"\{\s*\}"):
        rendered = re.sub(empty_pair, " ", rendered)
    rendered = re.sub(r"\s*[-–—]\s*[-–—]\s*", " - ", rendered)
    rendered = re.sub(r"\s*-\s*$", "", rendered)
    rendered = re.sub(r"^\s*-\s*", "", rendered)
    rendered = _WHITESPACE.sub(" ", rendered).strip().rstrip(" .")
    # A collapsed ``[{quality}]`` / ``({year})`` leaves a dangling space before
    # the rendered extension (``Pilot .mkv``); drop spaces before dots.
    rendered = re.sub(r"\s+\.", ".", rendered)
    return rendered


def add_quality_tag(filename: str, tag: str | None) -> str:
    """Return *filename* with ``[tag]`` before its extension (idempotent)."""
    if not tag:
        return filename
    path = os.fspath(filename)
    marker = f" [{tag}]"
    if marker in path or f"[{tag}]" in path:
        return path
    stem, dot, suffix = path.rpartition(".")
    if not dot or not stem:
        return f"{path}{marker}"
    return f"{stem}{marker}.{suffix}"


def render_episode_filename(
    show_title: str,
    season: int | None,
    episodes: tuple[int, ...] | list[int],
    episode_title: str | None,
    ext: str,
    *,
    rename: bool = True,
    original_name: str | None = None,
    episode_titles: list[str] | None = None,
) -> str:
    """Return the new file name for an episode (or the original name)."""
    if not rename:
        return original_name or ""
    eps = list(episodes) if episodes else []
    ss = f"{(0 if season is None else int(season)):02d}"
    if len(eps) <= 1:
        ep_part = f"E{eps[0]:02d}" if eps else "E00"
    else:
        ep_part = f"E{eps[0]:02d}" + "".join(f"-E{e:02d}" for e in eps[1:])
    num_part = f"S{ss}{ep_part}"
    titles = episode_titles or []
    title_part = episode_title or ""
    if len(eps) > 1 and titles:
        joined = " & ".join(t for t in titles if t)
        if joined:
            title_part = joined
    if title_part:
        candidate = f"{show_title} - {num_part} - {title_part}{ext}"
    else:
        candidate = f"{show_title} - {num_part}{ext}"
    return sanitize_folder_name(candidate)
