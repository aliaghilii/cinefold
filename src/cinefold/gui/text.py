"""Make mixed-direction file names safe to show in a Tk widget.

Tk renders text in logical order. A Persian movie name such as
``"فیلم.۲۰۱۲.720p.mkv"`` therefore starts the paragraph in the wrong
direction once a Latin suffix is involved. Wrapping right-to-left text in the
invisible RIGHT-TO-LEFT MARK (U+200F) anchors the paragraph correctly without
changing the text itself, so copy/paste and undo still use the real name.
"""

from __future__ import annotations

import unicodedata

#: Unicode bidirectional classes that force a right-to-left context.
_STRONG_RTL = frozenset({"R", "AL"})

#: Invisible mark used to anchor an RTL paragraph in a Tk widget.
RIGHT_TO_LEFT_MARK = "\u200f"

#: Same mark repeated at the end so trailing punctuation stays put.
_RTL_WRAPPER = RIGHT_TO_LEFT_MARK


def is_rtl(text: str) -> bool:
    """Return True when *text* contains a strong right-to-left character."""
    return any(unicodedata.bidirectional(char) in _STRONG_RTL for char in text)


def _strip_unsafe(text: str) -> str:
    """Drop control characters, which Tk renders as boxes or line breaks."""
    kept = []
    for char in text:
        category = unicodedata.category(char)
        if category == "Cc" and char not in "\t":
            continue
        kept.append(char)
    return "".join(kept)


def _truncate(text: str, max_length: int) -> str:
    """Cut *text* to *max_length* without separating a combining mark."""
    if len(text) <= max_length:
        return text
    if max_length <= 0:
        return ""
    cut = text[: max_length - 1]
    while cut and unicodedata.combining(cut[-1]):
        cut = cut[:-1]
    return cut.rstrip() + "…"


def display_text(text: str, max_length: int = 120) -> str:
    """Return *text* ready for a Tk label or table cell.

    Control characters are removed, badly long values are shortened, and
    right-to-left text is wrapped in an invisible mark so Persian names and
    their Latin ``.mkv`` suffixes render in the intended order.
    """
    cleaned = _strip_unsafe(str(text or "")).strip()
    if not cleaned:
        return ""
    cleaned = _truncate(cleaned, max_length)
    if is_rtl(cleaned):
        return f"{_RTL_WRAPPER}{cleaned}{_RTL_WRAPPER}"
    return cleaned
