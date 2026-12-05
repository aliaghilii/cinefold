"""Display helpers for Persian and other right-to-left names."""

from __future__ import annotations

from cinefold.gui.text import RIGHT_TO_LEFT_MARK, display_text, is_rtl

PERSIAN = "فیلم.درباره.یک.مرد.۲۰۱۲.720p.mkv"


def test_latin_text_is_unchanged() -> None:
    assert display_text("The.Body.2012.720p.mkv") == "The.Body.2012.720p.mkv"
    assert is_rtl("The.Body.2012.720p.mkv") is False


def test_persian_text_is_wrapped_in_direction_marks() -> None:
    shown = display_text(PERSIAN)

    assert shown.startswith(RIGHT_TO_LEFT_MARK)
    assert shown.endswith(RIGHT_TO_LEFT_MARK)
    assert PERSIAN in shown
    assert is_rtl(PERSIAN) is True


def test_digits_alone_are_not_a_strong_rtl_context() -> None:
    assert is_rtl("۲۰۱۲") is False
    assert is_rtl("فیلم ۲۰۱۲") is True


def test_mixed_name_that_contains_persian_is_wrapped() -> None:
    shown = display_text("The فیلم 2012.mkv")

    assert shown.startswith(RIGHT_TO_LEFT_MARK)
    assert "The فیلم 2012.mkv" in shown


def test_empty_text_is_empty() -> None:
    assert display_text("") == ""
    assert display_text("   ") == ""


def test_control_characters_are_removed() -> None:
    shown = display_text("bad\x00name\x1b.mkv")

    assert shown == "badname.mkv"


def test_long_text_is_shortened_with_an_ellipsis() -> None:
    shown = display_text("x" * 200, max_length=20)

    assert len(shown) == 20
    assert shown.endswith("…")


def test_persian_shortening_keeps_marks_intact() -> None:
    # A combining hamza must not be separated from the letter it belongs to.
    text = "ا" + "\u0654" + "ب" * 40
    shown = display_text(text, max_length=6)
    body = shown.strip(RIGHT_TO_LEFT_MARK)

    assert body.endswith("…")
    assert not body[:-1].endswith("\u0654") or body[:-1].endswith("ا\u0654")


def test_right_to_left_mark_is_applied_after_truncation() -> None:
    shown = display_text(PERSIAN, max_length=12)
    body = shown.strip(RIGHT_TO_LEFT_MARK)

    assert len(body) <= 12
    assert shown.startswith(RIGHT_TO_LEFT_MARK)
