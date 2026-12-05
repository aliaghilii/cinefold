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

from guessit import guessit

from cinefold.core.errors import SettingsError
from cinefold.core.models import ParsedName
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
    allowed = ("director", "title", "year", "original_title", "tmdb_id")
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
        result = guessit(stem, {"type": "movie"})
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


def parse_filename(filename: str) -> ParsedName:
    """Extract a title and a year from a movie file name.

    Never raises for malformed input; instead a low confidence is reported so
    the planner can flag the file for manual review.
    """
    name = os.path.basename(os.fspath(filename))
    stem = name.rsplit(".", 1)[0] if "." in name else name
    if not stem.strip():
        return ParsedName(title="", year=None, confidence=0.0, source="fallback", raw=filename)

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

    return ParsedName(title=title, year=year, confidence=confidence, source=source, raw=filename)
