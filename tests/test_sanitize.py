"""Folder-name sanitizing and template rendering."""

from __future__ import annotations

import pytest

from cinefold.core.errors import SettingsError
from cinefold.core.naming import (
    render_folder_name,
    sanitize_folder_name,
    validate_template,
)


def test_illegal_characters_become_spaces() -> None:
    assert sanitize_folder_name('A<B>C:D"E/F\\G|H?I*J') == "A B C D E F G H I J"


def test_control_characters_removed() -> None:
    assert sanitize_folder_name("A\x00B\x1fC") == "A B C"


def test_trailing_dots_and_spaces_trimmed() -> None:
    assert sanitize_folder_name("Movie.  ") == "Movie"


def test_whitespace_collapsed() -> None:
    assert sanitize_folder_name("  The   Matrix  ") == "The Matrix"


def test_reserved_windows_names_prefixed() -> None:
    assert sanitize_folder_name("CON") == "_CON"
    assert sanitize_folder_name("com1") == "_com1"
    assert sanitize_folder_name("LPT9.txt") == "_LPT9.txt"


def test_empty_and_dot_names_become_untitled() -> None:
    assert sanitize_folder_name("") == "Untitled"
    assert sanitize_folder_name("   ") == "Untitled"
    assert sanitize_folder_name("...") == "Untitled"


def test_long_names_are_truncated() -> None:
    result = sanitize_folder_name("x" * 200)
    assert len(result) == 120
    assert not result.endswith(".")


def test_persian_text_preserved() -> None:
    name = "جدایی نادر از سیمین"
    assert sanitize_folder_name(name) == name


def test_persian_zero_width_non_joiner_preserved() -> None:
    name = "می\u200cکند"
    assert sanitize_folder_name(name) == name


def test_unicode_is_normalized_to_nfc() -> None:
    decomposed = "Ame\u0301lie"
    assert sanitize_folder_name(decomposed) == "Amélie"


def test_render_default_template() -> None:
    rendered = render_folder_name(
        "{director}- {title} {year}",
        title="Frenzy",
        director="Alfred Hitchcock",
        year=1972,
    )
    assert rendered == "Alfred Hitchcock- Frenzy 1972"


def test_render_without_director_drops_dangling_separator() -> None:
    rendered = render_folder_name("{director}- {title} {year}", title="Frenzy", year=1972)
    assert rendered == "Frenzy 1972"


def test_render_without_year() -> None:
    rendered = render_folder_name(
        "{director}- {title} {year}", title="Frenzy", director="Alfred Hitchcock"
    )
    assert rendered == "Alfred Hitchcock- Frenzy"


def test_render_drops_empty_brackets() -> None:
    assert render_folder_name("{title} ({year})", title="Frenzy") == "Frenzy"
    assert render_folder_name("{title} [{year}]", title="Frenzy") == "Frenzy"


def test_render_sanitizes_title_from_tmdb() -> None:
    rendered = render_folder_name(
        "{director}- {title} {year}",
        title="2001: A Space Odyssey",
        director="Stanley Kubrick",
        year=1968,
    )
    assert rendered == "Stanley Kubrick- 2001 A Space Odyssey 1968"


def test_render_custom_separator() -> None:
    rendered = render_folder_name("{title} - {director}", title="Frenzy", director=None, year=None)
    assert rendered == "Frenzy"


def test_validate_template_accepts_default() -> None:
    validate_template("{director}- {title} {year}")


def test_validate_template_rejects_unknown_field() -> None:
    with pytest.raises(SettingsError):
        validate_template("{nope} {title}")


def test_validate_template_requires_title() -> None:
    with pytest.raises(SettingsError):
        validate_template("{director} {year}")


def test_validate_template_rejects_format_specs() -> None:
    with pytest.raises(SettingsError):
        validate_template("{title} {year:04d}")


def test_validate_template_rejects_conversions() -> None:
    with pytest.raises(SettingsError):
        validate_template("{title!r}")


def test_validate_template_rejects_empty() -> None:
    with pytest.raises(SettingsError):
        validate_template("   ")
