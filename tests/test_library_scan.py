"""Library scanning: layout detection, folder inference, and safety limits."""

from __future__ import annotations

from pathlib import Path

import pytest

from cinefold.core.library import (
    LibraryMode,
    detect_library_mode,
    scan_library,
    season_number_from_name,
)
from conftest import write_media


def _season_folder(root: Path, show: str, season: str) -> Path:
    folder = root / show / season
    folder.mkdir(parents=True)
    return folder


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Season 1", 1),
        ("Season 01", 1),
        ("season.2", 2),
        ("S03", 3),
        ("s1", 1),
        ("Series 1", 1),
        ("Specials", 0),
        ("Season Specials", 0),
        ("فصل ۱", 1),
        ("فصل 3", 3),
        ("فصل اول", 1),
        ("ویژه", 0),
        ("Lost (2004)", None),
        ("", None),
    ],
)
def test_season_number_from_name(name: str, expected: int | None) -> None:
    assert season_number_from_name(name) == expected


def test_library_root_with_three_shows_is_detected(tmp_path: Path) -> None:
    for show in ("Lost (2004)", "Frasier (1993)", "The Office (2005)"):
        folder = _season_folder(tmp_path, show, "Season 1")
        write_media(folder, "01.mkv")

    assert detect_library_mode(tmp_path) is LibraryMode.LIBRARY_ROOT
    report = scan_library(tmp_path)

    assert report.mode is LibraryMode.LIBRARY_ROOT
    assert report.recursive is True
    assert {file.show_folder.name for file in report.files} == {
        "Lost (2004)",
        "Frasier (1993)",
        "The Office (2005)",
    }


def test_bare_episode_numbers_borrow_title_and_season_from_folders(tmp_path: Path) -> None:
    folder = _season_folder(tmp_path, "Lost", "Season 1")
    write_media(folder, "01.mkv")
    write_media(folder, "02.mkv")

    files = scan_library(tmp_path).files

    assert len(files) == 2
    for media in files:
        assert media.parsed.title == "Lost"
        assert media.parsed.season == 1
        assert media.parsed.media_kind.value == "episode"
        assert media.show_folder == tmp_path / "Lost"
        assert media.season_folder == folder


def test_show_folder_style_names_keep_their_season(tmp_path: Path) -> None:
    folder = _season_folder(tmp_path, "Lost", "S1")
    write_media(folder, "Lost.1x01.mkv")
    write_media(folder, "Lost.1x02.mkv")

    report = scan_library(tmp_path)

    assert report.mode is LibraryMode.LIBRARY_ROOT
    assert {file.parsed.season for file in report.files} == {1}
    assert {file.parsed.episodes for file in report.files} == {(1,), (2,)}
    assert {file.season_folder for file in report.files} == {folder}


def test_persian_season_folder_is_understood(tmp_path: Path) -> None:
    folder = _season_folder(tmp_path, "Lost", "فصل ۱")
    write_media(folder, "01.mkv")

    files = scan_library(tmp_path).files

    assert files[0].parsed.title == "Lost"
    assert files[0].parsed.season == 1


def test_browsing_a_season_folder_uses_its_parent_as_show(tmp_path: Path) -> None:
    folder = _season_folder(tmp_path, "Lost", "Season 1")
    write_media(folder, "01.mkv")

    report = scan_library(folder)

    assert report.mode is LibraryMode.SEASON_FOLDER
    assert report.recursive is True
    media = report.files[0]
    assert media.parsed.title == "Lost"
    assert media.parsed.season == 1
    assert media.show_folder == tmp_path / "Lost"
    assert media.season_folder == folder


def test_flat_movie_folder_is_not_scanned_recursively(tmp_path: Path) -> None:
    write_media(tmp_path, "Frenzy.1972.mkv")
    nested = tmp_path / "extras"
    nested.mkdir()
    write_media(nested, "Frenzy.1972.featurette.mkv")

    report = scan_library(tmp_path)

    assert report.mode is LibraryMode.FLAT
    assert report.recursive is False
    assert [file.path.name for file in report.files] == ["Frenzy.1972.mkv"]
    assert detect_library_mode(tmp_path) is LibraryMode.FLAT


def test_depth_limit_skips_deep_folders_and_warns(tmp_path: Path) -> None:
    folder = _season_folder(tmp_path, "Lost", "Season 1")
    deep = folder / "a"
    deep.mkdir(parents=True)
    write_media(deep, "01.mkv")

    report = scan_library(tmp_path, max_depth=2)

    assert report.files == []
    assert report.warnings == [f"Skipped folders deeper than 2 levels under {tmp_path}."]


def test_file_limit_truncates_the_scan_and_warns(tmp_path: Path) -> None:
    folder = _season_folder(tmp_path, "Lost", "Season 1")
    for number in range(1, 5):
        write_media(folder, f"{number:02d}.mkv")

    report = scan_library(tmp_path, max_files=2)

    assert len(report.files) == 2
    assert report.truncated is True
    assert any("Stopped after 2 video files" in warning for warning in report.warnings)


def test_missing_folder_raises(tmp_path: Path) -> None:
    from cinefold.core.errors import ScanError

    with pytest.raises(ScanError):
        scan_library(tmp_path / "missing")
