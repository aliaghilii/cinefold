"""End-to-end CLI behaviour with a fake TMDb client."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from cinefold import cli
from cinefold.core.settings import Settings
from conftest import FakeTmdb, make_movie, write_media

FRENZY = "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv"
API_KEY = "abcdefgh12345678"


@pytest.fixture
def movies(tmp_path: Path) -> Path:
    folder = tmp_path / "movies"
    folder.mkdir()
    write_media(folder, FRENZY)
    return folder


@pytest.fixture
def config_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    config_dir = tmp_path / "cfg"
    monkeypatch.setenv("CINEFOLD_CONFIG_DIR", str(config_dir))
    yield config_dir


@pytest.fixture
def tmdb(monkeypatch: pytest.MonkeyPatch) -> FakeTmdb:
    fake = FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"})
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)
    return fake


def use_key() -> None:
    Settings(tmdb_api_key=API_KEY).save()


def test_preview_never_moves_files(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(movies)]) == 0

    assert (movies / FRENZY).exists()
    output = capsys.readouterr().out
    assert "Alfred Hitchcock- Frenzy 1972" in output
    assert "1 ready" in output


def test_preview_json(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(movies), "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["status"] == "ready"
    assert payload[0]["folder_name"] == "Alfred Hitchcock- Frenzy 1972"


def test_apply_without_yes_is_a_dry_run(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["apply", str(movies)]) == 0

    assert (movies / FRENZY).exists()
    assert "Dry run" in capsys.readouterr().out
    assert not (config_path / "runs").exists()


def test_apply_yes_moves_and_writes_a_log(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["apply", str(movies), "--yes"]) == 0

    assert not (movies / FRENZY).exists()
    logs = list((config_path / "runs").glob("*.json"))
    assert len(logs) == 1
    assert "Moved 1 file(s)" in capsys.readouterr().out


def test_undo_restores_the_last_run(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()
    assert cli.main(["apply", str(movies), "--yes"]) == 0
    capsys.readouterr()

    assert cli.main(["undo"]) == 0

    assert (movies / FRENZY).exists()
    assert "Restored 1 file(s)" in capsys.readouterr().out


def test_undo_list(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()
    assert cli.main(["apply", str(movies), "--yes"]) == 0
    capsys.readouterr()

    assert cli.main(["undo", "--list"]) == 0
    assert "moved" in capsys.readouterr().out


def test_missing_api_key_is_reported(
    movies: Path, config_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    Settings(provider="tmdb").save()

    assert cli.main(["preview", str(movies)]) == 1
    assert "needs a free API key" in capsys.readouterr().err


def test_missing_folder_is_reported(
    tmp_path: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(tmp_path / "nope")]) == 1
    assert "Folder not found" in capsys.readouterr().err


def test_config_show_masks_the_key(
    config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["config", "show"]) == 0

    output = capsys.readouterr().out
    assert "abcd...5678" in output
    assert API_KEY not in output


def test_config_set_template(
    config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["config", "set-template", "{title} ({year})"]) == 0

    assert Settings.load().folder_template == "{title} ({year})"
    assert "Frenzy" not in capsys.readouterr().out


def test_config_set_template_rejects_unknown_fields(
    config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["config", "set-template", "{nope}"]) == 1

    assert Settings.load().folder_template == "{director}- {title} {year}"
    assert "Settings error" in capsys.readouterr().err


def test_include_review_approves_flagged_matches(
    movies: Path, config_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    use_key()
    fake = FakeTmdb({"Frenzy": [make_movie(9, "Totally Different Movie", 1972)]})
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)

    assert cli.main(["apply", str(movies), "--yes"]) == 0
    assert (movies / FRENZY).exists()

    capsys.readouterr()
    assert cli.main(["apply", str(movies), "--yes", "--include-review"]) == 0
    assert not (movies / FRENZY).exists()


def test_match_option_uses_the_given_tmdb_id(
    movies: Path, config_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    use_key()
    fake = FakeTmdb(
        {
            "Frenzy": [
                make_movie(1, "Frenzy", 1972),
                make_movie(7, "Frenzy Special Edition", 1975),
            ]
        },
        {1: "Alfred Hitchcock", 7: "Alfred Hitchcock"},
    )
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)

    assert cli.main(["apply", str(movies), "--yes", "--match", f"{FRENZY}=7"]) == 0

    # Phase C (C3/C4): separated under Movies/ with the canonical file name.
    assert (
        movies
        / "Movies"
        / "Alfred Hitchcock- Frenzy Special Edition 1975"
        / "Frenzy Special Edition (1975) [720p BluRay x264-YIFY].mkv"
    ).exists()
    capsys.readouterr()


def test_match_option_reports_an_unknown_file(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(movies), "--match", "missing.mkv=1"]) == 1
    assert "no scanned file" in capsys.readouterr().err


def test_match_option_reports_an_unknown_id(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(movies), "--match", f"{FRENZY}=999999"]) == 1
    assert "999999" in capsys.readouterr().err


def test_match_option_rejects_a_bad_spec(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(movies), "--match", "just-a-name"]) == 1
    assert "FILE=TMDB_ID" in capsys.readouterr().err


# -- series libraries -------------------------------------------------------


def _office_shows() -> dict:
    from cinefold.core.models import TmdbEpisode, TmdbSeason, TmdbShow

    fake = FakeTmdb()
    fake.shows = {
        "the office": [
            TmdbShow(2316, "The Office", "The Office", 2005, "/us.jpg", 8.0, ("US",), 9),
            TmdbShow(2996, "The Office", "The Office", 2001, "/uk.jpg", 8.2, ("GB",), 2),
        ]
    }
    fake.seasons = {
        (2316, 1): TmdbSeason(
            1, "/us_s1.jpg", [TmdbEpisode(1, 1, "Pilot"), TmdbEpisode(1, 2, "Diversity Day")]
        ),
        (2996, 1): TmdbSeason(
            1, "/uk_s1.jpg", [TmdbEpisode(1, 1, "Downsize"), TmdbEpisode(1, 2, "Work Experience")]
        ),
    }
    return fake


def test_preview_scans_show_and_season_folders(
    tmp_path: Path,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = _office_shows()
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)
    use_key()
    season = tmp_path / "The Office (2005)" / "Season 1"
    season.mkdir(parents=True)
    write_media(season, "The.Office.S01E01.mkv")

    assert cli.main(["preview", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "Detected: a library with several shows." in output
    assert "[The Office (2005)]" in output
    assert "Episode" in output


def test_no_recursive_ignores_subfolders(
    tmp_path: Path,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = _office_shows()
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)
    use_key()
    season = tmp_path / "The Office (2005)" / "Season 1"
    season.mkdir(parents=True)
    write_media(season, "The.Office.S01E01.mkv")

    assert cli.main(["preview", str(tmp_path), "--no-recursive"]) == 0
    assert "No video files found" in capsys.readouterr().out


def test_match_show_replans_the_whole_group(
    tmp_path: Path,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = _office_shows()
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)
    use_key()
    write_media(tmp_path, "The.Office.S01E01.mkv")
    write_media(tmp_path, "The.Office.S01E02.mkv")

    assert cli.main(["preview", str(tmp_path), "--match-show", "The Office=2996"]) == 0

    output = capsys.readouterr().out
    assert "The Office (2001)" in output
    assert "Matched by hand with --match-show." in output
    assert "2 ready" in output


def test_match_show_rejects_an_unknown_group(
    tmp_path: Path,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fake = _office_shows()
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)
    use_key()
    write_media(tmp_path, "The.Office.S01E01.mkv")

    assert cli.main(["preview", str(tmp_path), "--match-show", "Frasier=1"]) == 1
    assert "no show group or file matches" in capsys.readouterr().err


def test_only_icons_does_not_plan_moves(
    movies: Path, config_path: Path, tmdb: FakeTmdb, capsys: pytest.CaptureFixture[str]
) -> None:
    use_key()

    assert cli.main(["preview", str(movies), "--only", "icons"]) == 0

    output = capsys.readouterr().out
    assert "0 move(s)" in output
    assert "turned off" in output


def test_no_rename_keeps_the_original_file_name(
    tmp_path: Path,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cinefold.core.models import TmdbEpisode, TmdbSeason, TmdbShow

    fake = FakeTmdb()
    fake.shows = {"lost": [TmdbShow(4607, "Lost", "Lost", 2004, "/lost.jpg")]}
    fake.seasons = {(4607, 1): TmdbSeason(1, "/s1.jpg", [TmdbEpisode(1, 1, "Pilot")])}
    monkeypatch.setattr(cli, "_make_client", lambda _settings: fake)
    use_key()
    write_media(tmp_path, "Lost.S01E01.mkv")

    assert cli.main(["preview", str(tmp_path), "--no-rename"]) == 0

    output = capsys.readouterr().out
    assert "Lost - S01E01" not in output


def test_refresh_icons_command(
    tmp_path: Path,
    config_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from cinefold.core.icons import RefreshResult

    monkeypatch.setattr(
        cli, "refresh_icons", lambda folder: RefreshResult(folders=3, ie4uinit="ran")
    )

    assert cli.main(["refresh-icons", str(tmp_path)]) == 0

    output = capsys.readouterr().out
    assert "3 folder(s)" in output
    assert "ran" in output


def test_refresh_icons_rejects_a_missing_folder(
    tmp_path: Path, config_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli.main(["refresh-icons", str(tmp_path / "nope")]) == 1
    assert "Folder not found" in capsys.readouterr().err
