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
    Settings().save()

    assert cli.main(["preview", str(movies)]) == 1
    assert "No TMDb API key" in capsys.readouterr().err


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

    assert (movies / "Alfred Hitchcock- Frenzy Special Edition 1975" / FRENZY).exists()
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
