"""Pair subtitle files with their videos and plan their new names.

A subtitle belongs to a video when one of three signals agrees: they sit next
to each other with a matching stem prefix, they parse to the same title and
year (or the same ``SxxEyy``), or the subtitle lives in a ``Subs/`` subfolder of
the video's folder. Quality and release tags are a hint, never the only
signal. Anything that cannot be paired confidently is reported as an orphan
and left where it is; it is never guessed into a folder silently.

Language suffixes are normalised to ISO 639-1 codes (``farsi``/``persian``/
``per``/``fas`` -> ``fa``, ``eng``/``english`` -> ``en``) and the
``.forced`` / ``.hi`` / ``.sdh`` flags are kept, so a subtitle becomes
``<video name>.fa.forced.srt``. Subtitle contents and encodings are never
modified; only the file name changes. ``.sub`` keeps its ``.idx`` partner.
"""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from cinefold.core.naming import parse_filename
from cinefold.core.paths import SUBTITLE_EXTENSIONS, VIDEO_EXTENSIONS, is_hidden_name

__all__ = [
    "PAIR_CONFIDENCE_MEDIUM",
    "PAIR_CONFIDENCE_STRONG",
    "SUBTITLE_DIRECTORIES",
    "SubtitleMatch",
    "SubtitleOutcome",
    "folder_as_unit",
    "folder_contents",
    "folder_unit_root",
    "language_suffix",
    "match_subtitles",
    "normalize_language",
    "parse_subtitle_name",
    "subtitle_files_in",
    "subtitle_pair_key",
    "target_name_for",
]

#: Match scores. Strong (>= PAIR_CONFIDENCE_STRONG) pair without a warning;
#: below that the video row becomes MEDIUM with a short warning instead.
PAIR_CONFIDENCE_STRONG = 0.95
PAIR_CONFIDENCE_MEDIUM = 0.65

#: Folder names treated as a subtitle container next to a video.
SUBTITLE_DIRECTORIES = frozenset({"subs", "sub", "subtitles", "subtitle"})

# Language aliases -> ISO 639-1. Three-letter codes and full names collapse to
# the two-letter code the final names use.
_LANGUAGE_ALIASES: dict[str, str] = {
    "fa": "fa",
    "per": "fa",
    "fas": "fa",
    "farsi": "fa",
    "persian": "fa",
    "en": "en",
    "eng": "en",
    "english": "en",
    "ingles": "en",
    "ar": "ar",
    "ara": "ar",
    "arabic": "ar",
    "tr": "tr",
    "tur": "tr",
    "turkish": "tr",
    "de": "de",
    "deu": "de",
    "ger": "de",
    "german": "de",
    "fr": "fr",
    "fra": "fr",
    "fre": "fr",
    "french": "fr",
    "es": "es",
    "spa": "es",
    "spanish": "es",
    "it": "it",
    "ita": "it",
    "italian": "it",
    "pt": "pt",
    "por": "pt",
    "portuguese": "pt",
    "ru": "ru",
    "rus": "ru",
    "russian": "ru",
    "zh": "zh",
    "chi": "zh",
    "zho": "zh",
    "chinese": "zh",
    "ja": "ja",
    "jpn": "ja",
    "japanese": "ja",
    "ko": "ko",
    "kor": "ko",
    "korean": "ko",
    "hi": "hi",
    "hin": "hi",
    "hindi": "hi",
    "ur": "ur",
    "urd": "ur",
    "urdu": "ur",
    "nl": "nl",
    "nld": "nl",
    "dutch": "nl",
    "pl": "pl",
    "pol": "pl",
    "polish": "pl",
    "sv": "sv",
    "swe": "sv",
    "swedish": "sv",
    "da": "da",
    "dan": "da",
    "danish": "da",
    "no": "no",
    "nor": "no",
    "norwegian": "no",
    "fi": "fi",
    "fin": "fi",
    "finnish": "fi",
    "he": "he",
    "heb": "he",
    "hebrew": "he",
    "id": "id",
    "ind": "id",
    "indonesian": "id",
    "vi": "vi",
    "vie": "vi",
    "vietnamese": "vi",
    "th": "th",
    "tha": "th",
    "thai": "th",
    "el": "el",
    "ell": "el",
    "greek": "el",
    "cs": "cs",
    "cze": "cs",
    "czech": "cs",
    "hu": "hu",
    "hun": "hu",
    "hungarian": "hu",
    "ro": "ro",
    "ron": "ro",
    "rumanian": "ro",
    "romanian": "ro",
    "uk": "uk",
    "ukr": "uk",
    "ukrainian": "uk",
    "bg": "bg",
    "bul": "bg",
    "bulgarian": "bg",
    "hr": "hr",
    "hrv": "hr",
    "croatian": "hr",
    "sr": "sr",
    "srp": "sr",
    "serbian": "sr",
    "sl": "sl",
    "slv": "sl",
    "slovenian": "sl",
    "sk": "sk",
    "slk": "sk",
    "slovak": "sk",
    "lt": "lt",
    "lit": "lt",
    "lithuanian": "lt",
    "lv": "lv",
    "lav": "lv",
    "latvian": "lv",
    "et": "et",
    "est": "et",
    "estonian": "et",
    "az": "az",
    "aze": "az",
    "azerbaijani": "az",
    "kk": "kk",
    "kaz": "kk",
    "kazakh": "kk",
    "ps": "ps",
    "pus": "ps",
    "pashto": "ps",
    "ku": "ku",
    "kur": "ku",
    "kurdish": "ku",
    "kn": "kn",
    "kan": "kn",
    "kannada": "kn",
    "ta": "ta",
    "tam": "ta",
    "tamil": "ta",
    "te": "te",
    "tel": "te",
    "telugu": "te",
    "ml": "ml",
    "mal": "ml",
    "malayalam": "ml",
    "bn": "bn",
    "ben": "bn",
    "bengali": "bn",
    "ms": "ms",
    "msa": "ms",
    "may": "ms",
    "malay": "ms",
    "und": "und",
    "unknown": "und",
}

_FLAGS = frozenset({"forced", "hi", "sdh", "signs", "song", "commentary"})

_SEPARATORS = re.compile(r"[._\-]+")


def normalize_language(token: str) -> str | None:
    """Return the ISO 639-1 code for *token*, or None when it is not a language."""
    if token is None:
        return None
    text = unicodedata.normalize("NFC", str(token)).strip().casefold()
    text = text.strip(" [](){}-_=+")
    if not text:
        return None
    if text in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[text]
    base = text.split("-")[0].split("_")[0]
    if base in _LANGUAGE_ALIASES:
        return _LANGUAGE_ALIASES[base]
    if len(text) == 2 and text.isalpha():
        return text
    return None


@dataclass(frozen=True)
class SubtitleName:
    """A subtitle file name split into language, flags and the ``.idx`` link."""

    path: Path
    language: str | None = None
    flags: tuple[str, ...] = ()
    video_stem_hint: str = ""
    #: ``.idx`` partner file for a ``.sub``, else None.
    idx_partner: Path | None = None

    @property
    def suffix(self) -> str:
        return language_suffix(self.language, self.flags)

    @property
    def extension(self) -> str:
        return self.path.suffix.lower()


def language_suffix(language: str | None, flags: tuple[str, ...] = ()) -> str:
    """Return ``.fa``, ``.fa.forced`` ... for a language and its flags."""
    parts: list[str] = []
    if language:
        parts.append(language)
    parts.extend(flag for flag in flags if flag)
    return "".join(f".{part}" for part in parts)


def parse_subtitle_name(path: Path) -> SubtitleName:
    """Split a subtitle file name into stem hint, language and flags.

    Handles ``name.fa.srt``, ``name.farsi.forced.ass``, ``name.en.hi.srt`` and
    a bare ``name.srt``. The stem hint is everything before the first language
    or flag token, which is what gets compared with a video's stem.
    """
    path = Path(path)
    tokens = [token for token in _SEPARATORS.split(path.stem) if token]
    language: str | None = None
    flags: list[str] = []
    hint_tokens: list[str] = []
    seen_lang = False
    for token in tokens:
        lowered = token.casefold()
        if lowered in _FLAGS and (seen_lang or hint_tokens):
            flags.append(lowered)
            continue
        code = normalize_language(token)
        if code is not None and not seen_lang and hint_tokens:
            # A language token only counts after some stem text and when what
            # follows is flags or nothing, so "English Patient" stays a title.
            language = code
            seen_lang = True
            continue
        hint_tokens.append(token)
    hint = " ".join(hint_tokens).strip()
    return SubtitleName(path=path, language=language, flags=tuple(flags), video_stem_hint=hint)


def subtitle_pair_key(text: str) -> tuple[str, int | None, int | None, tuple[int, ...]]:
    """Return ``(normalised title, year, season, episodes)`` for a file name."""
    parsed = parse_filename(text)
    title = re.sub(r"\s+", " ", parsed.title.casefold().strip())
    return title, parsed.year, parsed.season, tuple(parsed.episodes)


@dataclass
class SubtitleMatch:
    """One subtitle paired with the video it belongs to."""

    subtitle: Path
    video: Path
    confidence: float
    reason: str = ""

    @property
    def strong(self) -> bool:
        return self.confidence >= PAIR_CONFIDENCE_STRONG


@dataclass
class SubtitleOutcome:
    """Result of pairing every subtitle under a root with its videos."""

    matches: list[SubtitleMatch]
    #: Subtitles that could not be paired; they stay where they are.
    orphans: list[Path]
    #: ``<subtitle> -> <video>`` notes for weakly matched subtitles.
    warnings: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.warnings is None:
            self.warnings = []


def subtitle_files_in(folder: Path, *, recursive: bool = True) -> list[Path]:
    """Return subtitle files in *folder* (and its subfolders when asked)."""
    folder = Path(folder)
    found: list[Path] = []
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return found
    entries.sort(key=lambda entry: entry.name.casefold())
    for entry in entries:
        if is_hidden_name(entry.name):
            continue
        try:
            if entry.is_file():
                if Path(entry.name).suffix.lower() in SUBTITLE_EXTENSIONS:
                    found.append(Path(entry.path))
            elif recursive and entry.is_dir():
                found.extend(subtitle_files_in(Path(entry.path), recursive=True))
        except OSError:
            continue
    return found


def _is_subtitle_dir(folder: Path) -> bool:
    return folder.name.strip().casefold() in SUBTITLE_DIRECTORIES


def _norm_text(text: str) -> str:
    text = unicodedata.normalize("NFKD", (text or "").casefold())
    text = "".join(char for char in text if not unicodedata.combining(char))
    text = _SEPARATORS.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()


def _same_pair_key(left: Path, right: Path) -> bool:
    titolo_a, anno_a, stag_a, epis_a = subtitle_pair_key(left.name)
    titolo_b, anno_b, stag_b, epis_b = subtitle_pair_key(right.name)
    if not titolo_a or not titolo_b:
        return False
    if stag_a is not None or epis_a:
        return titolo_a == titolo_b and stag_a == stag_b and epis_a == epis_b
    if anno_a is not None and anno_b is not None:
        return titolo_a == titolo_b and anno_a == anno_b
    return titolo_a == titolo_b


def _stem_prefix_match(video: Path, sub: SubtitleName) -> bool:
    video_stem = _norm_text(video.stem)
    hint = _norm_text(sub.video_stem_hint)
    if not video_stem or not hint:
        return False
    return (
        video_stem == hint or video_stem.startswith(f"{hint} ") or hint.startswith(f"{video_stem} ")
    )


def match_subtitles(videos: list[Path], subtitles: list[Path]) -> SubtitleOutcome:
    """Pair every subtitle with the video it belongs to, if any.

    Scoring: a shared stem prefix (or a subtitle in the video's ``Subs/``
    folder with a matching title) is strong; a shared parsed title+year or
    SxxEyy is strong too. A match on title alone, with no year and no shared
    stem, still pairs but only at medium confidence, so the video row carries
    a warning. Unmatched subtitles are orphans.
    """
    matches: list[SubtitleMatch] = []
    orphans: list[Path] = []
    warnings: list[str] = []
    by_parent: dict[Path, list[Path]] = {}
    for video in videos:
        by_parent.setdefault(video.parent, []).append(video)

    for sub_path in subtitles:
        parsed = parse_subtitle_name(sub_path)
        in_subs_dir = _is_subtitle_dir(sub_path.parent)
        candidates: list[tuple[float, Path, str]] = []
        for video in videos:
            score = 0.0
            reasons: list[str] = []
            if _stem_prefix_match(video, parsed):
                score = max(score, 0.97)
                reasons.append("same file name")
            if _same_pair_key(video, sub_path):
                score = max(score, 0.97)
                reasons.append(
                    "same title and year"
                    if parse_filename(video.name).episodes
                    else "same title and year"
                )
            # Title-only pairing is only medium when both names parse to the
            # same title *and* neither carries a conflicting year/season.
            # A subtitle whose parsed title differs (``unrelated.srt``,
            # ``Some.Other.Movie``) must stay an orphan — never guessed.
            sub_title = _norm_text(parse_filename(sub_path.name).title)
            vid_title = _norm_text(parse_filename(video.name).title)
            if sub_title and sub_title == vid_title and score == 0.0:
                score = PAIR_CONFIDENCE_MEDIUM
                reasons.append("same title only")
            if in_subs_dir and sub_path.parent.parent == video.parent:
                if _norm_text(parsed.video_stem_hint) and _stem_prefix_match(video, parsed):
                    score = max(score, 0.97)
                    reasons.append("inside the video's Subs folder")
                elif score == 0.0:
                    score = PAIR_CONFIDENCE_MEDIUM
                    reasons.append("inside the video's Subs folder")
            if score > 0:
                candidates.append((score, video, "; ".join(sorted(set(reasons)))))
        if not candidates:
            orphans.append(sub_path)
            continue
        candidates.sort(key=lambda item: (-item[0], str(item[1]).casefold()))
        best_score, best_video, best_reason = candidates[0]
        if best_score < PAIR_CONFIDENCE_MEDIUM:
            orphans.append(sub_path)
            continue
        matches.append(
            SubtitleMatch(
                subtitle=sub_path, video=best_video, confidence=best_score, reason=best_reason
            )
        )
        if best_score < PAIR_CONFIDENCE_STRONG:
            warnings.append(
                f"Subtitle {sub_path.name} was matched to {best_video.name} by {best_reason}; "
                "check the pairing before applying."
            )
    return SubtitleOutcome(matches=matches, orphans=orphans, warnings=warnings)


def target_name_for(subtitle: SubtitleName, video_target: Path, taken: set[str]) -> str:
    """Return the final subtitle name for *video_target*'s stem.

    ``<video name>.fa.srt`` / ``<video name>.fa.forced.srt``. When the name is
    already taken in the destination folder a numeric suffix is inserted
    (``.fa.2.srt``) instead of overwriting anything.
    """
    stem = Path(video_target).stem
    suffix = subtitle.suffix
    ext = subtitle.extension
    candidate = f"{stem}{suffix}{ext}"
    if candidate.casefold() not in taken:
        taken.add(candidate.casefold())
        return candidate
    index = 2
    while True:
        candidate = f"{stem}{suffix}.{index}{ext}"
        if candidate.casefold() not in taken:
            taken.add(candidate.casefold())
            return candidate
        index += 1


# ---------------------------------------------------------------------------
# Folder-as-unit discovery
# ---------------------------------------------------------------------------


def folder_contents(folder: Path) -> tuple[list[Path], list[Path]]:
    """Return ``(videos, others)`` directly inside *folder* (not recursive)."""
    videos: list[Path] = []
    others: list[Path] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda entry: entry.name.casefold())
    except OSError:
        return videos, others
    for entry in entries:
        if is_hidden_name(entry.name):
            continue
        try:
            kind = entry.is_dir(follow_symlinks=False)
        except OSError:
            continue
        path = Path(entry.path)
        if kind:
            others.append(path)
            continue
        if path.suffix.lower() in VIDEO_EXTENSIONS:
            videos.append(path)
        else:
            others.append(path)
    return videos, others


def folder_unit_root(video: Path, library_root: Path | None) -> Path | None:
    """Return the folder that should move as one unit with *video*, or None.

    The candidate is the video's parent folder: a torrent/download folder
    holding that single video (with its subtitles, ``.nfo``, posters...).
    The scan root itself is never a unit — moving the user's browsed folder
    would be catastrophic — unless it holds exactly one video *and* that
    video is matched in the batch (the caller checks ``library_root``).
    A folder holding several unrelated videos is not a unit.
    """
    from cinefold.core.library import is_season_folder

    parent = video.parent
    if is_season_folder(parent.name):
        return None
    if library_root is not None:
        try:
            if parent.resolve() == Path(library_root).resolve():
                return None
        except OSError:
            if parent == Path(library_root):
                return None
    videos, _others = folder_contents(parent)
    if len(videos) != 1 or videos[0] != video:
        return None
    return parent


def folder_as_unit(video: Path, library_root: Path | None) -> tuple[Path | None, list[Path]]:
    """Return ``(unit folder, extra files)`` for *video*.

    ``extra files`` are every other file inside the unit folder (subtitles,
    ``.nfo``, posters, trailers, ``Subs/`` contents). Unknown files are listed
    so the executor keeps them with the video; nothing is ever deleted.
    """
    unit = folder_unit_root(video, library_root)
    if unit is None:
        return None, []
    extras: list[Path] = []
    try:
        for entry in sorted(os.scandir(unit), key=lambda e: e.name.casefold()):
            if entry.name.casefold() == video.name.casefold():
                continue
            try:
                if entry.is_file():
                    extras.append(Path(entry.path))
                elif entry.is_dir():
                    extras.extend(_files_under(Path(entry.path)))
            except OSError:
                continue
    except OSError:
        return unit, extras
    return unit, extras


def _files_under(folder: Path) -> list[Path]:
    found: list[Path] = []
    try:
        entries = sorted(os.scandir(folder), key=lambda e: e.name.casefold())
    except OSError:
        return found
    for entry in entries:
        try:
            if entry.is_file():
                found.append(Path(entry.path))
        except OSError:
            continue
    return found
