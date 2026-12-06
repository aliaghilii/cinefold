"""Command line interface for CineFold.

``preview`` is the default and never touches files. ``apply`` only moves
anything when ``--yes`` is passed, and every apply can be reverted with
``undo``.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
from pathlib import Path

from cinefold.appinfo import APP_DESCRIPTION, APP_NAME, APP_VERSION
from cinefold.core.errors import CineFoldError, SettingsError, TmdbAuthError
from cinefold.core.executor import apply_plan
from cinefold.core.icons import make_icon_setter
from cinefold.core.matching import apply_manual_match, lookup_movie_input
from cinefold.core.models import PlannedAction, PlanStatus
from cinefold.core.planner import plan_folder, summarize
from cinefold.core.runlog import runs_dir
from cinefold.core.settings import Settings, mask_api_key
from cinefold.core.tmdb import TmdbClient
from cinefold.core.undo import UndoError, list_runs, undo_last, undo_run

STATUS_WIDTH = 7
FILE_WIDTH = 40
FOLDER_WIDTH = 46
LINE_WIDTH = 118


def _configure_console() -> None:
    """Make sure Persian and other Unicode names print on Windows consoles."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except (ValueError, OSError):
            continue


def _fit(text: str, width: int) -> str:
    if len(text) <= width:
        return text.ljust(width)
    return text[: width - 1] + "…"


def _make_client(settings: Settings) -> TmdbClient:
    return TmdbClient(settings.tmdb_api_key, language=settings.language)


def _require_key(settings: Settings) -> bool:
    if settings.tmdb_api_key:
        return True
    print("No TMDb API key is configured.", file=sys.stderr)
    print(
        "Get a free key at https://www.themoviedb.org/settings/api, then run:\n"
        "  cinefold config set-key",
        file=sys.stderr,
    )
    return False


def _print_plan(actions: list[PlannedAction]) -> None:
    if not actions:
        print("No video files found in that folder.")
        return
    print(f"{'STATUS':<{STATUS_WIDTH}} {'FILE':<{FILE_WIDTH}} {'NEW FOLDER':<{FOLDER_WIDTH}} NOTE")
    print("-" * LINE_WIDTH)
    for action in actions:
        print(
            f"{_fit(action.status.value.upper(), STATUS_WIDTH)} "
            f"{_fit(action.source.name, FILE_WIDTH)} "
            f"{_fit(action.folder_name or '-', FOLDER_WIDTH)} "
            f"{action.reason}"
        )
    counts = summarize(actions)
    print()
    print(
        f"{counts['ready']} ready, {counts['review']} need review, "
        f"{counts['skip']} skipped, {counts['error']} errors"
    )


def _apply_match_overrides(
    actions: list[PlannedAction],
    specs: list[str] | None,
    settings: Settings,
    tmdb: TmdbClient,
) -> list[PlannedAction]:
    """Re-plan the files named in ``--match FILE=TMDB_ID`` specifications."""
    if not specs:
        return actions
    updated = list(actions)
    indexes = {action.source.name.casefold(): index for index, action in enumerate(updated)}
    for spec in specs:
        name, separator, value = spec.rpartition("=")
        name = Path(name.strip().strip('"').replace("\\", "/")).name
        value = value.strip().strip('"')
        if not separator or not name or not value:
            raise CineFoldError(f"Bad --match value {spec!r}; use FILE=TMDB_ID.")
        index = indexes.get(name.casefold())
        if index is None:
            raise CineFoldError(f"--match {spec!r}: no scanned file is named {name!r}.")
        candidate = lookup_movie_input(tmdb, value)
        updated[index] = apply_manual_match(
            updated[index],
            settings,
            candidate.movie,
            candidate.director,
            reason="Matched by hand with --match.",
        )
    return updated


def cmd_preview(args: argparse.Namespace) -> int:
    settings = Settings.load()
    if not _require_key(settings):
        return 1
    client = _make_client(settings)
    actions = plan_folder(Path(args.folder), settings, client)
    actions = _apply_match_overrides(actions, args.match, settings, client)
    if args.json:
        payload = [action.to_dict() for action in actions]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_plan(actions)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    settings = Settings.load()
    if args.no_icon:
        settings.set_folder_icon = False
    if not _require_key(settings):
        return 1
    root = Path(args.folder)
    client = _make_client(settings)
    actions = plan_folder(root, settings, client)
    actions = _apply_match_overrides(actions, args.match, settings, client)
    if args.include_review:
        for action in actions:
            if action.status == PlanStatus.REVIEW:
                action.status = PlanStatus.READY
                action.reason = "Approved with --include-review."
    _print_plan(actions)

    ready = [action for action in actions if action.status == PlanStatus.READY]
    print()
    if not args.yes:
        print(f"Dry run: nothing was moved. {len(ready)} file(s) would be organized.")
        print("Re-run with --yes to apply.")
        return 0
    if not ready:
        print("Nothing to apply.")
        return 0

    icon_setter = make_icon_setter() if settings.set_folder_icon else None
    result = apply_plan(actions, root=root, settings=settings, icon_setter=icon_setter)
    if result.log_path is None:  # pragma: no cover - guarded by `ready` above
        print("Nothing to apply.")
        return 0
    for outcome in result.outcomes:
        if outcome.status == "failed":
            print(f"  FAILED {outcome.action.source.name}: {outcome.message}")
    print(f"Moved {result.moved} file(s), {result.failed} failed.")
    print(f"Log: {result.log_path}")
    print(f"Undo with: cinefold undo --run {result.run_id}")
    return 0 if result.failed == 0 else 1


def cmd_undo(args: argparse.Namespace) -> int:
    if args.list_runs:
        runs = list_runs()
        if not runs:
            print("No runs recorded.")
            return 0
        for run in runs:
            state = "undone" if run["undone_at"] else "undoable"
            print(f"{run['run_id']}  {run['started_at']}  {run['moved']} moved  {state}")
        return 0

    try:
        if args.run_id:
            log_path = runs_dir() / f"{args.run_id}.json"
            if not log_path.exists():
                print(f"No run with id {args.run_id}.", file=sys.stderr)
                return 1
            result = undo_run(log_path)
        else:
            result = undo_last()
    except UndoError as exc:
        print(str(exc), file=sys.stderr)
        return 1

    for outcome in result.outcomes:
        message = f" {outcome.message}" if outcome.message else ""
        print(f"  {outcome.status.upper():<9} {Path(outcome.source).name}{message}")
    print(f"Restored {result.restored} file(s), {result.failed} failed.")
    return 0 if result.failed == 0 else 1


def cmd_config(args: argparse.Namespace) -> int:
    settings = Settings.load()
    if args.config_command == "show":
        print(f"Config file:     {settings.default_path()}")
        print(f"TMDb API key:    {mask_api_key(settings.tmdb_api_key)}")
        print(f"Folder template: {settings.folder_template}")
        print(f"Folder icons:    {'on' if settings.set_folder_icon else 'off'}")
        print(f"TMDb language:   {settings.language}")
        return 0
    if args.config_command == "set-key":
        key = getpass.getpass("TMDb API key (input hidden): ").strip()
        if not key:
            print("No key entered; nothing was changed.", file=sys.stderr)
            return 1
        settings.tmdb_api_key = key
        path = settings.save()
        print(f"Saved TMDb API key ({mask_api_key(key)}) to {path}")
        return 0
    if args.config_command == "set-template":
        settings.folder_template = args.value
        path = settings.save()
        print(f"Folder template set to: {settings.folder_template}")
        print(f"Saved to {path}")
        return 0
    if args.config_command == "set-language":
        settings.language = args.value
        path = settings.save()
        print(f"TMDb language set to: {settings.language}")
        print(f"Saved to {path}")
        return 0
    return 1  # pragma: no cover - argparse enforces a valid subcommand


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=APP_NAME.lower(), description=APP_DESCRIPTION)
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {APP_VERSION}")
    subparsers = parser.add_subparsers(dest="command", required=True)

    preview = subparsers.add_parser(
        "preview", help="show what would happen without touching any file"
    )
    preview.add_argument("folder", help="folder containing loose movie files")
    preview.add_argument("--json", action="store_true", help="print the plan as JSON")
    preview.add_argument(
        "--match",
        action="append",
        metavar="FILE=TMDB_ID",
        help="use a specific TMDb movie for one file (repeatable)",
    )
    preview.set_defaults(func=cmd_preview)

    apply = subparsers.add_parser("apply", help="organize files (needs --yes to move)")
    apply.add_argument("folder", help="folder containing loose movie files")
    apply.add_argument("--yes", action="store_true", help="actually move the files")
    apply.add_argument(
        "--include-review",
        action="store_true",
        help="also apply matches that were flagged for review",
    )
    apply.add_argument(
        "--no-icon", action="store_true", help="do not set the poster as folder icon"
    )
    apply.add_argument(
        "--match",
        action="append",
        metavar="FILE=TMDB_ID",
        help="use a specific TMDb movie for one file (repeatable)",
    )
    apply.set_defaults(func=cmd_apply)

    undo = subparsers.add_parser("undo", help="revert the last apply run")
    undo.add_argument("--run", dest="run_id", help="run id to undo (default: the last run)")
    undo.add_argument("--list", dest="list_runs", action="store_true", help="list runs")
    undo.set_defaults(func=cmd_undo)

    config = subparsers.add_parser("config", help="view or change settings")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    config_sub.add_parser("show", help="print the current settings")
    key = config_sub.add_parser("set-key", help="store your TMDb API key")
    key.set_defaults(config_command="set-key")
    template = config_sub.add_parser("set-template", help="change the folder name template")
    template.add_argument("value", help='for example "{director}- {title} {year}"')
    language = config_sub.add_parser("set-language", help="change the TMDb language")
    language.add_argument("value", help='for example "fa-IR" or "en-US"')
    config.set_defaults(func=cmd_config)

    return parser


def main(argv: list[str] | None = None) -> int:
    _configure_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SettingsError as exc:
        print(f"Settings error: {exc}", file=sys.stderr)
        return 1
    except TmdbAuthError as exc:
        print(f"TMDb: {exc}", file=sys.stderr)
        return 1
    except CineFoldError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
