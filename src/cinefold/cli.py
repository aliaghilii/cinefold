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
from typing import Any

from cinefold.appinfo import APP_DESCRIPTION, APP_NAME, APP_VERSION
from cinefold.core.errors import CineFoldError, SettingsError, TmdbAuthError
from cinefold.core.executor import apply_plan
from cinefold.core.icons import make_icon_setter, refresh_icons
from cinefold.core.infopage import INFO_FILE_NAME
from cinefold.core.library import ScanResult, scan_library
from cinefold.core.matching import (
    apply_manual_match,
    apply_show_match_to_group,
    lookup_movie_input,
    lookup_tv_input,
)
from cinefold.core.models import ActionType, MatchTier, PlannedAction, PlanStatus
from cinefold.core.options import ActionOptions
from cinefold.core.planner import build_plan, summarize
from cinefold.core.providers import client_is_ready, create_client, provider_label, provider_name
from cinefold.core.runlog import runs_dir
from cinefold.core.settings import (
    MATCHING_STRICTNESS_NAMES,
    PROVIDER_NAMES,
    Settings,
    mask_api_key,
    normalize_provider,
    normalize_strictness,
)
from cinefold.core.shows import find_group, group_actions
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


def _make_client(settings: Settings) -> Any:
    return create_client(settings)


def _require_key(settings: Settings) -> bool:
    """Return False when the configured provider cannot run yet."""
    ready, message = client_is_ready(settings)
    if ready:
        return True
    print(message, file=sys.stderr)
    return False


def _action_type_label(action: PlannedAction) -> str:
    if action.action_type is ActionType.MOVE:
        kind = getattr(action.media, "kind", None) or getattr(
            action.media.parsed, "media_kind", None
        )
        return "Episode" if str(kind).lower().endswith("episode") else "Movie"
    return action.action_type.label


def _print_plan(actions: list[PlannedAction]) -> None:
    if not actions:
        print("No video files found in that folder.")
        return
    print(
        f"{'STATUS':<{STATUS_WIDTH}} {'TYPE':<14} {'FILE':<{FILE_WIDTH}} "
        f"{'NEW FOLDER':<{FOLDER_WIDTH}} NOTE"
    )
    print("-" * LINE_WIDTH)
    shown_group = ""
    for action in actions:
        if action.show_label and action.show_label != shown_group:
            shown_group = action.show_label
            print(f"  [{shown_group}]")
        folder_text = action.folder_name or "-"
        show_folder = getattr(action, "show_folder", None)
        if show_folder is not None and action.action_type is ActionType.MOVE:
            folder_text = f"{show_folder.name}/{folder_text}"
        note = action.reason
        if action.tier is MatchTier.MEDIUM:
            note = f"⚠ {note}" if note else "⚠ Check this match before applying."
        print(
            f"{_fit(action.status.value.upper(), STATUS_WIDTH)} "
            f"{_fit(_action_type_label(action), 14)} "
            f"{_fit(action.source.name, FILE_WIDTH)} "
            f"{_fit(folder_text, FOLDER_WIDTH)} "
            f"{note}"
        )
    counts = summarize(actions)
    ready = [action for action in actions if action.status is PlanStatus.READY]
    warnings = sum(1 for action in actions if action.warnings)
    moves = sum(1 for action in ready if action.action_type is ActionType.MOVE)
    icons = sum(1 for action in ready if action.action_type is ActionType.SET_ICON)
    renames = sum(1 for action in ready if action.action_type is ActionType.RENAME_FOLDER)
    infos = sum(1 for action in ready if action.action_type is ActionType.INFO_PAGE)
    print()
    print(
        f"{counts['ready']} ready ({moves} move(s), {icons} icon(s), {renames} folder "
        f"rename(s), {infos} info page(s)), {counts['review']} need review, "
        f"{counts['skip']} skipped, {counts['error']} errors, {warnings} with warnings"
    )


def _plan_actions(
    root: Path,
    settings: Settings,
    tmdb: Any,
    recursive: bool | None,
) -> tuple[list[PlannedAction], ScanResult]:
    """Scan *root* with the chosen recursion and build the plan."""
    report = scan_library(root, recursive=recursive)
    for warning in report.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    actions = build_plan(report.files, settings, tmdb)
    return actions, report


def _apply_match_show_overrides(
    actions: list[PlannedAction],
    specs: list[str] | None,
    settings: Settings,
    tmdb: Any,
) -> list[PlannedAction]:
    """Re-plan whole show groups named by ``--match-show GROUP=SHOW_ID``."""
    if not specs:
        return actions
    updated = list(actions)
    for spec in specs:
        target, separator, value = spec.rpartition("=")
        target = target.strip().strip('"')
        value = value.strip().strip('"')
        if not separator or not target or not value:
            raise CineFoldError(f"Bad --match-show value {spec!r}; use GROUP_OR_FILE=SHOW_ID.")
        groups = group_actions(updated)
        group = find_group(groups, target)
        if group is None:
            labels = ", ".join(group.label for group in groups) or "none"
            raise CineFoldError(
                f"--match-show {spec!r}: no show group or file matches {target!r}. "
                f"Groups in this scan: {labels}."
            )
        candidate = lookup_tv_input(tmdb, value)
        replanned = apply_show_match_to_group(
            group.actions,
            settings,
            tmdb,
            candidate.movie,
            reason="Matched by hand with --match-show.",
        )
        by_source = {str(action.source): action for action in replanned}
        for index, action in enumerate(updated):
            if str(action.source) in by_source:
                updated[index] = by_source[str(action.source)]
    return updated


def _apply_match_overrides(
    actions: list[PlannedAction],
    specs: list[str] | None,
    settings: Settings,
    tmdb: Any,
) -> list[PlannedAction]:
    """Re-plan the files named in ``--match FILE=MOVIE_ID`` specifications."""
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


def _add_option_flags(parser: argparse.ArgumentParser) -> None:
    """Add the action switches shared by ``preview`` and ``apply``."""
    parser.add_argument(
        "--only",
        choices=["icons", "rename", "move"],
        help="do one thing only: set icons, rename in place, or only move files",
    )
    parser.add_argument("--no-rename", action="store_true", help="never change a file name")
    parser.add_argument(
        "--no-icon", action="store_true", help="do not set the poster as folder icon"
    )
    parser.add_argument(
        "--no-subtitles", action="store_true", help="leave subtitle files where they are"
    )
    parser.add_argument(
        "--no-quality-tag", action="store_true", help="do not add a [1080p]-style tag"
    )
    parser.add_argument(
        "--no-separate",
        action="store_true",
        help="do not route loose items under Movies/ and TV Shows/",
    )
    parser.add_argument(
        "--reorganize-existing",
        action="store_true",
        help="also move items that already look organized (off by default)",
    )
    parser.add_argument(
        "--info-page",
        action="store_true",
        help=f"write a {INFO_FILE_NAME} info page in each organized folder",
    )
    parser.add_argument(
        "--no-info-page", action="store_true", help="do not write info pages"
    )
    parser.add_argument(
        "--info-language",
        metavar="CODE",
        help="language for info pages, for example fa-IR (TMDb only)",
    )
    parser.add_argument(
        "--file-template",
        metavar="TEMPLATE",
        help='movie file name template, for example "{title} ({year}) [{quality}]{ext}"',
    )
    parser.add_argument("--movies-folder", metavar="NAME", help="movie bucket folder name")
    parser.add_argument("--tv-folder", metavar="NAME", help="TV bucket folder name")
    parser.add_argument(
        "--separate-root",
        metavar="FOLDER",
        help="root under which Movies/ and TV Shows/ are created",
    )


def _apply_option_flags(settings: Settings, args: argparse.Namespace) -> Settings:
    """Apply ``--only``/``--no-*`` and the Phase C overrides to the settings."""
    options = settings.actions
    only = getattr(args, "only", None)
    if only:
        options = ActionOptions.for_preset(only)
    for flag, switch in (
        ("no_rename", "rename"),
        ("no_icon", "icons"),
        ("no_subtitles", "subtitles"),
        ("no_quality_tag", "quality_tag"),
        ("no_separate", "separate_library"),
    ):
        if getattr(args, flag, False):
            options = options.with_switch(switch, False)
    if getattr(args, "reorganize_existing", False):
        options = options.with_switch("reorganize_existing", True)
    if getattr(args, "info_page", False):
        options = options.with_switch("info_page", True)
    if getattr(args, "no_info_page", False):
        options = options.with_switch("info_page", False)
    settings.actions = options
    if getattr(args, "info_language", None):
        settings.info_language = str(args.info_language).strip() or settings.info_language
    if getattr(args, "file_template", None):
        settings.file_template = args.file_template
    if getattr(args, "movies_folder", None):
        settings.movies_folder_name = args.movies_folder
    if getattr(args, "tv_folder", None):
        settings.tv_folder_name = args.tv_folder
    if getattr(args, "separate_root", None):
        settings.separate_root = args.separate_root
    return settings


def _recursive_option(args: argparse.Namespace) -> bool | None:
    """Return True/False for --recursive/--no-recursive, or None for auto."""
    if getattr(args, "recursive", False):
        return True
    if getattr(args, "no_recursive", False):
        return False
    return None


def _apply_strictness_flag(settings: Settings, args: argparse.Namespace) -> Settings:
    """Apply ``--strictness`` when given, without touching the saved config."""
    value = getattr(args, "strictness", None)
    if value:
        settings.matching_strictness = normalize_strictness(value)
    return settings


def cmd_preview(args: argparse.Namespace) -> int:
    settings = _apply_strictness_flag(_apply_option_flags(Settings.load(), args), args)
    if not _require_key(settings):
        return 1
    client = _make_client(settings)
    actions, _report = _plan_actions(Path(args.folder), settings, client, _recursive_option(args))
    actions = _apply_match_overrides(actions, args.match, settings, client)
    actions = _apply_match_show_overrides(actions, args.match_show, settings, client)
    if args.json:
        payload = [action.to_dict() for action in actions]
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        print(f"Detected: {_report.mode.label}.")
        _print_plan(actions)
    return 0


def cmd_apply(args: argparse.Namespace) -> int:
    settings = _apply_strictness_flag(_apply_option_flags(Settings.load(), args), args)
    if not _require_key(settings):
        return 1
    root = Path(args.folder)
    client = _make_client(settings)
    actions, _report = _plan_actions(root, settings, client, _recursive_option(args))
    actions = _apply_match_overrides(actions, args.match, settings, client)
    actions = _apply_match_show_overrides(actions, args.match_show, settings, client)
    print(f"Detected: {_report.mode.label}.")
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
    print(
        f"Moved {result.moved} file(s), set {result.icons} icon(s), "
        f"wrote {result.info_pages} info page(s), {result.failed} failed."
    )
    if result.warnings:
        print(f"{len(result.warnings)} warning(s) were recorded in the run log.")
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
        print(f"Metadata:        {provider_label(settings)}")
        print(f"TMDb API key:    {mask_api_key(settings.tmdb_api_key)}")
        print(f"Folder template: {settings.folder_template}")
        print(f"Folder icons:    {'on' if settings.set_folder_icon else 'off'}")
        print(f"Actions:         {settings.actions.enabled_summary()}")
        print(f"Actions preset:  {settings.actions.preset().label}")
        print(f"TMDb language:   {settings.language}")
        print(f"Strictness:      {settings.matching_strictness}")
        print(f"Movie file:      {settings.file_template}")
        print(f"Episode file:    {settings.episode_file_template}")
        print(f"Movies folder:   {settings.movies_folder_name}")
        print(f"TV folder:       {settings.tv_folder_name}")
        print(f"Separate root:   {settings.separate_root or '(scanned folder)'}")
        return 0
    if args.config_command == "set-key":
        key = getpass.getpass("TMDb API key (input hidden): ").strip()
        if not key:
            print("No key entered; nothing was changed.", file=sys.stderr)
            return 1
        settings.tmdb_api_key = key
        path = settings.save()
        print(f"Saved TMDb API key ({mask_api_key(key)}) to {path}")
        if provider_name(settings) != "tmdb":
            print(
                f"The current provider is {provider_label(settings)}; the key is only used "
                "by the TMDb provider. Switch with `cinefold config set-provider tmdb`."
            )
        return 0
    if args.config_command == "set-provider":
        settings.provider = normalize_provider(args.value)
        path = settings.save()
        print(f"Metadata provider set to: {provider_label(settings)}")
        print(f"Saved to {path}")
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
    if args.config_command == "set-strictness":
        settings.matching_strictness = normalize_strictness(args.value)
        path = settings.save()
        print(f"Matching strictness set to: {settings.matching_strictness}")
        print(f"Saved to {path}")
        return 0
    return 1  # pragma: no cover - argparse enforces a valid subcommand


def cmd_refresh_icons(args: argparse.Namespace) -> int:
    folder = Path(args.folder)
    if not folder.is_dir():
        print(f"Folder not found: {folder}", file=sys.stderr)
        return 1
    try:
        result = refresh_icons(folder)
    except CineFoldError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(
        f"Asked Explorer to refresh {result.folders} folder(s) under {folder}. "
        f"Shell refresh: {result.ie4uinit}."
    )
    for warning in result.warnings:
        print(f"Warning: {warning}", file=sys.stderr)
    print("The icon cache itself was not deleted; see README.md for the manual reset.")
    return 0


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
        metavar="FILE=MOVIE_ID",
        help="use a specific movie id for one file (TMDb id or IMDb tt id; repeatable)",
    )
    preview.add_argument(
        "--match-show",
        action="append",
        metavar="GROUP_OR_FILE=SHOW_ID",
        help="use a specific show id for a whole show group (TMDb or IMDb id; repeatable)",
    )
    preview.add_argument(
        "--recursive",
        action="store_true",
        help="include subfolders (default: on for series-looking folders)",
    )
    preview.add_argument(
        "--no-recursive",
        action="store_true",
        help="only scan this folder, never its subfolders",
    )
    preview.add_argument(
        "--strictness",
        choices=MATCHING_STRICTNESS_NAMES,
        help="override the saved matching strictness for this run",
    )
    _add_option_flags(preview)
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
        "--match",
        action="append",
        metavar="FILE=MOVIE_ID",
        help="use a specific movie id for one file (TMDb id or IMDb tt id; repeatable)",
    )
    apply.add_argument(
        "--match-show",
        action="append",
        metavar="GROUP_OR_FILE=SHOW_ID",
        help="use a specific show id for a whole show group (TMDb or IMDb id; repeatable)",
    )
    apply.add_argument(
        "--recursive",
        action="store_true",
        help="include subfolders (default: on for series-looking folders)",
    )
    apply.add_argument(
        "--no-recursive",
        action="store_true",
        help="only scan this folder, never its subfolders",
    )
    apply.add_argument(
        "--strictness",
        choices=MATCHING_STRICTNESS_NAMES,
        help="override the saved matching strictness for this run",
    )
    _add_option_flags(apply)
    apply.set_defaults(func=cmd_apply)

    refresh = subparsers.add_parser(
        "refresh-icons", help="ask Explorer to re-read the folder icons under a folder"
    )
    refresh.add_argument("folder", help="library, show, or movie folder to refresh")
    refresh.set_defaults(func=cmd_refresh_icons)

    undo = subparsers.add_parser("undo", help="revert the last apply run")
    undo.add_argument("--run", dest="run_id", help="run id to undo (default: the last run)")
    undo.add_argument("--list", dest="list_runs", action="store_true", help="list runs")
    undo.set_defaults(func=cmd_undo)

    config = subparsers.add_parser("config", help="view or change settings")
    config_sub = config.add_subparsers(dest="config_command", required=True)
    config_sub.add_parser("show", help="print the current settings")
    provider = config_sub.add_parser("set-provider", help="choose the metadata provider")
    provider.add_argument(
        "value",
        choices=PROVIDER_NAMES,
        help="cinemeta (no key, works where TMDb is blocked) or tmdb (free API key)",
    )
    provider.set_defaults(config_command="set-provider")
    key = config_sub.add_parser("set-key", help="store a TMDb API key (TMDb provider only)")
    key.set_defaults(config_command="set-key")
    template = config_sub.add_parser("set-template", help="change the folder name template")
    template.add_argument("value", help='for example "{director}- {title} {year}"')
    language = config_sub.add_parser("set-language", help="change the TMDb language (TMDb only)")
    language.add_argument("value", help='for example "fa-IR" or "en-US"')
    strictness = config_sub.add_parser(
        "set-strictness", help="how confidently a match must score to be checked"
    )
    strictness.add_argument("value", choices=MATCHING_STRICTNESS_NAMES)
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
        print(f"Metadata provider: {exc}", file=sys.stderr)
        return 1
    except CineFoldError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
