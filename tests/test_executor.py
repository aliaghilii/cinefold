"""Apply and undo: moves, logs, collisions, icons, and long paths."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from cinefold.core.executor import apply_plan
from cinefold.core.models import MediaFile, PlannedAction, PlanStatus
from cinefold.core.naming import parse_filename
from cinefold.core.options import ActionOptions
from cinefold.core.paths import path_exists
from cinefold.core.settings import Settings
from cinefold.core.undo import UndoError, undo_run
from conftest import write_media


def ready_action(
    folder: Path,
    name: str = "Frenzy.1972.mkv",
    *,
    folder_name: str = "Alfred Hitchcock- Frenzy 1972",
    sidecars: list[Path] | None = None,
    status: PlanStatus = PlanStatus.READY,
) -> PlannedAction:
    video = folder / name
    target_folder = folder / folder_name
    return PlannedAction(
        media=MediaFile(path=video, parsed=parse_filename(name)),
        folder=target_folder,
        target=target_folder / name,
        folder_name=folder_name,
        status=status,
        sidecars=list(sidecars or []),
    )


def test_apply_moves_video_and_sidecars(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    write_media(movies, "Frenzy.1972.srt")
    action = ready_action(movies, sidecars=[movies / "Frenzy.1972.srt"])

    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")

    assert result.moved == 1
    assert not (movies / "Frenzy.1972.mkv").exists()
    assert (action.folder / "Frenzy.1972.mkv").is_file()
    assert (action.folder / "Frenzy.1972.srt").is_file()

    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    entry = log["entries"][0]
    assert entry["status"] == "moved"
    assert entry["folder_created"] is True
    assert entry["sidecars"][0]["status"] == "moved"
    assert log["finished_at"]


def test_review_actions_are_not_applied(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies, status=PlanStatus.REVIEW)

    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")

    assert result.log_path is None
    assert result.outcomes == []
    assert (movies / "Frenzy.1972.mkv").exists()


def test_existing_target_folder_is_never_overwritten(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)
    action.folder.mkdir(parents=True)

    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")

    assert result.failed == 1
    assert (movies / "Frenzy.1972.mkv").exists()


def test_undo_restores_files_and_removes_created_folder(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    write_media(movies, "Frenzy.1972.srt")
    action = ready_action(movies, sidecars=[movies / "Frenzy.1972.srt"])
    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")

    undo = undo_run(result.log_path)

    assert undo.restored == 1
    assert (movies / "Frenzy.1972.mkv").is_file()
    assert (movies / "Frenzy.1972.srt").is_file()
    assert not action.folder.exists()
    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    assert log["undone_at"]
    assert log["entries"][0]["undone"] is True


def test_undo_twice_is_refused(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)
    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")
    undo_run(result.log_path)

    with pytest.raises(UndoError):
        undo_run(result.log_path)


def test_undo_keeps_folder_that_has_new_files(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)
    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")
    write_media(action.folder, "extra.txt")

    undo_run(result.log_path)

    assert (movies / "Frenzy.1972.mkv").is_file()
    assert (action.folder / "extra.txt").is_file()


def test_undo_does_not_overwrite_a_reappeared_original(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)
    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")
    write_media(movies, "Frenzy.1972.mkv", content="new file")

    undo = undo_run(result.log_path)

    assert undo.restored == 0
    assert (movies / "Frenzy.1972.mkv").read_text(encoding="utf-8") == "new file"
    assert (action.folder / "Frenzy.1972.mkv").is_file()


def test_icon_files_are_recorded_and_removed_on_undo(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)

    def icon_setter(planned: PlannedAction) -> list[Path]:
        ico = planned.folder / "Frenzy.ico"
        ico.write_bytes(b"ico")
        ini = planned.folder / "desktop.ini"
        ini.write_text("[.ShellClassInfo]", encoding="utf-8")
        return [ico, ini]

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=icon_setter,
    )
    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    assert len(log["entries"][0]["icon_files"]) == 2

    undo_run(result.log_path)

    assert not action.folder.exists()


def test_icon_failure_does_not_block_the_move(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)

    def broken_icon_setter(_planned: PlannedAction) -> list[Path]:
        raise OSError("no icon for you")

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=broken_icon_setter,
    )

    assert result.moved == 1
    assert (action.folder / "Frenzy.1972.mkv").is_file()
    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    assert any("no icon for you" in warning for warning in log["entries"][0]["warnings"])


def test_icon_setter_skipped_when_disabled(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    action = ready_action(movies)
    calls: list[str] = []

    def icon_setter(planned: PlannedAction) -> list[Path]:
        calls.append(str(planned.folder))
        return []

    apply_plan(
        [action],
        root=movies,
        settings=Settings(actions=ActionOptions(icons=False)),
        log_dir=tmp_path / "runs",
        icon_setter=icon_setter,
    )

    assert calls == []


def test_apply_supports_long_paths(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    write_media(movies, "Frenzy.1972.mkv")
    long_name = "L" * 180
    action = ready_action(movies, folder_name=long_name)
    assert len(str(action.target)) > 260

    result = apply_plan([action], root=movies, settings=Settings(), log_dir=tmp_path / "runs")

    assert result.moved == 1
    assert path_exists(action.target)

    undo_run(result.log_path)
    assert (movies / "Frenzy.1972.mkv").is_file()
