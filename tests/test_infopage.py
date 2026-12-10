"""The optional CineFold.html info page: rendering, planning, apply, undo."""

from __future__ import annotations

import json
from pathlib import Path

from cinefold.core.executor import apply_plan
from cinefold.core.infopage import INFO_FILE_NAME, render_info_page
from cinefold.core.models import ActionType, MediaFile, PlannedAction, PlanStatus
from cinefold.core.naming import parse_filename
from cinefold.core.options import ActionOptions
from cinefold.core.planner import build_plan
from cinefold.core.settings import Settings
from cinefold.core.undo import undo_last
from conftest import FakeTmdb, make_movie, write_media

MOVIE = "Frenzy.1972.mkv"


def _movie_media(tmp_path: Path) -> tuple[MediaFile, Path]:
    movies = tmp_path / "movies"
    movies.mkdir()
    path = write_media(movies, MOVIE)
    return MediaFile(path=path, parsed=parse_filename(path.name), library_root=movies), movies


def _fake() -> FakeTmdb:
    return FakeTmdb({"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"})


def _info_action(folder: Path, *, info: dict | None = None) -> PlannedAction:
    return PlannedAction(
        media=MediaFile(
            path=folder,
            parsed=parse_filename(folder.name),
            library_root=folder.parent,
        ),
        folder=folder,
        target=folder / INFO_FILE_NAME,
        folder_name=folder.name,
        status=PlanStatus.READY,
        action_type=ActionType.INFO_PAGE,
        info={
            "title": "Frenzy",
            "year": 1972,
            "kind": "movie",
            "plot": "A wrong man is hunted by the police.",
            "genres": ["Thriller"],
            "rating": 7.4,
            "imdb_id": "tt0068611",
            "source": "Cinemeta",
            "language": "en-US",
            **(info or {}),
        },
    )


# -- rendering --------------------------------------------------------------


def test_info_page_escapes_metadata() -> None:
    html = render_info_page(
        {
            "title": "A & B <script>",
            "plot": "<b>not markup</b>",
            "imdb_id": "tt0068611",
            "source": "Cinemeta",
        }
    )

    assert "A &amp; B &lt;script&gt;" in html
    assert "&lt;b&gt;not markup&lt;/b&gt;" in html
    assert "https://www.imdb.com/title/tt0068611/" in html
    assert "<script>" not in html


def test_info_page_rtl_for_persian() -> None:
    html = render_info_page({"title": "فرنزی", "language": "fa-IR"})

    assert 'dir="rtl"' in html
    assert 'lang="fa-IR"' in html


def test_info_page_lists_seasons() -> None:
    html = render_info_page(
        {
            "title": "Lost",
            "kind": "show",
            "seasons": [
                {"season": 1, "episodes": [{"number": 1, "title": "Pilot"}]},
            ],
        }
    )

    assert "Season 1" in html
    assert "E01 · Pilot" in html


# -- planning ---------------------------------------------------------------


def test_info_page_is_off_by_default(tmp_path: Path) -> None:
    media, _root = _movie_media(tmp_path)

    actions = build_plan([media], Settings(tmdb_api_key="k"), _fake())

    assert not [a for a in actions if a.action_type is ActionType.INFO_PAGE]


def test_info_page_is_planned_per_movie_folder(tmp_path: Path) -> None:
    media, _root = _movie_media(tmp_path)

    actions = build_plan(
        [media],
        Settings(tmdb_api_key="k", actions=ActionOptions(info_page=True)),
        _fake(),
    )

    infos = [a for a in actions if a.action_type is ActionType.INFO_PAGE]
    assert len(infos) == 1
    assert infos[0].status is PlanStatus.READY
    assert infos[0].target == infos[0].folder / INFO_FILE_NAME
    assert infos[0].info is not None
    assert infos[0].info["title"] == "Frenzy"


def test_info_page_asks_the_provider_for_the_language(tmp_path: Path) -> None:
    media, _root = _movie_media(tmp_path)

    class InfoTmdb(FakeTmdb):
        def __init__(self) -> None:
            super().__init__(
                {"Frenzy": [make_movie(1, "Frenzy", 1972)]}, {1: "Alfred Hitchcock"}
            )
            self.languages: list[tuple[str, str | None]] = []

        def get_info(self, kind: str, item_id: int, language: str | None = None) -> dict:
            self.languages.append((kind, language))
            return {"title": "Frenzy", "plot": "Plot", "kind": "movie", "source": "TMDb"}

    fake = InfoTmdb()
    actions = build_plan(
        [media],
        Settings(
            tmdb_api_key="k",
            info_language="fa-IR",
            actions=ActionOptions(info_page=True),
        ),
        fake,
    )

    assert fake.languages == [("movie", "fa-IR")]
    info = next(a for a in actions if a.action_type is ActionType.INFO_PAGE)
    assert info.info is not None
    assert info.info["language"] == "fa-IR"


def test_existing_info_page_is_skipped(tmp_path: Path) -> None:
    media, _root = _movie_media(tmp_path)
    settings = Settings(tmdb_api_key="k", actions=ActionOptions(info_page=True))
    first = build_plan([media], settings, _fake())
    folder = next(a for a in first if a.action_type is ActionType.INFO_PAGE).folder
    folder.mkdir(parents=True, exist_ok=True)
    (folder / INFO_FILE_NAME).write_text("old", encoding="utf-8")

    actions = build_plan([media], settings, _fake())

    info = next(a for a in actions if a.action_type is ActionType.INFO_PAGE)
    assert info.status is PlanStatus.SKIP
    assert "already has" in info.reason


# -- apply and undo ---------------------------------------------------------


def test_apply_writes_the_page_and_undo_removes_it(tmp_path: Path) -> None:
    folder = tmp_path / "Alfred Hitchcock- Frenzy 1972"
    folder.mkdir()
    action = _info_action(folder)
    log_dir = tmp_path / "runs"

    result = apply_plan([action], root=tmp_path, settings=Settings(), log_dir=log_dir)

    assert result.info_pages == 1
    page = folder / INFO_FILE_NAME
    assert page.exists()
    assert "Frenzy" in page.read_text(encoding="utf-8")
    entry = json.loads(next(log_dir.glob("*.json")).read_text(encoding="utf-8"))["entries"][0]
    assert entry["status"] == "infoed"
    assert str(page) in entry["info_files"]

    undo_last(log_dir)

    assert not page.exists()


def test_info_language_round_trips_through_settings(tmp_path: Path) -> None:
    path = Settings(info_language="fa-IR").save(tmp_path / "config.json")

    assert Settings.load(path).info_language == "fa-IR"


def test_apply_skips_an_existing_page(tmp_path: Path) -> None:
    folder = tmp_path / "Alfred Hitchcock- Frenzy 1972"
    folder.mkdir()
    page = folder / INFO_FILE_NAME
    page.write_text("pretend", encoding="utf-8")

    result = apply_plan(
        [_info_action(folder)],
        root=tmp_path,
        settings=Settings(),
        log_dir=tmp_path / "runs",
    )

    assert result.info_pages == 0
    assert page.read_text(encoding="utf-8") == "pretend"
