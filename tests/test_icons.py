"""Folder icons: poster download (mocked), ICO sizes, square padding, ini, attrs, undo."""

from __future__ import annotations

import io
from pathlib import Path

import pytest
from PIL import Image

from cinefold.core.executor import apply_plan
from cinefold.core.icons import (
    DEFAULT_ICON_SIZES,
    IconError,
    IconSkipped,
    make_icon_setter,
    set_folder_icon,
)
from cinefold.core.models import MediaFile, MovieMatch, PlannedAction, PlanStatus, TmdbMovie
from cinefold.core.naming import parse_filename
from cinefold.core.options import ActionOptions
from cinefold.core.settings import Settings
from cinefold.core.undo import undo_run
from conftest import write_media


def _ready_action(folder: Path, poster_path: str | None = "/poster.jpg") -> PlannedAction:
    video = folder / "Frenzy.1972.mkv"
    target_folder = folder / "Alfred Hitchcock- Frenzy 1972"
    action = PlannedAction(
        media=MediaFile(path=video, parsed=parse_filename("Frenzy.1972.mkv")),
        folder=target_folder,
        target=target_folder / "Frenzy.1972.mkv",
        folder_name="Alfred Hitchcock- Frenzy 1972",
        status=PlanStatus.READY,
    )
    if poster_path is not None:
        action.match = MovieMatch(
            movie=TmdbMovie(
                tmdb_id=1,
                title="Frenzy",
                original_title=None,
                year=1972,
                poster_path=poster_path,
            ),
            director="Alfred Hitchcock",
            score=0.95,
        )
    return action


def _poster_bytes(size: tuple[int, int] = (100, 150)) -> bytes:
    image = Image.new("RGB", size, (200, 50, 50))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def test_icon_creates_ico_and_desktop_ini(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    def download(url, session=None, timeout=15.0):
        return _poster_bytes()

    created = set_folder_icon(action, download=download)

    assert len(created.files) == 2
    assert (action.folder / "folder.ico").is_file()
    assert (action.folder / "desktop.ini").is_file()
    ini = (action.folder / "desktop.ini").read_text(encoding="ascii")
    assert "IconResource=folder.ico,0" in ini
    assert "IconFile=folder.ico" in ini
    assert "IconIndex=0" in ini
    assert created.diagnostics is not None
    assert created.diagnostics.icon_bytes > 0
    assert "256x256" in created.diagnostics.icon_sizes


def test_icon_ico_has_all_sizes(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    set_folder_icon(action, download=lambda url, session=None, timeout=15.0: _poster_bytes())

    from PIL import Image as PILImage

    with PILImage.open(action.folder / "folder.ico") as image:
        assert image.info.get("sizes") == set(DEFAULT_ICON_SIZES)


def test_icon_square_padding(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    def download(url, session=None, timeout=15.0):
        return _poster_bytes((60, 90))

    set_folder_icon(action, download=download)

    # The largest icon must be square.
    from PIL import Image as PILImage

    with PILImage.open(action.folder / "folder.ico") as image:
        assert image.size[0] == image.size[1]


def test_icon_skips_existing_desktop_ini(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)
    action.folder.mkdir(parents=True)
    (action.folder / "desktop.ini").write_text("existing", encoding="utf-8")

    with pytest.raises(IconSkipped):
        set_folder_icon(action, download=lambda url, session=None, timeout=15.0: _poster_bytes())


def test_icon_no_poster_raises(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies, poster_path=None)

    with pytest.raises(IconError):
        set_folder_icon(action, download=lambda url, session=None, timeout=15.0: _poster_bytes())


def test_icon_download_failure_raises(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    def broken(url, session=None, timeout=15.0):
        raise OSError("network down")

    with pytest.raises(IconError):
        set_folder_icon(action, download=broken)


def test_icon_failure_does_not_block_move(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    def broken(url, session=None, timeout=15.0):
        raise OSError("no icon for you")

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=make_icon_setter(download=broken),
    )

    assert result.moved == 1
    assert (action.folder / "Frenzy.1972.mkv").is_file()
    import json

    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    assert any("no icon for you" in warning for warning in log["entries"][0]["warnings"])


def test_icon_undo_removes_files(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    def download(url, session=None, timeout=15.0):
        return _poster_bytes()

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=make_icon_setter(download=download),
    )

    undo_run(result.log_path)

    assert not action.folder.exists()


def test_icon_disabled_skips_setter(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)
    calls: list[str] = []

    def setter(planned: PlannedAction) -> list[Path]:
        calls.append(str(planned.folder))
        return []

    from cinefold.core.executor import apply_plan as _apply

    _apply(
        [action],
        root=movies,
        settings=Settings(actions=ActionOptions(icons=False)),
        log_dir=tmp_path / "runs",
        icon_setter=setter,
    )

    assert calls == []


def test_undo_keeps_desktop_ini_and_ico_the_run_did_not_create(tmp_path: Path) -> None:
    """A skipped icon step must never let undo delete the user's own files."""
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(actions=ActionOptions(icons=False)),
        log_dir=tmp_path / "runs",
    )
    assert result.moved == 1

    # The user's own icon metadata, created after the run (for example because
    # their sync tool or Explorer added it). The run itself created neither.
    user_ini = action.folder / "desktop.ini"
    user_ini.write_text("[.ShellClassInfo]\nIconFile=my-theme.ico\n", encoding="utf-8")
    user_ico = action.folder / "my-theme.ico"
    user_ico.write_bytes(b"user icon")

    undo_run(result.log_path)

    assert user_ini.is_file(), "Undo deleted a desktop.ini it did not create"
    assert user_ico.is_file(), "Undo deleted an .ico it did not create"
    assert (movies / "Frenzy.1972.mkv").is_file()


def test_undo_removes_icon_files_the_run_did_create(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = _ready_action(movies)

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=make_icon_setter(
            download=lambda url, session=None, timeout=15.0: _poster_bytes()
        ),
    )
    assert result.moved == 1
    assert (action.folder / "folder.ico").is_file()
    assert (action.folder / "desktop.ini").is_file()

    undo_run(result.log_path)

    assert not (action.folder / "folder.ico").exists()
    assert not (action.folder / "desktop.ini").exists()
