"""The CineFold desktop window (CustomTkinter).

The UI never touches the filesystem by itself: ``Scan`` only reads the folder,
and ``Apply`` asks for confirmation (with the number of moves) before starting
a background run. All long work happens off the UI thread and reports back
through a queue.
"""

from __future__ import annotations

import argparse
import contextlib
import queue
import threading
import tkinter as tk
import webbrowser
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import customtkinter as ctk

from cinefold.appinfo import (
    APP_DESCRIPTION,
    APP_DISPLAY_NAME,
    APP_ISSUES_URL,
    APP_REPOSITORY_URL,
    APP_VERSION,
    TMDB_ATTRIBUTION,
)
from cinefold.core.errors import CineFoldError
from cinefold.core.executor import ApplyResult
from cinefold.core.icons import refresh_icons, repair_icons
from cinefold.core.library import (
    DEFAULT_MAX_DEPTH,
    DEFAULT_MAX_FILES,
    LibraryMode,
    ScanResult,
    detect_library_mode,
)
from cinefold.core.matching import (
    apply_manual_match,
    apply_show_match_to_group,
    lookup_movie_input,
    lookup_tv_input,
    search_candidates,
    search_tv_candidates,
)
from cinefold.core.models import (
    ActionType,
    MatchTier,
    PlannedAction,
    PlanStatus,
    TmdbMovie,
)
from cinefold.core.naming import validate_template
from cinefold.core.options import (
    PRESET_LABELS,
    PRESET_NAMES,
    SWITCH_KEYS,
    SWITCH_LABELS,
    ActionOptions,
    OptionsPreset,
)
from cinefold.core.planner import plan_folder_icons, summarize
from cinefold.core.settings import (
    MATCHING_STRICTNESS_LABELS,
    MATCHING_STRICTNESS_NAMES,
    Settings,
    normalize_strictness,
)
from cinefold.core.shows import ShowGroup, group_actions
from cinefold.core.tmdb import TmdbClient
from cinefold.core.undo import UndoError, UndoResult, last_undoable_run
from cinefold.gui.alternatives import AlternativesDialog
from cinefold.gui.controller import (
    action_key,
    apply_selected,
    can_select,
    default_selection,
    scan_plan_report,
    selected_counts,
    undo_last_run,
)
from cinefold.gui.match_dialog import ChangeMatchDialog
from cinefold.gui.text import display_text

TREE_STYLE = "Preview.Treeview"
CHECKED = "☑"
UNCHECKED = "☐"
LOCKED = "—"

STATUS_TAGS = {
    PlanStatus.READY: "ready",
    PlanStatus.REVIEW: "review",
    PlanStatus.SKIP: "skip",
    PlanStatus.ERROR: "error",
}


def _make_client(settings: Settings) -> TmdbClient:
    """Build the TMDb client; kept separate so it can be swapped in tests."""
    return TmdbClient(settings.tmdb_api_key, language=settings.language)


class SettingsDialog(ctk.CTkToplevel):
    """Edit the API key, templates, and what CineFold is allowed to do."""

    def __init__(
        self,
        master: ctk.CTk,
        settings: Settings,
        on_saved: Callable[[Settings, Path], None],
    ) -> None:
        super().__init__(master)
        self.title(f"{APP_DISPLAY_NAME}: Settings")
        self.geometry("640x1040")
        self.resizable(False, False)
        self.transient(master)
        self._on_saved = on_saved
        self._settings = settings
        self._key_visible = tk.BooleanVar(value=False)
        self._action_vars: dict[str, tk.BooleanVar] = {
            key: tk.BooleanVar(value=getattr(settings.actions, key)) for key in SWITCH_KEYS
        }
        self._preset_var = tk.StringVar(value=settings.actions.preset().label)
        self._strictness_var = tk.StringVar(
            value=MATCHING_STRICTNESS_LABELS[normalize_strictness(settings.matching_strictness)]
        )

        body = ctk.CTkFrame(self)
        body.pack(fill="both", expand=True, padx=18, pady=16)
        body.grid_columnconfigure(1, weight=1)

        ctk.CTkLabel(
            body,
            text="TMDb API key",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).grid(row=0, column=0, sticky="w", pady=(0, 4))
        self._key_entry = ctk.CTkEntry(body, show="•", width=380)
        self._key_entry.grid(row=0, column=1, sticky="ew", padx=(12, 0), pady=(0, 4))
        if settings.tmdb_api_key:
            self._key_entry.insert(0, settings.tmdb_api_key)
        ctk.CTkCheckBox(
            body,
            text="Show key",
            variable=self._key_visible,
            command=self._toggle_key_visibility,
        ).grid(row=1, column=1, sticky="w", padx=(12, 0))
        ctk.CTkLabel(
            body,
            text="Free key: themoviedb.org/settings/api",
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=2, column=1, sticky="w", padx=(12, 0), pady=(0, 14))

        ctk.CTkLabel(
            body,
            text="Folder template",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).grid(row=3, column=0, sticky="w", pady=(0, 4))
        self._template_entry = ctk.CTkEntry(body, width=380)
        self._template_entry.grid(row=3, column=1, sticky="ew", padx=(12, 0), pady=(0, 4))
        self._template_entry.insert(0, settings.folder_template)
        ctk.CTkLabel(
            body,
            text="{director}, {title}, {year}, {original_title}, {tmdb_id}; {title} is required.",
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=4, column=1, sticky="w", padx=(12, 0), pady=(0, 14))

        ctk.CTkLabel(
            body,
            text="TMDb language",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).grid(row=5, column=0, sticky="w", pady=(0, 4))
        self._language_entry = ctk.CTkEntry(body, width=180)
        self._language_entry.grid(row=5, column=1, sticky="w", padx=(12, 0), pady=(0, 14))
        self._language_entry.insert(0, settings.language)

        ctk.CTkLabel(
            body,
            text="Matching strictness",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).grid(row=6, column=0, sticky="w", pady=(0, 4))
        self._strictness_menu = ctk.CTkOptionMenu(
            body,
            values=[MATCHING_STRICTNESS_LABELS[name] for name in MATCHING_STRICTNESS_NAMES],
            variable=self._strictness_var,
            width=300,
        )
        self._strictness_menu.grid(row=6, column=1, sticky="w", padx=(12, 0), pady=(0, 4))
        ctk.CTkLabel(
            body,
            text=(
                "Cautious keeps only very confident matches; Balanced accepts good matches "
                "with a warning; Fast checks more rows and warns about them."
            ),
            wraplength=560,
            justify="left",
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=7, column=0, columnspan=2, sticky="w", pady=(0, 10))

        ctk.CTkLabel(
            body,
            text="Actions",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
        ).grid(row=8, column=0, columnspan=2, sticky="w", pady=(0, 6))
        ctk.CTkLabel(
            body,
            text="Preset",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=13, weight="bold"),
        ).grid(row=9, column=0, sticky="w", pady=(0, 4))
        presets = [PRESET_LABELS[name] for name in PRESET_NAMES]
        presets.append(PRESET_LABELS[OptionsPreset.CUSTOM.value])
        self._preset_menu = ctk.CTkOptionMenu(
            body,
            values=presets,
            variable=self._preset_var,
            width=240,
            command=self._preset_chosen,
        )
        self._preset_menu.grid(row=9, column=1, sticky="w", padx=(12, 0), pady=(0, 6))

        actions_frame = ctk.CTkFrame(body, fg_color="#25272b")
        actions_frame.grid(row=10, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        for index, key in enumerate(SWITCH_KEYS):
            checkbox = ctk.CTkCheckBox(
                actions_frame,
                text=SWITCH_LABELS[key],
                variable=self._action_vars[key],
                command=self._switch_changed,
            )
            checkbox.grid(row=index, column=0, sticky="w", padx=14, pady=4)
        body.grid_rowconfigure(10, weight=1)

        ctk.CTkLabel(
            body,
            text=(
                "A switched-off action is not planned at all, so it never appears in the "
                "preview. With Move off, Rename changes names without moving files."
            ),
            wraplength=560,
            justify="left",
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=11, column=0, columnspan=2, sticky="w", pady=(0, 8))

        ctk.CTkLabel(
            body,
            text="File names and library separation",
            anchor="w",
            font=ctk.CTkFont(family="Segoe UI", size=15, weight="bold"),
        ).grid(row=12, column=0, columnspan=2, sticky="w", pady=(8, 6))

        ctk.CTkLabel(body, text="Movie file template", anchor="w").grid(
            row=13, column=0, sticky="w", pady=(0, 4)
        )
        self._file_template_entry = ctk.CTkEntry(body, width=380)
        self._file_template_entry.grid(row=13, column=1, sticky="ew", padx=(12, 0), pady=(0, 4))
        self._file_template_entry.insert(0, settings.file_template)

        ctk.CTkLabel(body, text="Episode file template", anchor="w").grid(
            row=14, column=0, sticky="w", pady=(0, 4)
        )
        self._episode_template_entry = ctk.CTkEntry(body, width=380)
        self._episode_template_entry.grid(row=14, column=1, sticky="ew", padx=(12, 0), pady=(0, 4))
        self._episode_template_entry.insert(0, settings.episode_file_template)
        ctk.CTkLabel(
            body,
            text=(
                "Tokens collapse when empty: {quality} disappears with its brackets. "
                "{episode} is the raw number, {ep} is zero-padded."
            ),
            wraplength=560,
            justify="left",
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=15, column=0, columnspan=2, sticky="w", pady=(0, 6))

        ctk.CTkLabel(body, text="Movies folder", anchor="w").grid(
            row=16, column=0, sticky="w", pady=(0, 4)
        )
        self._movies_folder_entry = ctk.CTkEntry(body, width=180)
        self._movies_folder_entry.grid(row=16, column=1, sticky="w", padx=(12, 0), pady=(0, 4))
        self._movies_folder_entry.insert(0, settings.movies_folder_name)

        ctk.CTkLabel(body, text="TV Shows folder", anchor="w").grid(
            row=17, column=0, sticky="w", pady=(0, 4)
        )
        self._tv_folder_entry = ctk.CTkEntry(body, width=180)
        self._tv_folder_entry.grid(row=17, column=1, sticky="w", padx=(12, 0), pady=(0, 4))
        self._tv_folder_entry.insert(0, settings.tv_folder_name)

        ctk.CTkLabel(body, text="Separate root (blank = scanned folder)", anchor="w").grid(
            row=18, column=0, sticky="w", pady=(0, 4)
        )
        self._separate_root_entry = ctk.CTkEntry(body, width=380)
        self._separate_root_entry.grid(row=18, column=1, sticky="ew", padx=(12, 0), pady=(0, 4))
        self._separate_root_entry.insert(0, settings.separate_root)

        ctk.CTkLabel(
            body,
            text=f"Saved in {Settings.default_path()}",
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=19, column=0, columnspan=2, sticky="w", pady=(6, 0))

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=18, pady=(0, 16))
        ctk.CTkButton(
            buttons,
            text="Cancel",
            width=110,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.destroy,
        ).pack(side="right")
        ctk.CTkButton(buttons, text="Save", width=110, command=self._save).pack(
            side="right", padx=(0, 10)
        )

        self.after(150, self._focus_key)

    def _focus_key(self) -> None:
        try:
            self.grab_set()
            self._key_entry.focus_set()
        except tk.TclError:
            return

    def _toggle_key_visibility(self) -> None:
        self._key_entry.configure(show="" if self._key_visible.get() else "•")

    def _current_options(self) -> ActionOptions:
        return ActionOptions.from_mapping(
            {key: variable.get() for key, variable in self._action_vars.items()}
        )

    def _set_options(self, options: ActionOptions) -> None:
        for key, variable in self._action_vars.items():
            variable.set(getattr(options, key))
        self._preset_var.set(options.preset().label)

    def _preset_chosen(self, label: str) -> None:
        for name in PRESET_NAMES:
            if PRESET_LABELS[name] == label:
                self._set_options(ActionOptions.for_preset(name))
                return

    def _switch_changed(self) -> None:
        """Keep the preset label honest when a single switch is toggled."""
        self._preset_var.set(self._current_options().preset().label)

    def _save(self) -> None:
        template = self._template_entry.get().strip()
        language = self._language_entry.get().strip() or "en-US"
        try:
            validate_template(template)
        except CineFoldError as exc:
            messagebox.showerror(APP_DISPLAY_NAME, str(exc), parent=self)
            return

        candidate = replace(
            self._settings,
            tmdb_api_key=self._key_entry.get().strip(),
            folder_template=template,
            file_template=self._file_template_entry.get().strip()
            or "{title} ({year}) [{quality}]{ext}",
            episode_file_template=self._episode_template_entry.get().strip()
            or "{show} - S{season}E{episode} - {episode_title} [{quality}]{ext}",
            movies_folder_name=self._movies_folder_entry.get().strip() or "Movies",
            tv_folder_name=self._tv_folder_entry.get().strip() or "TV Shows",
            separate_root=self._separate_root_entry.get().strip(),
            language=language,
            actions=self._current_options(),
            matching_strictness=normalize_strictness(
                {label: name for name, label in MATCHING_STRICTNESS_LABELS.items()}.get(
                    self._strictness_var.get(), "balanced"
                )
            ),
        )
        try:
            path = candidate.save()
        except CineFoldError as exc:
            messagebox.showerror(APP_DISPLAY_NAME, str(exc), parent=self)
            return
        self._on_saved(candidate, path)
        self.destroy()


class AboutDialog(ctk.CTkToplevel):
    """Small About box with attribution and project links."""

    def __init__(self, master: ctk.CTk) -> None:
        super().__init__(master)
        self.title(f"About {APP_DISPLAY_NAME}")
        self.geometry("620x330")
        self.resizable(False, False)
        self.transient(master)
        body = ctk.CTkFrame(self)
        body.pack(fill="both", expand=True, padx=20, pady=18)

        ctk.CTkLabel(
            body,
            text=f"{APP_DISPLAY_NAME} {APP_VERSION}",
            font=ctk.CTkFont(family="Segoe UI", size=22, weight="bold"),
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            body,
            text=APP_DESCRIPTION,
            wraplength=560,
            justify="left",
            anchor="w",
            text_color="#c9d1dc",
        ).pack(fill="x", pady=(8, 12))
        ctk.CTkLabel(
            body,
            text=TMDB_ATTRIBUTION,
            wraplength=560,
            justify="left",
            anchor="w",
            text_color="#9aa4b2",
        ).pack(fill="x", pady=(0, 14))

        links = ctk.CTkFrame(body, fg_color="transparent")
        links.pack(fill="x")
        ctk.CTkButton(
            links,
            text="Project page",
            width=130,
            command=lambda: webbrowser.open(APP_REPOSITORY_URL),
        ).pack(side="left")
        ctk.CTkButton(
            links,
            text="Third-party notices",
            width=150,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=lambda: webbrowser.open(
                f"{APP_REPOSITORY_URL}/blob/main/THIRD_PARTY_NOTICES.md"
            ),
        ).pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            links,
            text="Report an issue",
            width=130,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=lambda: webbrowser.open(APP_ISSUES_URL),
        ).pack(side="left", padx=(10, 0))
        ctk.CTkButton(
            links,
            text="Close",
            width=90,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.destroy,
        ).pack(side="right")

        self.after(150, self._grab)

    def _grab(self) -> None:
        try:
            self.grab_set()
        except tk.TclError:
            return


class CineFoldWindow(ctk.CTk):
    """The main window: pick a folder, review the plan, apply or undo."""

    def __init__(self, initial_folder: str | None = None) -> None:
        super().__init__()
        self.title(f"{APP_DISPLAY_NAME} {APP_VERSION}")
        self.geometry("1240x760")
        self.minsize(980, 620)

        self.settings = Settings()
        self.root_folder: Path | None = None
        self.actions: list[PlannedAction] = []
        self.selected: set[str] = set()
        self.approved: set[str] = set()
        self._rows: dict[str, str] = {}
        self._row_actions: dict[str, PlannedAction] = {}
        self._row_groups: dict[str, str] = {}
        self._group_rows: dict[str, list[str]] = {}
        self._group_headers: dict[str, str] = {}
        self._groups: dict[str, ShowGroup] = {}
        self._events: queue.Queue[tuple] = queue.Queue()
        self._cancel_event = threading.Event()
        self._scanning = False
        self._warnings_only = False
        self._applying = False
        self._undoing = False
        self._undo_available = False

        self._fonts = {
            "body": ctk.CTkFont(family="Segoe UI", size=13),
            "small": ctk.CTkFont(family="Segoe UI", size=11),
            "heading": ctk.CTkFont(family="Segoe UI", size=18, weight="bold"),
            "title": ctk.CTkFont(family="Segoe UI", size=24, weight="bold"),
        }
        self._build_layout()
        self._load_settings()
        self._refresh_undo_state()
        if initial_folder:
            self.folder_var.set(initial_folder)
            self.after(200, self.scan_button.focus_set)
        self.protocol("WM_DELETE_WINDOW", self._on_close)

    # -- layout -------------------------------------------------------------

    def _build_layout(self) -> None:
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(4, weight=1)

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=18, pady=(14, 4))
        header.grid_columnconfigure(0, weight=1)
        ctk.CTkLabel(header, text=APP_DISPLAY_NAME, font=self._fonts["title"], anchor="w").grid(
            row=0, column=0, sticky="w"
        )
        ctk.CTkLabel(
            header,
            text="Organize movies and TV shows into clean folders using TMDb metadata",
            font=self._fonts["small"],
            text_color="#9aa4b2",
            anchor="w",
        ).grid(row=1, column=0, sticky="w")
        ctk.CTkButton(
            header,
            text="Settings",
            width=100,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.open_settings,
        ).grid(row=0, column=1, rowspan=2, padx=(10, 0))
        ctk.CTkButton(
            header,
            text="About",
            width=90,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.open_about,
        ).grid(row=0, column=2, rowspan=2, padx=(10, 0))

        picker = ctk.CTkFrame(self)
        picker.grid(row=1, column=0, sticky="ew", padx=18, pady=(8, 0))
        picker.grid_columnconfigure(1, weight=1)
        ctk.CTkLabel(picker, text="Folder", font=self._fonts["body"]).grid(
            row=0, column=0, padx=(14, 8), pady=12
        )
        self.folder_var = tk.StringVar(value="")
        self.folder_entry = ctk.CTkEntry(
            picker,
            textvariable=self.folder_var,
            placeholder_text="Choose a library, a show folder, a season folder, or loose files",
        )
        self.folder_entry.grid(row=0, column=1, sticky="ew", pady=12)
        self.browse_button = ctk.CTkButton(
            picker,
            text="Browse…",
            width=100,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.browse,
        )
        self.browse_button.grid(row=0, column=2, padx=(8, 4), pady=12)
        self.scan_button = ctk.CTkButton(picker, text="Scan", width=110, command=self.start_scan)
        self.scan_button.grid(row=0, column=3, padx=(0, 14), pady=12)

        self.recursive_var = tk.BooleanVar(value=True)
        self.recursive_box = ctk.CTkCheckBox(
            picker,
            text=(
                f"Include subfolders (up to {DEFAULT_MAX_DEPTH} levels, {DEFAULT_MAX_FILES} files)"
            ),
            variable=self.recursive_var,
            font=self._fonts["small"],
        )
        self.recursive_box.grid(row=1, column=1, sticky="w", pady=(0, 10))
        self.mode_label = ctk.CTkLabel(
            picker,
            text="Detected layout: not scanned yet",
            font=self._fonts["small"],
            text_color="#9aa4b2",
            anchor="w",
        )
        self.mode_label.grid(row=1, column=2, columnspan=2, sticky="w", pady=(0, 10))
        progress_row = ctk.CTkFrame(self, fg_color="transparent")
        progress_row.grid(row=2, column=0, sticky="ew", padx=18, pady=(10, 0))
        progress_row.grid_columnconfigure(1, weight=1)
        self.cancel_button = ctk.CTkButton(
            progress_row,
            text="Cancel",
            width=90,
            fg_color="#8a3a3a",
            hover_color="#a24646",
            state="disabled",
            command=self.cancel_scan,
        )
        self.cancel_button.grid(row=0, column=0, padx=(0, 10))
        self.progress = ctk.CTkProgressBar(progress_row)
        self.progress.grid(row=0, column=1, sticky="ew")
        self.progress.set(0)
        self.status_label = ctk.CTkLabel(
            progress_row,
            text="Choose a folder, then press Scan. A scan never changes any file.",
            font=self._fonts["small"],
            text_color="#9aa4b2",
            anchor="w",
        )
        self.status_label.grid(row=1, column=0, columnspan=2, sticky="w", pady=(4, 0))

        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.grid(row=3, column=0, sticky="ew", padx=18, pady=(12, 4))
        self.select_ready_button = ctk.CTkButton(
            toolbar,
            text="Select all ready",
            width=130,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.select_all_ready,
        )
        self.select_ready_button.pack(side="left")
        self.clear_button = ctk.CTkButton(
            toolbar,
            text="Clear selection",
            width=120,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.clear_selection,
        )
        self.clear_button.pack(side="left", padx=(8, 0))
        self.match_button = ctk.CTkButton(
            toolbar,
            text="Change match…",
            width=130,
            fg_color="#3a3d42",
            hover_color="#484c53",
            state="disabled",
            command=self.change_match,
        )
        self.match_button.pack(side="left", padx=(8, 0))
        self.alternatives_button = ctk.CTkButton(
            toolbar,
            text="Alternatives (0)",
            width=130,
            fg_color="#3a3d42",
            hover_color="#484c53",
            state="disabled",
            command=self.show_alternatives,
        )
        self.alternatives_button.pack(side="left", padx=(8, 0))
        self.warnings_button = ctk.CTkButton(
            toolbar,
            text="Warnings (0)",
            width=120,
            fg_color="#3a3d42",
            hover_color="#484c53",
            state="disabled",
            command=self.toggle_warnings_filter,
        )
        self.warnings_button.pack(side="left", padx=(8, 0))
        self.selection_label = ctk.CTkLabel(
            toolbar, text="Nothing selected", font=self._fonts["body"], anchor="w"
        )
        self.selection_label.pack(side="left", padx=(14, 0))

        table_frame = ctk.CTkFrame(self, fg_color="#1d1e20")
        table_frame.grid(row=4, column=0, sticky="nsew", padx=18, pady=(0, 8))
        table_frame.grid_rowconfigure(0, weight=1)
        table_frame.grid_columnconfigure(0, weight=1)
        self._configure_tree_style()
        columns = ("check", "type", "status", "file", "folder", "note")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", style=TREE_STYLE)
        headings = {
            "check": "Use",
            "type": "Type",
            "status": "Status",
            "file": "File",
            "folder": "New folder",
            "note": "Note",
        }
        widths = {"check": 48, "type": 70, "status": 86, "file": 300, "folder": 380, "note": 320}
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column,
                width=widths[column],
                minwidth=40,
                stretch=column in {"file", "folder", "note"},
                anchor="w",
            )
        self.tree.tag_configure("ready", foreground="#d7f0d0")
        self.tree.tag_configure("review", background="#4a3616", foreground="#ffd48a")
        self.tree.tag_configure("skip", foreground="#8b8f96")
        self.tree.tag_configure("error", foreground="#ff9b9b")
        self.tree.tag_configure("group", background="#2b2d31", foreground="#dfe3e8")
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(2, 0), pady=2)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns", pady=2)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=5, column=0, sticky="ew", padx=18, pady=(0, 14))
        self.apply_button = ctk.CTkButton(
            footer,
            text="Apply selected (0)",
            width=190,
            state="disabled",
            command=self.confirm_apply,
        )
        self.apply_button.pack(side="left")
        self.undo_button = ctk.CTkButton(
            footer,
            text="Undo last run…",
            width=140,
            fg_color="#3a3d42",
            hover_color="#484c53",
            state="disabled",
            command=self.confirm_undo,
        )
        self.undo_button.pack(side="left", padx=(10, 0))
        self.refresh_icons_button = ctk.CTkButton(
            footer,
            text="Refresh icons",
            width=120,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.refresh_folder_icons,
        )
        self.refresh_icons_button.pack(side="left", padx=(10, 0))
        self.repair_icons_button = ctk.CTkButton(
            footer,
            text="Repair icons…",
            width=125,
            fg_color="#3a3d42",
            hover_color="#484c53",
            command=self.repair_folder_icons,
        )
        self.repair_icons_button.pack(side="left", padx=(10, 0))
        self.footer_label = ctk.CTkLabel(
            footer,
            text="Review rows are never applied unless you tick them.",
            font=self._fonts["small"],
            text_color="#9aa4b2",
            anchor="w",
        )
        self.footer_label.pack(side="left", padx=(14, 0))

    def _configure_tree_style(self) -> None:
        style = ttk.Style(self)
        with contextlib.suppress(tk.TclError):
            style.theme_use("clam")
        style.configure(
            TREE_STYLE,
            background="#1d1e20",
            fieldbackground="#1d1e20",
            foreground="#e7e9ec",
            borderwidth=0,
            rowheight=28,
            font=("Segoe UI", 10),
        )
        style.configure(
            f"{TREE_STYLE}.Heading",
            background="#2b2d31",
            foreground="#dfe3e8",
            relief="flat",
            font=("Segoe UI", 10, "bold"),
            padding=(8, 6),
        )
        style.map(
            TREE_STYLE,
            background=[("selected", "#2f5d8a")],
            foreground=[("selected", "#ffffff")],
        )
        style.map(f"{TREE_STYLE}.Heading", background=[("active", "#34373c")])

    # -- settings -----------------------------------------------------------

    def _load_settings(self) -> None:
        try:
            self.settings = Settings.load()
        except CineFoldError as exc:
            self.settings = Settings()
            self._set_status(f"Settings could not be read: {exc}", error=True)

    def open_settings(self) -> None:
        if self._busy:
            return
        dialog = SettingsDialog(self, self.settings, self._settings_saved)
        dialog.after(200, dialog.focus_set)

    def _settings_saved(self, settings: Settings, path: Path) -> None:
        self.settings = settings
        self._set_status(f"Settings saved to {path}. Press Scan to preview.")

    def open_about(self) -> None:
        dialog = AboutDialog(self)
        dialog.after(200, dialog.focus_set)

    # -- scanning -----------------------------------------------------------

    def browse(self) -> None:
        chosen = filedialog.askdirectory(
            parent=self, title="Choose a library, show, season, or movie folder", mustexist=True
        )
        if chosen:
            self.folder_var.set(chosen)
            self._update_detected_mode(Path(chosen))

    def _update_detected_mode(self, folder: Path) -> None:
        """Show the detected layout and choose the safe recursion default."""
        try:
            mode = detect_library_mode(folder)
        except CineFoldError:
            self.mode_label.configure(text="Detected layout: unreadable folder")
            return
        self.mode_label.configure(text=f"Detected layout: {mode.label}")
        self.recursive_var.set(mode is not LibraryMode.FLAT)

    def start_scan(self) -> None:
        if self._busy:
            return
        folder_text = self.folder_var.get().strip().strip('"')
        if not folder_text:
            messagebox.showinfo(
                APP_DISPLAY_NAME, "Choose the folder with your movie files first.", parent=self
            )
            return
        root = Path(folder_text)
        if not root.is_dir():
            messagebox.showerror(APP_DISPLAY_NAME, f"Folder not found:\n{root}", parent=self)
            return
        self._load_settings()
        if not self.settings.tmdb_api_key:
            messagebox.showinfo(
                APP_DISPLAY_NAME,
                f"{APP_DISPLAY_NAME} needs a free TMDb API key.\n"
                "Add one in Settings, then press Scan again.",
                parent=self,
            )
            self.open_settings()
            return

        self._update_detected_mode(root)
        self.root_folder = root
        self.actions = []
        self.selected.clear()
        self.approved.clear()
        self._clear_table()
        self._cancel_event.clear()
        self._scanning = True
        self._set_status("Scanning and looking up TMDb… No file is changed.")
        self.progress.configure(mode="determinate")
        self.progress.set(0)
        self._update_controls()
        settings = self.settings
        recursive = bool(self.recursive_var.get())
        thread = threading.Thread(
            target=self._scan_worker,
            args=(root, settings, _make_client(settings), self._cancel_event, recursive),
            daemon=True,
        )
        thread.start()
        self.after(80, self._poll_events)

    def _scan_worker(
        self,
        root: Path,
        settings: Settings,
        client: TmdbClient,
        cancel: threading.Event,
        recursive: bool,
    ) -> None:
        try:
            actions, report = scan_plan_report(
                root,
                settings,
                client,
                recursive=recursive,
                on_progress=lambda progress: self._events.put(("progress", progress)),
                cancelled=cancel.is_set,
            )
        except CineFoldError as exc:
            self._events.put(("scan_error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - never lose a UI thread silently
            self._events.put(("scan_error", f"Unexpected error: {exc}"))
        else:
            self._events.put(("scan_done", (actions, report)))

    def cancel_scan(self) -> None:
        if not self._scanning:
            return
        self._cancel_event.set()
        self.cancel_button.configure(state="disabled")
        self._set_status("Cancelling… the current TMDb lookup will finish first.")

    def _handle_scan_done(self, actions: list[PlannedAction], report: ScanResult) -> None:
        self._scanning = False
        self.mode_label.configure(text=f"Detected layout: {report.mode.label}")
        self.recursive_var.set(report.recursive)
        if report.warnings:
            messagebox.showwarning(
                f"{APP_DISPLAY_NAME}: scan limits", "\n".join(report.warnings), parent=self
            )
        self.progress.stop()
        self.progress.configure(mode="determinate")
        if self._cancel_event.is_set():
            self.progress.set(0)
            self.actions = []
            self.selected.clear()
            self.approved.clear()
            self._clear_table()
            self._set_status("Scan cancelled. Nothing was changed.")
            self._update_controls()
            return
        self.actions = actions
        self.selected = default_selection(actions)
        self.approved.clear()
        self._fill_table()
        self.progress.set(1 if actions else 0)
        if not actions:
            self._set_status("No video files were found in that folder.")
        else:
            counts = summarize(actions)
            self._set_status(
                f"{len(actions)} video file(s): {counts['ready']} ready, "
                f"{counts['review']} need review, {counts['skip']} skipped, "
                f"{counts['error']} error(s). Nothing has been moved yet."
            )
        self._update_controls()

    # -- table --------------------------------------------------------------

    def _clear_table(self) -> None:
        for item in self.tree.get_children():
            self.tree.delete(item)
        self._rows.clear()
        self._row_actions.clear()
        self._row_groups.clear()
        self._group_rows.clear()
        self._group_headers.clear()
        self._groups.clear()

    def _fill_table(self) -> None:
        """Show the plan, with one header row per show group of episodes."""
        self._clear_table()
        groups = group_actions(self.actions)
        for group in groups:
            self._groups[group.key] = group
        placed: set[str] = set()
        for action in self.actions:
            if self._warnings_only and not action.warnings:
                continue
            key = action_key(action)
            group_key = action.identity if action.identity in self._groups else ""
            if group_key and group_key not in placed:
                self._insert_group_header(self._groups[group_key])
                placed.add(group_key)
            item = self.tree.insert(
                "",
                "end",
                values=self._row_values(action),
                tags=(STATUS_TAGS.get(action.status, "skip"),),
            )
            self._rows[key] = item
            self._row_actions[item] = action
            if group_key:
                self._row_groups[key] = group_key
                self._group_rows.setdefault(group_key, []).append(key)
        self._refresh_group_headers()
        self._update_selection_label()
        warning_count = self._warning_count()
        self.warnings_button.configure(
            text=f"Warnings ({warning_count})",
            state="normal" if warning_count else "disabled",
        )
        if self._warnings_only:
            self.warnings_button.configure(fg_color="#2f5d8a", hover_color="#3a6f9e")
        else:
            self.warnings_button.configure(fg_color="#3a3d42", hover_color="#484c53")

    def _warning_count(self) -> int:
        return sum(1 for action in self.actions if action.warnings)

    def toggle_warnings_filter(self) -> None:
        """Show only rows that carry a match warning, or show the whole plan."""
        if self._busy:
            return
        self._warnings_only = not self._warnings_only
        self._fill_table()
        if self._warnings_only:
            self._set_status(
                f"Showing only the {self._warning_count()} row(s) with a match warning. "
                "Press Warnings again to show every row."
            )
        else:
            self._set_status("Showing every planned row again.")

    def _insert_group_header(self, group: ShowGroup) -> str:
        """Insert the show header row that anchors a group of episodes."""
        folder = group.show_folder
        item = self.tree.insert(
            "",
            "end",
            values=(
                self._group_check_mark(group),
                "Show",
                "",
                f"{group.label}  ·  {group.episode_count} episode(s)",
                display_text(folder.name if folder is not None else "—", 70),
                "Change match re-plans every episode in this show.",
            ),
            tags=("group",),
        )
        self._group_headers[item] = group.key
        return item

    def _group_check_mark(self, group: ShowGroup) -> str:
        selectable = [action for action in group.actions if can_select(action)]
        if not selectable:
            return LOCKED
        keys = {action_key(action) for action in selectable}
        if keys and keys.issubset(self.selected):
            return CHECKED
        return UNCHECKED

    def _refresh_group_headers(self) -> None:
        for item, group_key in self._group_headers.items():
            group = self._groups.get(group_key)
            if group is None:
                continue
            self.tree.set(item, "check", self._group_check_mark(group))

    def _check_mark(self, action: PlannedAction) -> str:
        if not can_select(action):
            return LOCKED
        return CHECKED if action_key(action) in self.selected else UNCHECKED

    def _row_values(self, action: PlannedAction) -> tuple[str, str, str, str, str, str]:
        key = action_key(action)
        check = self._check_mark(action)
        note = action.reason
        if action.tier is MatchTier.MEDIUM:
            note = f"⚠ {note}" if note else "⚠ Check this match before applying."
        if action.status == PlanStatus.REVIEW and key in self.approved:
            note = f"{note} Approved when you apply."
        if action.action_type is not ActionType.MOVE:
            type_label = action.action_type.label
        else:
            media_kind = getattr(action.media, "kind", None) or getattr(
                action.media.parsed, "media_kind", None
            )
            type_label = (
                "Episode"
                if str(media_kind).lower().endswith("episode") or str(media_kind) == "episode"
                else "Movie"
            )
        folder_text = action.folder_name or "—"
        if action.show_folder is not None and action.action_type is ActionType.MOVE:
            folder_text = f"{action.show_folder.name}/{folder_text}"
        return (
            check,
            type_label,
            action.status.value.upper(),
            display_text(action.source.name, 80),
            display_text(folder_text, 70),
            display_text(note, 120),
        )

    def _refresh_row(self, action: PlannedAction) -> None:
        item = self._rows.get(action_key(action))
        if item is None:
            return
        self.tree.item(
            item,
            values=self._row_values(action),
            tags=(STATUS_TAGS.get(action.status, "skip"),),
        )

    def _toggle_row(self, action: PlannedAction) -> None:
        key = action_key(action)
        if key in self.selected:
            self.selected.discard(key)
            self.approved.discard(key)
        elif can_select(action):
            self.selected.add(key)
            if action.status == PlanStatus.REVIEW:
                self.approved.add(key)
        self._refresh_row(action)
        self._refresh_group_headers()
        self._update_selection_label()

    def _toggle_group(self, group_key: str) -> None:
        """Select or clear every selectable episode of one show group."""
        group = self._groups.get(group_key)
        if group is None:
            return
        selectable = [action for action in group.actions if can_select(action)]
        if not selectable:
            return
        keys = [action_key(action) for action in selectable]
        selecting = not all(key in self.selected for key in keys)
        for action, key in zip(selectable, keys, strict=True):
            if selecting:
                self.selected.add(key)
                if action.status == PlanStatus.REVIEW:
                    self.approved.add(key)
            else:
                self.selected.discard(key)
                self.approved.discard(key)
            self._refresh_row(action)
        self._refresh_group_headers()
        self._update_selection_label()

    def _on_tree_click(self, event: tk.Event) -> str | None:
        if self._busy:
            return None
        if self.tree.identify("region", event.x, event.y) != "cell":
            return None
        item = self.tree.identify_row(event.y)
        group_key = self._group_headers.get(item)
        if group_key is not None:
            self.tree.focus(item)
            self._toggle_group(group_key)
            return "break"
        if self.tree.identify_column(event.x) != "#1":
            return None
        action = self._row_actions.get(item)
        if action is None:
            return None
        self._toggle_row(action)
        return "break"

    def _on_tree_space(self, _event: tk.Event) -> str:
        item = self.tree.focus()
        if self._busy:
            return "break"
        group_key = self._group_headers.get(item)
        if group_key is not None:
            self._toggle_group(group_key)
            return "break"
        action = self._row_actions.get(item)
        if action is not None:
            self._toggle_row(action)
        return "break"

    def _on_tree_select(self, _event: tk.Event) -> None:
        self._update_controls()

    def _focused_action(self) -> PlannedAction | None:
        return self._row_actions.get(self.tree.focus())

    def _focused_group(self) -> ShowGroup | None:
        group_key = self._group_headers.get(self.tree.focus())
        if group_key is None:
            return None
        return self._groups.get(group_key)

    def _group_for_action(self, action: PlannedAction) -> ShowGroup | None:
        """Return the show group an episode row belongs to, if any."""
        if action.identity:
            group = self._groups.get(action.identity)
            if group is not None:
                return group
        if action.show_label:
            for group in self._groups.values():
                if group.label == action.show_label:
                    return group
        return None

    def _focused_candidates(self) -> tuple[list[dict], str]:
        """Return the candidates for the focused group or row and its mode."""
        group = self._focused_group()
        action = self._focused_action()
        if group is None and action is not None:
            group = self._group_for_action(action)
        if group is not None:
            for item in group.actions:
                if item.candidates:
                    return list(item.candidates), "tv"
            return [], "tv"
        if action is not None and action.candidates:
            return list(action.candidates), "movie"
        return [], "movie"

    def _candidate_movie(self, candidate: dict) -> TmdbMovie | None:
        """Build a TMDb record from one stored alternatives entry."""
        try:
            tmdb_id = int(candidate.get("tmdb_id") or 0)
        except (TypeError, ValueError):
            return None
        title = str(candidate.get("title") or "").strip()
        if tmdb_id <= 0 or not title:
            return None
        return TmdbMovie(
            tmdb_id=tmdb_id,
            title=title,
            original_title=None,
            year=candidate.get("year"),
            poster_path=candidate.get("poster_path"),
            countries=tuple(candidate.get("countries") or ()),
        )

    def show_alternatives(self) -> None:
        """Open the one-click picker for the focused row or show group."""
        if self._busy:
            return
        group = self._focused_group()
        action = self._focused_action()
        if group is None and action is not None:
            group = self._group_for_action(action)
        candidates, mode = self._focused_candidates()
        if not candidates:
            messagebox.showinfo(
                APP_DISPLAY_NAME,
                "This row has no stored alternatives yet. Run a scan first; the planner "
                "keeps the top TMDb candidates for every row it matched.",
                parent=self,
            )
            return
        if group is not None:
            label = f"{group.label} ({group.episode_count} episode(s))"
        elif action is not None:
            label = action.source.name
        else:
            messagebox.showinfo(
                APP_DISPLAY_NAME, "Select a row or a show header first.", parent=self
            )
            return

        def choose(candidate: dict) -> None:
            movie = self._candidate_movie(candidate)
            if movie is None:
                messagebox.showerror(
                    APP_DISPLAY_NAME, "That alternative is missing its TMDb id.", parent=self
                )
                return
            if group is not None:
                self._manual_show_chosen(group.key, movie)
            elif action is not None:
                self._manual_match_chosen(action, movie, candidate.get("director"))

        dialog = AlternativesDialog(
            self,
            candidates=candidates,
            title=label,
            mode=mode,
            on_choose=choose,
        )
        dialog.after(200, dialog.focus_set)

    def _can_change_match(self) -> bool:
        if self._focused_group() is not None:
            return True
        action = self._focused_action()
        return action is not None and action.status in (
            PlanStatus.READY,
            PlanStatus.REVIEW,
            PlanStatus.ERROR,
        )

    def change_match(self) -> None:
        """Open the TMDb picker for the focused show group or row."""
        if self._busy:
            return
        group = self._focused_group()
        if group is None:
            action = self._focused_action()
            if action is None or action.status not in (
                PlanStatus.READY,
                PlanStatus.REVIEW,
                PlanStatus.ERROR,
            ):
                messagebox.showinfo(
                    APP_DISPLAY_NAME,
                    "Select a show header or a row first. Any READY, REVIEW, or ERROR "
                    "row can be matched by hand.",
                    parent=self,
                )
                return
            group = self._group_for_action(action)
            if group is None:
                client = _make_client(self.settings)
                dialog = ChangeMatchDialog(
                    self,
                    source_name=action.source.name,
                    title=action.media.parsed.title,
                    year=action.media.parsed.year,
                    on_choose=lambda movie, director: self._manual_match_chosen(
                        action, movie, director
                    ),
                    search=lambda title, year: search_candidates(client, title, year),
                    lookup=lambda text: lookup_movie_input(client, text),
                )
                dialog.after(200, dialog.focus_set)
                return
        self._open_show_dialog(group)

    def _open_show_dialog(self, group: ShowGroup) -> None:
        """Search TMDb TV for the show behind a whole group of episodes."""
        client = _make_client(self.settings)
        identity = group.identity
        dialog = ChangeMatchDialog(
            self,
            source_name=f"{group.label} ({group.episode_count} episode(s))",
            title=identity.title,
            year=identity.year,
            on_choose=lambda show, _director: self._manual_show_chosen(group.key, show),
            search=lambda title, year: search_tv_candidates(client, title, year),
            lookup=lambda text: lookup_tv_input(client, text),
            mode="tv",
        )
        dialog.after(200, dialog.focus_set)

    def _manual_show_chosen(self, group_key: str, show: TmdbMovie) -> None:
        """Re-plan every episode of a group around the hand-picked show."""
        group = self._groups.get(group_key)
        if group is None:
            return
        updated = apply_show_match_to_group(
            group.actions, self.settings, _make_client(self.settings), show
        )
        replacements = {action_key(action): action for action in updated}
        for index, existing in enumerate(self.actions):
            replacement = replacements.get(action_key(existing))
            if replacement is not None:
                self.actions[index] = replacement
                self.selected.discard(action_key(existing))
                self.approved.discard(action_key(existing))
        # Icons follow the show poster, so rebuild them for the new match.
        moves = [action for action in self.actions if action.action_type is ActionType.MOVE]
        icons = plan_folder_icons(moves, self.settings)
        self.actions = [
            action for action in self.actions if action.action_type is not ActionType.SET_ICON
        ] + icons
        self.selected &= {action_key(action) for action in self.actions}
        self._fill_table()
        self._set_status(
            f"{len(updated)} episode(s) of {display_text(group.label, 60)} now match "
            f"{display_text(str(getattr(show, 'title', '')), 60)}. "
            "The rows are unchecked; tick them to apply."
        )

    def _manual_match_chosen(
        self, action: PlannedAction, movie: TmdbMovie, director: str | None
    ) -> None:
        """Replace one row with a hand-matched plan; leave it unchecked."""
        updated = apply_manual_match(action, self.settings, movie, director)
        key = action_key(action)
        for index, existing in enumerate(self.actions):
            if action_key(existing) == key:
                self.actions[index] = updated
                break
        self.selected.discard(key)
        self.approved.discard(key)
        item = self._rows.get(key)
        if item is not None:
            self._row_actions[item] = updated
            self.tree.focus(item)
        self._refresh_row(updated)
        self._update_selection_label()
        if updated.status == PlanStatus.ERROR:
            self._set_status(updated.reason, error=True)
        elif updated.status == PlanStatus.SKIP:
            self._set_status(updated.reason)
        else:
            self._set_status(
                f"{display_text(updated.source.name, 60)} now matches "
                f"{display_text(updated.folder_name, 60)}. "
                "The row is unchecked; tick it to apply."
            )

    def _on_tree_double_click(self, event: tk.Event) -> str | None:
        if self.tree.identify_column(event.x) == "#1":
            return None
        item = self.tree.identify_row(event.y)
        action = self._row_actions.get(item)
        if action is not None:
            self._show_details(action)
        return None

    def _show_details(self, action: PlannedAction) -> None:
        match = action.match or action.show_match
        lines = [
            f"Action: {action.action_type.label}",
            f"File: {action.source.name}",
            f"Show: {action.show_label or '—'}",
            f"Parsed title: {action.media.parsed.title}",
            f"Parsed year: {action.media.parsed.year or '—'}",
            f"Parse confidence: {action.media.parsed.confidence:.2f}",
        ]
        if action.action_type is ActionType.SET_ICON:
            lines.append(f"Folder: {action.source}")
        if match is not None:
            lines += [
                "",
                f"TMDb: {match.movie.title} ({match.movie.year or '—'})",
                f"TMDb id: {match.movie.tmdb_id}",
                f"Director: {match.director or '—'}",
                f"Match score: {match.score:.2f}",
            ]
        if action.candidates:
            lines += ["", "TMDb candidates:"]
            for candidate in action.candidates:
                title = candidate.get("title", "?")
                year = candidate.get("year") or "—"
                countries = ", ".join(candidate.get("countries") or []) or "—"
                seasons = candidate.get("seasons")
                seasons_text = f", {seasons} season(s)" if seasons is not None else ""
                lines.append(
                    f"  · {title} ({year}) — {countries}{seasons_text} "
                    f"[id {candidate.get('tmdb_id')}]"
                )
        lines += ["", f"New folder: {action.folder_name or '—'}", f"Note: {action.reason or '—'}"]
        messagebox.showinfo(f"{APP_DISPLAY_NAME}: details", "\n".join(lines), parent=self)

    def select_all_ready(self) -> None:
        if self._busy:
            return
        for action in self.actions:
            if action.status == PlanStatus.READY:
                self.selected.add(action_key(action))
        self._refresh_all_rows()
        self._update_selection_label()

    def clear_selection(self) -> None:
        if self._busy:
            return
        self.selected.clear()
        self.approved.clear()
        self._refresh_all_rows()
        self._update_selection_label()

    def _refresh_all_rows(self) -> None:
        for action in self.actions:
            self._refresh_row(action)

    def _update_selection_label(self) -> None:
        total, reviewed = selected_counts(self.actions, self.selected)
        if total == 0:
            text = "Nothing selected"
        elif reviewed:
            text = f"{total} selected ({reviewed} flagged row(s) approved for this run)"
        else:
            text = f"{total} selected"
        self.selection_label.configure(text=text)
        self.apply_button.configure(text=f"Apply selected ({total})")
        self._update_controls()

    # -- apply / undo -------------------------------------------------------

    def confirm_apply(self) -> None:
        if self._busy or self.root_folder is None:
            return
        total, reviewed = selected_counts(self.actions, self.selected)
        if total == 0:
            messagebox.showinfo(
                APP_DISPLAY_NAME,
                "Select at least one row first. Rows flagged for review must be "
                "ticked (and are then approved by you) before they can be applied.",
                parent=self,
            )
            return
        moves, icons, renames, subtitles = self._selected_kinds()
        warned = sum(
            1
            for action in self.actions
            if action_key(action) in self.selected
            and action.status in (PlanStatus.READY, PlanStatus.REVIEW)
            and action.warnings
        )
        summary = []
        if moves:
            move_text = f"move {moves} file(s)"
            if subtitles:
                move_text += f" with {subtitles} subtitle(s)"
            summary.append(move_text)
        if icons:
            summary.append(f"set {icons} folder icon(s)")
        if renames:
            summary.append(f"rename {renames} folder(s)")
        lines = [f"Apply: {', '.join(summary) or 'nothing'} under:", str(self.root_folder), ""]
        if reviewed:
            lines += [
                f"{reviewed} flagged match(es) will be approved and applied "
                "because you ticked them.",
                "",
            ]
        if warned:
            lines += [
                f"{warned} checked item(s) carry a match warning (see the note column).",
                "",
            ]
        if icons:
            lines += ["Existing icons and desktop.ini files are never overwritten.", ""]
        lines.append("Existing folders and files are never overwritten. You can undo this run.")
        if not messagebox.askyesno(
            f"{APP_DISPLAY_NAME}: confirm", "\n".join(lines), icon="warning", parent=self
        ):
            return

        actions = list(self.actions)
        selected = set(self.selected)
        approved = set(self.approved)
        root = self.root_folder
        settings = self.settings
        self._applying = True
        self._set_status("Moving files…")
        self.progress.configure(mode="indeterminate")
        self.progress.start()
        self._update_controls()
        thread = threading.Thread(
            target=self._apply_worker,
            args=(actions, selected, approved, root, settings),
            daemon=True,
        )
        thread.start()
        self.after(80, self._poll_events)

    def _selected_kinds(self) -> tuple[int, int, int, int]:
        """Count selected rows by action type, plus the subtitles that travel."""
        moves = icons = renames = subtitles = 0
        for action in self.actions:
            if action_key(action) not in self.selected:
                continue
            if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
                continue
            if action.action_type is ActionType.SET_ICON:
                icons += 1
            elif action.action_type is ActionType.RENAME_FOLDER:
                renames += 1
            else:
                moves += 1
                subtitles += len(action.sidecars)
        return moves, icons, renames, subtitles

    def _apply_worker(
        self,
        actions: list[PlannedAction],
        selected: set[str],
        approved: set[str],
        root: Path,
        settings: Settings,
    ) -> None:
        try:
            from cinefold.core.icons import make_icon_setter

            icon_setter = make_icon_setter() if settings.set_folder_icon else None
            result = apply_selected(
                actions,
                selected,
                approved,
                root=root,
                settings=settings,
                icon_setter=icon_setter,
            )
        except CineFoldError as exc:
            self._events.put(("apply_error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - surface unexpected failures
            self._events.put(("apply_error", f"Unexpected error: {exc}"))
        else:
            self._events.put(("apply_done", result))

    def _handle_apply_done(self, result: ApplyResult) -> None:
        self._applying = False
        self.progress.stop()
        self.progress.configure(mode="determinate")
        moved = result.moved
        failed = result.failed
        outcomes = result.outcomes

        remaining: list[PlannedAction] = []
        applied_keys: set[str] = set()
        for outcome in outcomes:
            key = action_key(outcome.action)
            if outcome.status in ("moved", "iconed", "renamed"):
                applied_keys.add(key)
            elif outcome.status == "skipped":
                outcome.action.status = PlanStatus.SKIP
                outcome.action.reason = outcome.message or "The action was skipped."
                remaining.append(outcome.action)
                applied_keys.add(key)
            else:
                outcome.action.status = PlanStatus.ERROR
                outcome.action.reason = outcome.message or "The action failed."
                remaining.append(outcome.action)
                applied_keys.add(key)
        for action in self.actions:
            key = action_key(action)
            if key in applied_keys:
                continue
            remaining.append(action)
        self.actions = remaining
        self.selected = default_selection(self.actions)
        self.approved.clear()
        self._fill_table()

        icons = result.icons
        warning_count = len(result.warnings)
        self._set_status(
            f"Moved {moved} file(s), set {icons} icon(s), {failed} failed, "
            f"{warning_count} warning(s)."
        )
        self._refresh_undo_state()
        self._update_controls()
        text = f"Moved {moved} file(s), set {icons} folder icon(s)."
        if failed:
            text += f"\n{failed} failed; see the note column for the reason."
        if warning_count:
            text += (
                f"\n{warning_count} warning(s) were recorded in the run log "
                "(icon diagnostics included)."
            )
        if moved:
            text += "\n\nYou can undo this run with the Undo button."
        messagebox.showinfo(f"{APP_DISPLAY_NAME}: done", text, parent=self)

    def confirm_undo(self) -> None:
        if self._busy:
            return
        if not messagebox.askyesno(
            f"{APP_DISPLAY_NAME}: undo",
            "Restore every file moved by the newest run?\n"
            "Files are put back at their original names and the empty folders are removed.",
            parent=self,
        ):
            return
        self._undoing = True
        self._set_status("Undoing the last run…")
        self.progress.configure(mode="indeterminate")
        self.progress.start()
        self._update_controls()
        thread = threading.Thread(target=self._undo_worker, daemon=True)
        thread.start()
        self.after(80, self._poll_events)

    def _undo_worker(self) -> None:
        try:
            result = undo_last_run()
        except UndoError as exc:
            self._events.put(("undo_error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - surface unexpected failures
            self._events.put(("undo_error", f"Unexpected error: {exc}"))
        else:
            self._events.put(("undo_done", result))

    def _handle_undo_done(self, result: UndoResult) -> None:
        self._undoing = False
        self.progress.stop()
        self.progress.configure(mode="determinate")
        restored = result.restored
        failed = result.failed
        self.actions = []
        self.selected.clear()
        self.approved.clear()
        self._clear_table()
        self._set_status(
            f"Restored {restored} file(s), {failed} failed. Press Scan to preview again."
        )
        self._refresh_undo_state()
        self._update_controls()
        messagebox.showinfo(
            f"{APP_DISPLAY_NAME}: undo",
            f"Restored {restored} file(s).\n{failed} failed.\n\n"
            "Press Scan to preview the folder again.",
            parent=self,
        )

    def _refresh_undo_state(self) -> None:
        try:
            last_undoable_run()
        except (UndoError, OSError):
            self._undo_available = False
        else:
            self._undo_available = True
        self._update_controls()

    # -- icon maintenance ---------------------------------------------------

    def _icons_target_folder(self) -> Path | None:
        """Return the folder whose icons should be refreshed, if one is chosen."""
        if self.root_folder is not None:
            return self.root_folder
        text = self.folder_var.get().strip().strip('"')
        if not text:
            return None
        path = Path(text)
        return path if path.is_dir() else None

    def refresh_folder_icons(self) -> None:
        """Ask Explorer to re-read the icons under the chosen folder."""
        if self._busy:
            return
        folder = self._icons_target_folder()
        if folder is None:
            messagebox.showinfo(
                APP_DISPLAY_NAME,
                "Choose a folder first; its icons are refreshed below it.",
                parent=self,
            )
            return
        self._set_status(f"Asking Explorer to refresh the icons under {folder}…")
        try:
            result = refresh_icons(folder)
        except (CineFoldError, OSError) as exc:
            self._set_status(str(exc), error=True)
            messagebox.showerror(APP_DISPLAY_NAME, str(exc), parent=self)
            return
        text = f"Asked Explorer to refresh {result.folders} folder(s)."
        if result.warnings:
            text += f" {result.warnings[0]}"
        self._set_status(text)

    def repair_folder_icons(self) -> None:
        """Re-apply the icon files and attributes recorded in earlier runs."""
        if self._busy:
            return
        if not messagebox.askyesno(
            f"{APP_DISPLAY_NAME}: repair icons",
            "Rewrite desktop.ini and re-apply the folder icon attributes for the folders "
            f"{APP_DISPLAY_NAME} iconised in earlier runs?\n\n"
            "Posters are not downloaded again; folder.ico is reused.",
            parent=self,
        ):
            return
        try:
            result = repair_icons()
        except (CineFoldError, OSError) as exc:
            self._set_status(str(exc), error=True)
            messagebox.showerror(APP_DISPLAY_NAME, str(exc), parent=self)
            return
        if not result.outcomes:
            messagebox.showinfo(
                APP_DISPLAY_NAME,
                "No folder icons from earlier runs were found. Scan a folder and set "
                f"icons first; repair only touches folders {APP_DISPLAY_NAME} has iconised.",
                parent=self,
            )
            return
        lines = [
            f"Repaired {result.repaired}, skipped {result.skipped}, failed {result.failed}.",
            "",
        ]
        for outcome in result.outcomes:
            if outcome.status == "repaired":
                continue
            lines.append(f"{outcome.status.upper()}: {outcome.folder}")
            if outcome.message:
                lines.append(f"  {outcome.message}")
        messagebox.showinfo(f"{APP_DISPLAY_NAME}: repair icons", "\n".join(lines[:30]), parent=self)
        self._set_status(
            f"Repaired {result.repaired} folder icon(s), skipped {result.skipped}, "
            f"failed {result.failed}."
        )

    # -- events / controls --------------------------------------------------

    def _poll_events(self) -> None:
        try:
            while True:
                event = self._events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        if self._busy:
            self.after(80, self._poll_events)

    def _handle_event(self, event: tuple) -> None:
        kind = event[0]
        if kind == "progress":
            progress = event[1]
            self.progress.configure(mode="determinate")
            self.progress.set(progress.percent)
            name = display_text(progress.name, 70)
            if name:
                self._set_status(f"Looking up {progress.done}/{progress.total}: {name}")
            else:
                self._set_status(f"Scanning… {progress.total} video file(s) found.")
        elif kind == "scan_done":
            actions, report = event[1]
            self._handle_scan_done(actions, report)
        elif kind == "scan_error":
            self._scanning = False
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress.set(0)
            self._set_status(event[1], error=True)
            self._update_controls()
            messagebox.showerror(APP_DISPLAY_NAME, event[1], parent=self)
        elif kind == "apply_done":
            self._handle_apply_done(event[1])
        elif kind == "apply_error":
            self._applying = False
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self._set_status(event[1], error=True)
            self._update_controls()
            messagebox.showerror(APP_DISPLAY_NAME, event[1], parent=self)
        elif kind == "undo_done":
            self._handle_undo_done(event[1])
        elif kind == "undo_error":
            self._undoing = False
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self._set_status(event[1], error=True)
            self._update_controls()
            messagebox.showerror(APP_DISPLAY_NAME, event[1], parent=self)

    @property
    def _busy(self) -> bool:
        return self._scanning or self._applying or self._undoing

    def _update_controls(self) -> None:
        busy = self._busy
        total, _reviewed = selected_counts(self.actions, self.selected)
        self.scan_button.configure(state="disabled" if busy else "normal")
        self.browse_button.configure(state="disabled" if busy else "normal")
        self.select_ready_button.configure(state="disabled" if busy else "normal")
        self.clear_button.configure(state="disabled" if busy else "normal")
        self.match_button.configure(
            state="normal" if not busy and self._can_change_match() else "disabled"
        )
        candidates, _mode = self._focused_candidates()
        self.alternatives_button.configure(
            text=f"Alternatives ({len(candidates)})",
            state="normal" if not busy and candidates else "disabled",
        )
        self.cancel_button.configure(
            state="normal" if self._scanning and not self._cancel_event.is_set() else "disabled"
        )
        self.apply_button.configure(state="normal" if not busy and total > 0 else "disabled")
        self.undo_button.configure(
            state="normal" if not busy and self._undo_available else "disabled"
        )
        self.refresh_icons_button.configure(state="disabled" if busy else "normal")
        self.repair_icons_button.configure(state="disabled" if busy else "normal")

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.configure(
            text=text,
            text_color="#ff9b9b" if error else "#9aa4b2",
        )

    def _on_close(self) -> None:
        if self._applying or self._undoing:
            messagebox.showwarning(
                APP_DISPLAY_NAME,
                "A move is in progress. Wait for it to finish before closing.",
                parent=self,
            )
            return
        self._cancel_event.set()
        self.destroy()


def main(argv: list[str] | None = None) -> int:
    """Start the GUI; ``--version`` is available for a quick install check."""
    parser = argparse.ArgumentParser(
        prog="cinefold-gui", description=f"{APP_DISPLAY_NAME} desktop application"
    )
    parser.add_argument("--version", action="version", version=f"{APP_DISPLAY_NAME} {APP_VERSION}")
    parser.add_argument("folder", nargs="?", help="folder with loose movie files to open")
    args = parser.parse_args(argv)

    ctk.set_appearance_mode("dark")
    ctk.set_default_color_theme("blue")
    window = CineFoldWindow(initial_folder=args.folder)
    window.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
