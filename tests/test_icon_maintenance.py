"""Icon hardening: ini content, attributes, diagnostics, refresh, repair."""

from __future__ import annotations

import io
import json
import os
from pathlib import Path

import pytest
from PIL import Image

from cinefold.core import icons
from cinefold.core.executor import apply_plan
from cinefold.core.icons import (
    DESKTOP_INI_TEXT,
    IconDiagnostics,
    IconError,
    IconOutcome,
    diagnose_folder,
    iconed_folders,
    refresh_icons,
    repair_icons,
    set_folder_icon,
)
from cinefold.core.models import (
    ActionType,
    MediaFile,
    MovieMatch,
    PlannedAction,
    PlanStatus,
    TmdbMovie,
)
from cinefold.core.naming import parse_filename
from cinefold.core.paths import fs_path, get_file_attributes, make_dirs, path_exists
from cinefold.core.settings import Settings


def _poster_bytes(size: tuple[int, int] = (100, 150)) -> bytes:
    image = Image.new("RGB", size, (200, 50, 50))
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _download(url, session=None, timeout=15.0):
    return _poster_bytes()


def _action(folder: Path) -> PlannedAction:
    video = folder / "Frenzy.1972.mkv"
    target_folder = folder / "Alfred Hitchcock- Frenzy 1972"
    action = PlannedAction(
        media=MediaFile(path=video, parsed=parse_filename("Frenzy.1972.mkv")),
        folder=target_folder,
        target=target_folder / "Frenzy.1972.mkv",
        folder_name="Alfred Hitchcock- Frenzy 1972",
        status=PlanStatus.READY,
    )
    action.match = MovieMatch(
        movie=TmdbMovie(
            tmdb_id=1,
            title="Frenzy",
            original_title=None,
            year=1972,
            poster_path="/poster.jpg",
        ),
        director="Alfred Hitchcock",
        score=0.95,
    )
    return action


def test_desktop_ini_is_ascii_and_has_both_icon_keys(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)

    set_folder_icon(action, download=_download)

    raw = (action.folder / "desktop.ini").read_bytes()
    assert raw.decode("ascii") == DESKTOP_INI_TEXT
    assert b"IconResource=folder.ico,0" in raw
    assert b"IconFile=folder.ico" in raw
    assert b"IconIndex=0" in raw


def test_persian_folder_name_gets_a_working_icon(tmp_path: Path) -> None:
    movies = tmp_path / "فیلم‌ها"
    movies.mkdir()
    action = _action(movies)
    action.folder = movies / "فرنزی ۱۹۷۲"

    outcome = set_folder_icon(action, download=_download)

    assert action.folder.name == "فرنزی ۱۹۷۲"
    assert (action.folder / "folder.ico").is_file()
    # The ini holds only ASCII, so non-Latin folder names cannot break it.
    (action.folder / "desktop.ini").read_bytes().decode("ascii")
    assert outcome.diagnostics is not None
    assert outcome.diagnostics.folder.endswith("فرنزی ۱۹۷۲")


@pytest.mark.skipif(os.name != "nt", reason="Windows attributes only")
def test_icon_files_are_hidden_and_folder_is_read_only(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)

    set_folder_icon(action, download=_download)

    hidden_system = 0x2 | 0x4
    ico_attributes = get_file_attributes(action.folder / "folder.ico")
    ini_attributes = get_file_attributes(action.folder / "desktop.ini")
    folder_attributes = get_file_attributes(action.folder)
    assert ico_attributes & hidden_system == hidden_system
    assert ini_attributes & hidden_system == hidden_system
    assert folder_attributes & 0x1


def test_drive_diagnostics_are_collected(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)
    monkeypatch.setattr(icons, "_drive_type", lambda folder: "removable")
    monkeypatch.setattr(icons, "_volume_filesystem", lambda folder: "exFAT")

    outcome = set_folder_icon(action, download=_download)

    assert outcome.diagnostics is not None
    assert outcome.diagnostics.drive_type == "removable"
    assert outcome.diagnostics.filesystem == "exFAT"
    assert "exFAT" in outcome.diagnostics.as_text()


@pytest.mark.skipif(os.name != "nt", reason="Windows attributes only")
def test_missing_attributes_become_warnings(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)
    monkeypatch.setattr(icons, "_get_attributes", lambda path: 0)
    monkeypatch.setattr(icons, "_volume_filesystem", lambda folder: "exFAT")

    outcome = set_folder_icon(action, download=_download)

    assert outcome.warnings
    assert any("did not keep" in warning for warning in outcome.warnings)
    assert any("exFAT" in warning for warning in outcome.warnings)
    # A warning never stops the icon from being written.
    assert (action.folder / "folder.ico").is_file()


def test_diagnose_folder_reports_frames(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)
    set_folder_icon(action, download=_download)

    diagnostics = diagnose_folder(action.folder)

    assert diagnostics.icon_bytes > 0
    assert "256x256" in diagnostics.icon_sizes
    assert diagnostics.windows_version


def test_long_folder_path_still_gets_an_icon(tmp_path: Path) -> None:
    deep = tmp_path
    for index in range(9):
        deep = deep / f"{index:02d}-{'a' * 28}"
    try:
        make_dirs(deep / "Alfred Hitchcock- Frenzy 1972")
    except OSError:
        pytest.skip("This Windows install does not allow long paths")
    action = _action(deep)

    outcome = set_folder_icon(action, download=_download)

    assert path_exists(outcome.files[0])
    with open(fs_path(action.folder / "desktop.ini"), encoding="ascii") as handle:
        assert "IconFile=folder.ico" in handle.read()


def test_existing_user_desktop_ini_is_untouched(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)
    action.folder.mkdir(parents=True)
    ini = action.folder / "desktop.ini"
    ini.write_text("[.ShellClassInfo]\nIconFile=my-theme.ico\n", encoding="utf-8")

    with pytest.raises(IconError):
        set_folder_icon(action, download=_download)

    assert ini.read_text(encoding="utf-8") == "[.ShellClassInfo]\nIconFile=my-theme.ico\n"
    assert not (action.folder / "folder.ico").exists()


def test_repair_rewrites_ini_and_reuses_the_icon(tmp_path: Path) -> None:
    folder = tmp_path / "Lost (2004)"
    folder.mkdir()
    ico = folder / "folder.ico"
    ico.write_bytes(b"existing icon bytes")
    (folder / "desktop.ini").write_text("damaged", encoding="utf-8")

    result = repair_icons([folder])

    assert result.repaired == 1
    assert (folder / "desktop.ini").read_text(encoding="ascii") == DESKTOP_INI_TEXT
    assert ico.read_bytes() == b"existing icon bytes"


def test_repair_skips_a_missing_icon_file(tmp_path: Path) -> None:
    folder = tmp_path / "Lost (2004)"
    folder.mkdir()

    result = repair_icons([folder])

    assert result.skipped == 1
    assert "folder.ico is missing" in result.outcomes[0].message


def test_repair_skips_a_foreign_desktop_ini(tmp_path: Path) -> None:
    folder = tmp_path / "Lost (2004)"
    folder.mkdir()
    (folder / "folder.ico").write_bytes(b"icon")
    ini = folder / "desktop.ini"
    ini.write_text("[.ShellClassInfo]\nIconFile=my-theme.ico\n", encoding="utf-8")

    result = repair_icons([folder])

    assert result.skipped == 1
    assert ini.read_text(encoding="utf-8").startswith("[.ShellClassInfo]")


def test_repair_finds_folders_in_the_run_logs(tmp_path: Path) -> None:
    folder = tmp_path / "Lost (2004)"
    folder.mkdir()
    (folder / "folder.ico").write_bytes(b"icon")
    logs = tmp_path / "runs"
    logs.mkdir()
    (logs / "20260101-120000.json").write_text(
        json.dumps(
            {
                "run_id": "20260101-120000",
                "entries": [
                    {"status": "iconed", "icon_files": [str(folder / "desktop.ini")]},
                ],
            }
        ),
        encoding="utf-8",
    )

    assert iconed_folders(logs) == [folder]

    result = repair_icons(log_dir=logs)

    assert result.repaired == 1
    assert (folder / "desktop.ini").is_file()


def test_refresh_icons_notifies_the_tree_and_the_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    notified: list[Path] = []
    monkeypatch.setattr(icons, "SHChangeNotify", notified.append)
    root = tmp_path / "library"
    (root / "Lost (2004)" / "Season 1").mkdir(parents=True)

    result = refresh_icons(root, runner=lambda command: 0)

    assert result.folders == 3
    assert len(notified) == 3
    assert result.ie4uinit == "ran"
    assert result.warnings == []


def test_refresh_icons_reports_a_failing_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(icons, "SHChangeNotify", lambda path: None)
    root = tmp_path / "library"
    root.mkdir()

    result = refresh_icons(root, runner=lambda command: 1)

    assert result.ie4uinit == "failed (exit 1)"
    assert result.warnings


def test_refresh_icons_rejects_a_missing_folder(tmp_path: Path) -> None:
    with pytest.raises(IconError):
        refresh_icons(tmp_path / "nope")


def test_run_log_records_icon_diagnostics(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)
    action.folder.mkdir(parents=True)
    (action.folder / "folder.ico").write_bytes(b"icon")
    action.action_type = ActionType.SET_ICON

    def setter(planned: PlannedAction) -> IconOutcome:
        return IconOutcome(
            files=[planned.folder / "folder.ico"],
            diagnostics=diagnose_folder(planned.folder),
        )

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=setter,
    )

    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    entry = log["entries"][0]
    assert entry["icon_diagnostics"]["drive_type"]
    assert entry["icon_diagnostics"]["icon_bytes"] == 4


def test_run_log_records_diagnostics_of_a_failed_icon(tmp_path: Path) -> None:
    movies = tmp_path / "movies"
    movies.mkdir()
    action = _action(movies)
    action.folder.mkdir(parents=True)
    action.action_type = ActionType.SET_ICON

    def setter(planned: PlannedAction) -> list[Path]:
        raise IconError("no icon for you", diagnostics=diagnose_folder(planned.folder))

    result = apply_plan(
        [action],
        root=movies,
        settings=Settings(),
        log_dir=tmp_path / "runs",
        icon_setter=setter,
    )

    log = json.loads(result.log_path.read_text(encoding="utf-8"))
    entry = log["entries"][0]
    assert result.failed == 1
    assert entry["status"] == "failed"
    assert entry["icon_diagnostics"]["folder"] == str(action.folder)
    assert any("no icon for you" in warning for warning in entry["warnings"])


def test_diagnostics_to_dict_is_json_ready() -> None:
    diagnostics = IconDiagnostics(
        folder="C:/x",
        drive_type="fixed",
        filesystem="NTFS",
        windows_version="Windows-11",
        desktop_ini_existed=False,
        icon_bytes=10,
        icon_sizes=("16x16",),
        attributes_expected={"folder.ico": 6},
        attributes_actual={"folder.ico": 6},
    )

    payload = diagnostics.to_dict()

    json.dumps(payload)
    assert payload["icon_sizes"] == ["16x16"]
