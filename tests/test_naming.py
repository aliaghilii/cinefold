"""Filename parsing against realistic, messy release names."""

from __future__ import annotations

import pytest

from cinefold.core.naming import parse_filename

CASES = [
    # (file name, expected title, expected year)
    ("Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv", "Frenzy", 1972),
    ("2001.A.Space.Odyssey.1968.1080p.BluRay.x264.mkv", "2001 A Space Odyssey", 1968),
    ("2001 A Space Odyssey.mkv", "2001 A Space Odyssey", None),
    ("1917.mkv", "1917", None),
    ("1917.2019.2160p.mkv", "1917", 2019),
    ("2012.2009.1080p.mkv", "2012", 2009),
    ("The.Matrix.1999.1080p.BluRay.x264-AMIABLE.mkv", "The Matrix", 1999),
    ("Inception (2010) [1080p] [BluRay].mkv", "Inception", 2010),
    ("Interstellar_2014_IMAX_2160p.mkv", "Interstellar", 2014),
    ("La.La.Land.2016.720p.HDCAM.x264.mkv", "La La Land", 2016),
    ("Amélie.2001.1080p.mkv", "Amélie", 2001),
    ("Le.Fabuleux.Destin.d'Amélie.Poulain.2001.mkv", "Le Fabuleux Destin d'Amélie Poulain", 2001),
    ("Spider-Man.2002.1080p.mkv", "Spider-Man", 2002),
    ("Blade.Runner.2049.2017.1080p.mkv", "Blade Runner 2049", 2017),
    ("12.Angry.Men.1957.1080p.mkv", "12 Angry Men", 1957),
    ("The.Godfather.Part.II.1974.REMASTERED.1080p.mkv", "The Godfather Part II", 1974),
    (
        "The.Shawshank.Redemption.1994.10th.Anniversary.Edition.mkv",
        "The Shawshank Redemption",
        1994,
    ),
    ("Parasite.2019.KOREAN.1080p.BluRay.mkv", "Parasite", 2019),
    ("Avatar.The.Way.of.Water.2022.2160p.mkv", "Avatar The Way of Water", 2022),
    ("WALL-E.2008.1080p.mkv", "WALL-E", 2008),
    ("Se7en.1995.1080p.mkv", "Se7en", 1995),
    ("Ferris.Bueller's.Day.Off.1986.1080p.mkv", "Ferris Bueller's Day Off", 1986),
    (
        "The.Lord.of.the.Rings.The.Fellowship.of.the.Ring.2001.EXTENDED.1080p.mkv",
        "The Lord of the Rings The Fellowship of the Ring",
        2001,
    ),
    ("سینما.پارادایس.1988.720p.mkv", "سینما پارادایس", 1988),
    ("جدایی نادر از سیمین 2011 720p.mkv", "جدایی نادر از سیمین", 2011),
    ("درباره الی 2009 720p.mkv", "درباره الی", 2009),
    ("بچه های آسمان 1997 720p.mkv", "بچه های آسمان", 1997),
    # No year at all: the title must still be clean.
    ("Frenzy.DVDRip.XviD.mkv", "Frenzy", None),
    ("The.Matrix.1080p.BluRay.x264-GROUP.mkv", "The Matrix", None),
]


@pytest.mark.parametrize(("filename", "title", "year"), CASES)
def test_parse_filename(filename: str, title: str, year: int | None) -> None:
    parsed = parse_filename(filename)
    assert parsed.title == title
    assert parsed.year == year


@pytest.mark.parametrize(("filename", "_title", "_year"), CASES)
def test_parsed_confidence_and_source(filename: str, _title: str, _year: int | None) -> None:
    parsed = parse_filename(filename)
    assert 0.0 <= parsed.confidence <= 1.0
    assert parsed.confidence >= 0.5
    assert parsed.source in {"guessit", "regex", "fallback"}


def test_example_from_spec() -> None:
    parsed = parse_filename("Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv")
    assert parsed.title == "Frenzy"
    assert parsed.year == 1972


def test_year_leading_title_is_not_a_year() -> None:
    parsed = parse_filename("2001 A Space Odyssey.mkv")
    assert parsed.title.startswith("2001")
    assert parsed.year is None


def test_persian_title_is_preserved() -> None:
    parsed = parse_filename("جدایی نادر از سیمین 2011 720p.mkv")
    assert "جدایی" in parsed.title
    assert parsed.year == 2011


def test_empty_name_does_not_raise() -> None:
    parsed = parse_filename(".mkv")
    assert parsed.title == ""
    assert parsed.year is None
    assert parsed.confidence == 0.0


def test_weird_unicode_does_not_raise() -> None:
    parsed = parse_filename("🎬.2020.1080p.mkv")
    assert parsed.year == 2020
