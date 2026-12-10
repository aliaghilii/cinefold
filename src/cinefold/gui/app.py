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
from typing import Any

import customtkinter as ctk

from cinefold.appinfo import (
    APP_DESCRIPTION,
    APP_DISPLAY_NAME,
    APP_ISSUES_URL,
    APP_REPOSITORY_URL,
    APP_VERSION,
    CINEMETA_ATTRIBUTION,
    TMDB_ATTRIBUTION,
)
from cinefold.core.errors import CineFoldError
from cinefold.core.executor import ApplyResult
from cinefold.core.icons import refresh_icons, repair_icons
from cinefold.core.infopage import INFO_FILE_NAME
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
    MediaFile,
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
)
from cinefold.core.planner import build_plan, plan_folder_icons, summarize
from cinefold.core.providers import client_is_ready, create_client
from cinefold.core.settings import (
    MATCHING_STRICTNESS_LABELS,
    MATCHING_STRICTNESS_NAMES,
    PROVIDER_LABELS,
    PROVIDER_NAMES,
    Settings,
    normalize_provider,
    normalize_strictness,
)
from cinefold.core.shows import ShowGroup, group_actions
from cinefold.core.undo import UndoError, UndoResult, last_undoable_run
from cinefold.gui import theme
from cinefold.gui.alternatives import AlternativesDialog
from cinefold.gui.controller import (
    ScanProgress,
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

#: The everyday switches, shown as checkboxes in the main window. They map to
#: the same ``ActionOptions`` fields as the settings panel, so the two stay in
#: sync; ``reorganize_existing`` stays an explicit opt-in in Settings.
OPTION_LABELS: dict[str, str] = {
    "move": "Move files",
    "rename": "Rename files",
    "icons": "Folder icons",
    "subtitles": "Subtitles",
    "quality_tag": "Quality tag",
    "separate_library": "Movies/TV split",
    "info_page": "Info page",
}

#: Language choices offered when the info-page switch is turned on.
INFO_LANGUAGES: tuple[str, ...] = (
    "en-US",
    "fa-IR",
    "ar-SA",
    "de-DE",
    "es-ES",
    "fr-FR",
    "it-IT",
    "ja-JP",
    "pt-BR",
    "ru-RU",
    "tr-TR",
    "zh-CN",
)


def opens_alternatives_on_click(action: PlannedAction) -> bool:
    """Return True when a click on this row should open the alternatives picker.

    Only review rows for an actual file move get the picker: icon, rename and
    info-page rows carry no match candidates, and ready rows are already
    checked as-is.
    """
    return action.status is PlanStatus.REVIEW and action.action_type is ActionType.MOVE


def _make_client(settings: Settings) -> Any:
    """Build the provider client; kept separate so it can be swapped in tests."""
    return create_client(settings)


class SettingsDialog(ctk.CTkToplevel):
    """Edit the metadata provider, templates, and what CineFold may do."""

    def __init__(
        self,
        master: ctk.CTk,
        settings: Settings,
        on_saved: Callable[[Settings, Path], None],
    ) -> None:
        super().__init__(master)
        self.title(f"{APP_DISPLAY_NAME}: settings")
        self.geometry("780x760")
        self.minsize(680, 520)
        self.transient(master)
        self.configure(fg_color=theme.BG)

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
        self._fonts = {
            "title": theme.font(24, "bold"),
            "body": theme.font(12),
            "small": theme.font(11),
        }

        header = ctk.CTkFrame(self, fg_color="transparent")
        header.pack(fill="x", padx=26, pady=(20, 4))
        ctk.CTkLabel(
            header, text="Settings", font=self._fonts["title"], text_color=theme.TEXT, anchor="w"
        ).pack(anchor="w")
        theme.hint(
            header, "Metadata, folder and file names, matching, and what may change."
        ).pack(anchor="w", pady=(2, 0))

        body = ctk.CTkScrollableFrame(
            self,
            fg_color="transparent",
            scrollbar_button_color=theme.BORDER,
            scrollbar_button_hover_color=theme.SURFACE_HOVER,
        )
        body.pack(fill="both", expand=True, padx=16, pady=(8, 4))
        body.grid_columnconfigure(0, weight=1)
        theme.track_scrollbar(body)

        # -- metadata -------------------------------------------------------
        metadata = self._section(
            body, "Metadata", "Cinemeta needs no key and works without a proxy."
        )
        metadata.grid(row=0, column=0, sticky="ew", padx=6, pady=(4, 10))
        self._provider_var = tk.StringVar(
            value=PROVIDER_LABELS[normalize_provider(settings.provider)]
        )
        provider = theme.menu(
            metadata,
            [PROVIDER_LABELS[name] for name in PROVIDER_NAMES],
            self._provider_var,
            width=300,
        )
        row = self._add_row(
            metadata,
            2,
            "Provider",
            provider,
            "TMDb adds localized titles and needs a free API key.",
        )

        key_box = ctk.CTkFrame(metadata, fg_color="transparent")
        self._key_entry = theme.entry(key_box, width=300, show="•")
        self._key_entry.pack(side="left")
        ctk.CTkCheckBox(
            key_box,
            text="Show",
            variable=self._key_visible,
            command=self._toggle_key_visibility,
            checkbox_width=16,
            checkbox_height=16,
            corner_radius=4,
            border_width=2,
            border_color="#5d6879",
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            text_color=theme.MUTED,
            font=self._fonts["small"],
        ).pack(side="left", padx=(10, 0))
        if settings.tmdb_api_key:
            self._key_entry.insert(0, settings.tmdb_api_key)
        row = self._add_row(
            metadata,
            row,
            "TMDb API key",
            key_box,
            "Only used by the TMDb provider. Free key: themoviedb.org/settings/api",
        )
        self._language_entry = theme.entry(metadata, width=140)
        self._language_entry.insert(0, settings.language)
        row = self._add_row(
            metadata,
            row,
            "TMDb language",
            self._language_entry,
            "For example fa-IR for Persian titles. Ignored by Cinemeta.",
        )
        self._info_language_entry = theme.entry(metadata, width=140)
        self._info_language_entry.insert(0, settings.info_language)
        row = self._add_row(
            metadata,
            row,
            "Info-page language",
            self._info_language_entry,
            f"For {INFO_FILE_NAME} pages. TMDb only; Cinemeta pages stay English.",
        )
        self._finish_card(metadata, row)

        # -- names ----------------------------------------------------------
        names = self._section(
            body,
            "Folder and file names",
            "Placeholders without a value collapse with their brackets.",
        )
        names.grid(row=1, column=0, sticky="ew", padx=6, pady=(0, 10))
        self._template_entry = theme.entry(names)
        self._template_entry.insert(0, settings.folder_template)
        row = self._add_row(
            names,
            2,
            "Folder template",
            self._template_entry,
            "{director}, {title}, {year}, {original_title}, {imdb_id}, {tmdb_id}. "
            "{title} is required.",
            wide=True,
        )
        self._file_template_entry = theme.entry(names)
        self._file_template_entry.insert(
            0, settings.file_template or "{title} ({year}) [{quality}]{ext}"
        )
        row = self._add_row(
            names, row, "Movie file template", self._file_template_entry, wide=True
        )
        self._episode_template_entry = theme.entry(names)
        self._episode_template_entry.insert(
            0,
            settings.episode_file_template
            or "{show} - S{season}E{episode} - {episode_title} [{quality}]{ext}",
        )
        row = self._add_row(
            names, row, "Episode file template", self._episode_template_entry, wide=True
        )

        buckets = ctk.CTkFrame(names, fg_color="transparent")
        self._movies_folder_entry = theme.entry(buckets, width=150)
        self._movies_folder_entry.pack(side="left")
        theme.hint(buckets, "and").pack(side="left", padx=10)
        self._tv_folder_entry = theme.entry(buckets, width=150)
        self._tv_folder_entry.pack(side="left")
        self._movies_folder_entry.insert(0, settings.movies_folder_name)
        self._tv_folder_entry.insert(0, settings.tv_folder_name)
        row = self._add_row(names, row, "Bucket folders", buckets, "Names of Movies and TV Shows.")

        self._separate_root_entry = theme.entry(names)
        self._separate_root_entry.insert(0, settings.separate_root)
        row = self._add_row(
            names,
            row,
            "Separate root",
            self._separate_root_entry,
            "Blank keeps the scanned folder. Otherwise Movies and TV Shows go here.",
            wide=True,
        )
        self._finish_card(names, row)

        # -- matching -------------------------------------------------------
        matching = self._section(
            body, "Matching", "How confident a match must be before a row is checked."
        )
        matching.grid(row=2, column=0, sticky="ew", padx=6, pady=(0, 10))
        self._strictness_menu = theme.menu(
            matching,
            [MATCHING_STRICTNESS_LABELS[name] for name in MATCHING_STRICTNESS_NAMES],
            self._strictness_var,
            width=300,
        )
        row = self._add_row(matching, 2, "Strictness", self._strictness_menu)
        self._finish_card(matching, row)

        # -- actions --------------------------------------------------------
        actions = self._section(
            body,
            "Actions",
            "Anything switched off is never planned, so it can never be applied by mistake.",
        )
        actions.grid(row=3, column=0, sticky="ew", padx=6, pady=(0, 10))
        self._preset_menu = theme.menu(
            actions,
            [PRESET_LABELS[name] for name in PRESET_NAMES],
            self._preset_var,
            width=300,
        )
        self._preset_menu.configure(command=self._preset_chosen)
        row = self._add_row(actions, 2, "Preset", self._preset_menu)

        switch_grid = ctk.CTkFrame(actions, fg_color="transparent")
        switch_grid.grid(row=row, column=0, columnspan=2, sticky="ew", padx=16, pady=(8, 4))
        for index, key in enumerate(SWITCH_KEYS):
            checkbox = ctk.CTkCheckBox(
                switch_grid,
                text=SWITCH_LABELS[key],
                variable=self._action_vars[key],
                command=self._switch_changed,
                checkbox_width=18,
                checkbox_height=18,
                corner_radius=5,
                border_width=2,
                border_color="#5d6879",
                fg_color=theme.ACCENT,
                hover_color=theme.ACCENT_HOVER,
                text_color=theme.TEXT,
                font=self._fonts["body"],
            )
            checkbox.grid(row=index // 2, column=index % 2, sticky="w", padx=(0, 28), pady=5)
        self._finish_card(actions, row + 3)
        ctk.CTkFrame(body, height=6, fg_color="transparent").grid(row=4, column=0)

        # -- footer ---------------------------------------------------------
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=26, pady=(4, 18))
        theme.primary_button(footer, "Save", self._save, width=120, height=36).pack(side="right")
        theme.secondary_button(footer, "Cancel", self.destroy, width=100, height=36).pack(
            side="right", padx=(0, 8)
        )
        theme.hint(footer, "Changes apply to the next scan.").pack(side="left")

        self.bind("<Escape>", lambda _event: self.destroy())
        self.after(150, self._focus_key)

    # -- helpers ------------------------------------------------------------

    def _section(self, parent: ctk.CTkBaseClass, title: str, subtitle: str) -> ctk.CTkFrame:
        card = theme.card(parent)
        card.grid_columnconfigure(1, weight=1)
        theme.section_label(card, title).grid(
            row=0, column=0, columnspan=2, sticky="w", padx=16, pady=(14, 0)
        )
        theme.hint(card, subtitle, wrap=560).grid(
            row=1, column=0, columnspan=2, sticky="w", padx=16, pady=(2, 0)
        )
        return card

    def _add_row(
        self,
        card: ctk.CTkFrame,
        row: int,
        label: str,
        widget: ctk.CTkBaseClass,
        note: str | None = None,
        *,
        wide: bool = False,
    ) -> int:
        ctk.CTkLabel(
            card,
            text=label,
            anchor="w",
            font=self._fonts["body"],
            text_color=theme.MUTED,
        ).grid(row=row, column=0, sticky="w", padx=(16, 12), pady=(10, 0))
        widget.grid(
            row=row,
            column=1,
            sticky="ew" if wide else "w",
            padx=(0, 16),
            pady=(10, 0),
        )
        row += 1
        if note:
            theme.hint(card, note, wrap=470).grid(
                row=row, column=1, sticky="w", padx=(0, 16), pady=(2, 0)
            )
            row += 1
        return row

    def _finish_card(self, card: ctk.CTkFrame, row: int) -> None:
        ctk.CTkFrame(card, height=12, fg_color="transparent").grid(
            row=row, column=0, columnspan=2
        )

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

        info_language = self._info_language_entry.get().strip() or "en-US"
        candidate = replace(
            self._settings,
            provider=normalize_provider(
                {label: name for name, label in PROVIDER_LABELS.items()}.get(
                    self._provider_var.get()
                )
            ),
            info_language=info_language,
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
        self.geometry("640x310")
        self.resizable(False, False)
        self.transient(master)
        self.configure(fg_color=theme.BG)

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=26, pady=22)

        brand = ctk.CTkFrame(body, fg_color="transparent")
        brand.pack(fill="x")
        mark = ctk.CTkFrame(brand, width=44, height=44, corner_radius=13, fg_color=theme.ACCENT)
        mark.pack(side="left")
        mark.grid_propagate(False)
        ctk.CTkLabel(mark, text="C", font=theme.font(20, "bold"), text_color="#ffffff").place(
            relx=0.5, rely=0.5, anchor="center"
        )
        names = ctk.CTkFrame(brand, fg_color="transparent")
        names.pack(side="left", padx=(12, 0))
        ctk.CTkLabel(
            names,
            text=APP_DISPLAY_NAME,
            font=theme.font(22, "bold"),
            text_color=theme.TEXT,
            anchor="w",
        ).pack(anchor="w")
        ctk.CTkLabel(
            names,
            text=f"Version {APP_VERSION}",
            font=theme.font(11),
            text_color=theme.MUTED,
            anchor="w",
        ).pack(anchor="w")

        ctk.CTkLabel(
            body,
            text=APP_DESCRIPTION,
            font=theme.font(12),
            wraplength=570,
            justify="left",
            anchor="w",
            text_color=theme.TEXT,
        ).pack(fill="x", pady=(16, 10))
        ctk.CTkLabel(
            body,
            text=CINEMETA_ATTRIBUTION,
            font=theme.font(11),
            wraplength=570,
            justify="left",
            anchor="w",
            text_color=theme.MUTED,
        ).pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(
            body,
            text=TMDB_ATTRIBUTION,
            font=theme.font(11),
            wraplength=570,
            justify="left",
            anchor="w",
            text_color=theme.MUTED,
        ).pack(fill="x")

        links = ctk.CTkFrame(body, fg_color="transparent")
        links.pack(fill="x", pady=(18, 0))
        theme.secondary_button(
            links,
            "Project page",
            lambda: webbrowser.open(APP_REPOSITORY_URL),
            width=120,
            height=32,
        ).pack(side="left")
        theme.secondary_button(
            links,
            "Third-party notices",
            lambda: webbrowser.open(f"{APP_REPOSITORY_URL}/blob/main/THIRD_PARTY_NOTICES.md"),
            width=150,
            height=32,
        ).pack(side="left", padx=(8, 0))
        theme.secondary_button(
            links,
            "Report an issue",
            lambda: webbrowser.open(APP_ISSUES_URL),
            width=120,
            height=32,
        ).pack(side="left", padx=(8, 0))
        theme.primary_button(links, "Close", self.destroy, width=96, height=32).pack(side="right")

        self.bind("<Escape>", lambda _event: self.destroy())
        self.after(150, self._grab)

    def _grab(self) -> None:
        try:
            self.grab_set()
            self.focus_set()
        except tk.TclError:
            return


class InfoLanguageDialog(ctk.CTkToplevel):
    """Ask which language the generated CineFold.html pages should use."""

    def __init__(self, master: ctk.CTk, language: str, note: str) -> None:
        super().__init__(master)
        self.title("Info page language")
        self.geometry("540x300")
        self.resizable(False, False)
        self.transient(master)
        self.configure(fg_color=theme.BG)
        self.result: str | None = None

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=24, pady=20)
        ctk.CTkLabel(
            body,
            text=f"Language for {INFO_FILE_NAME}",
            font=theme.font(18, "bold"),
            text_color=theme.TEXT,
            anchor="w",
        ).pack(fill="x")
        ctk.CTkLabel(
            body,
            text=note,
            font=theme.font(12),
            text_color=theme.MUTED,
            wraplength=470,
            justify="left",
            anchor="w",
        ).pack(fill="x", pady=(8, 14))

        self.language_var = tk.StringVar(value=language or "en-US")
        self.combo = ctk.CTkComboBox(
            body,
            values=list(INFO_LANGUAGES),
            variable=self.language_var,
            height=36,
            font=theme.font(12),
            dropdown_font=theme.font(12),
            fg_color=theme.SURFACE_ALT,
            border_color=theme.BORDER,
            button_color=theme.SURFACE_ALT,
            button_hover_color=theme.SURFACE_HOVER,
            text_color=theme.TEXT,
            dropdown_fg_color=theme.SURFACE,
            dropdown_hover_color=theme.SURFACE_HOVER,
            dropdown_text_color=theme.TEXT,
        )
        self.combo.pack(fill="x")
        ctk.CTkLabel(
            body,
            text="Pick a language or type a code such as fa-IR or de-DE.",
            font=theme.font(11),
            text_color=theme.FAINT,
            anchor="w",
        ).pack(fill="x", pady=(6, 0))

        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.pack(fill="x", padx=24, pady=(0, 18))
        theme.primary_button(footer, "Use this language", self._save, width=160, height=34).pack(
            side="right"
        )
        theme.secondary_button(footer, "Cancel", self.destroy, width=96, height=34).pack(
            side="right", padx=(0, 8)
        )

        self.bind("<Escape>", lambda _event: self.destroy())
        self.bind("<Return>", lambda _event: self._save())
        self.after(150, self._focus)

    def _focus(self) -> None:
        try:
            self.grab_set()
            self.combo.focus_set()
        except tk.TclError:
            return

    def _save(self) -> None:
        self.result = self.language_var.get().strip() or "en-US"
        self.destroy()


class CineFoldWindow(ctk.CTk):
    """The main window: pick a folder, review the plan, apply or undo."""

    def __init__(self, initial_folder: str | None = None) -> None:
        super().__init__()
        self.title(f"{APP_DISPLAY_NAME} {APP_VERSION}")
        self.geometry("1280x720")
        self.minsize(1000, 620)

        self.settings = Settings()
        self.root_folder: Path | None = None
        self._scan_files: list[MediaFile] = []
        self._replanning = False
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
            "tiny": theme.font(11),
            "body": theme.font(12),
            "small": theme.font(12),
            "label": theme.font(12, "bold"),
            "heading": theme.font(18, "bold"),
            "title": theme.font(24, "bold"),
            "mark": theme.font(18, "bold"),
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
        self.configure(fg_color=theme.BG)
        self.grid_columnconfigure(0, weight=1)
        self.grid_rowconfigure(5, weight=1)

        # -- header ---------------------------------------------------------
        header = ctk.CTkFrame(self, fg_color="transparent")
        header.grid(row=0, column=0, sticky="ew", padx=24, pady=(18, 0))
        header.grid_columnconfigure(1, weight=1)

        mark = ctk.CTkFrame(header, width=40, height=40, corner_radius=12, fg_color=theme.ACCENT)
        mark.grid(row=0, column=0, rowspan=2, sticky="w")
        mark.grid_propagate(False)
        ctk.CTkLabel(mark, text="C", font=self._fonts["mark"], text_color="#ffffff").place(
            relx=0.5, rely=0.5, anchor="center"
        )
        ctk.CTkLabel(
            header,
            text=APP_DISPLAY_NAME,
            font=self._fonts["title"],
            text_color=theme.TEXT,
            anchor="w",
        ).grid(row=0, column=1, sticky="w", padx=(12, 0))
        ctk.CTkLabel(
            header,
            text="Clean folders, poster icons, and a plan you can review.",
            font=self._fonts["small"],
            text_color=theme.MUTED,
            anchor="w",
        ).grid(row=1, column=1, sticky="w", padx=(12, 0))
        theme.ghost_button(header, "Settings", self.open_settings, width=92).grid(
            row=0, column=2, rowspan=2, padx=(10, 0)
        )
        theme.ghost_button(header, "About", self.open_about, width=76).grid(
            row=0, column=3, rowspan=2, padx=(6, 0)
        )

        # -- folder card ----------------------------------------------------
        picker = theme.card(self)
        picker.grid(row=1, column=0, sticky="ew", padx=24, pady=(18, 0))
        picker.grid_columnconfigure(0, weight=1)
        theme.section_label(picker, "Library folder").grid(
            row=0, column=0, sticky="w", padx=16, pady=(14, 0)
        )
        chip = ctk.CTkFrame(picker, fg_color=theme.SURFACE_ALT, corner_radius=8)
        chip.grid(row=0, column=2, sticky="e", padx=16, pady=(14, 0))
        self.mode_label = ctk.CTkLabel(
            chip,
            text="Not scanned yet",
            font=self._fonts["tiny"],
            text_color=theme.MUTED,
        )
        self.mode_label.pack(padx=10, pady=2)

        self.folder_var = tk.StringVar(value="")
        self.folder_entry = theme.entry(
            picker,
            width=520,
            height=38,
            placeholder="Choose a library, a show folder, a season folder, or loose files",
            textvariable=self.folder_var,
        )
        self.folder_entry.grid(row=1, column=0, sticky="ew", padx=(16, 8), pady=(10, 0))
        self.folder_entry.bind("<Return>", lambda _event: self.start_scan())
        self.browse_button = theme.secondary_button(
            picker, "Browse…", self.browse, width=96, height=38
        )
        self.browse_button.grid(row=1, column=1, padx=(0, 8), pady=(10, 0))
        self.scan_button = theme.primary_button(
            picker, "Scan", self.start_scan, width=104, height=38
        )
        self.scan_button.grid(row=1, column=2, padx=(0, 16), pady=(10, 0))

        self.recursive_var = tk.BooleanVar(value=True)
        self.recursive_box = ctk.CTkCheckBox(
            picker,
            text="Include subfolders",
            variable=self.recursive_var,
            checkbox_width=18,
            checkbox_height=18,
            corner_radius=5,
            border_width=2,
            border_color="#5d6879",
            fg_color=theme.ACCENT,
            hover_color=theme.ACCENT_HOVER,
            text_color=theme.MUTED,
            font=self._fonts["body"],
        )
        self.recursive_box.grid(row=2, column=0, sticky="w", padx=16, pady=(8, 4))
        theme.hint(
            picker,
            (
                f"Reads up to {DEFAULT_MAX_DEPTH} levels and {DEFAULT_MAX_FILES} files. "
                "Series libraries are detected automatically."
            ),
        ).grid(row=2, column=1, columnspan=2, sticky="w", padx=(0, 16), pady=(8, 4))

        # -- action switches -------------------------------------------------
        options_row = ctk.CTkFrame(picker, fg_color="transparent")
        options_row.grid(row=3, column=0, columnspan=3, sticky="ew", padx=16, pady=(2, 0))
        ctk.CTkLabel(
            options_row,
            text="What to do",
            font=self._fonts["label"],
            text_color=theme.TEXT,
        ).pack(side="left", padx=(0, 14))
        self._option_vars: dict[str, tk.BooleanVar] = {}
        self._option_boxes: list[ctk.CTkCheckBox] = []
        for key, label in OPTION_LABELS.items():
            var = tk.BooleanVar(value=getattr(self.settings.actions, key))
            box = ctk.CTkCheckBox(
                options_row,
                text=label,
                variable=var,
                checkbox_width=16,
                checkbox_height=16,
                corner_radius=4,
                border_width=2,
                border_color="#5d6879",
                fg_color=theme.ACCENT,
                hover_color=theme.ACCENT_HOVER,
                text_color=theme.TEXT,
                font=self._fonts["tiny"],
                command=self._on_options_toggled,
            )
            box.pack(side="left", padx=(0, 14))
            self._option_vars[key] = var
            self._option_boxes.append(box)
        self.options_hint = ctk.CTkLabel(
            picker,
            text="",
            font=self._fonts["tiny"],
            text_color=theme.MUTED,
            anchor="w",
        )
        self.options_hint.grid(row=4, column=0, columnspan=3, sticky="w", padx=16, pady=(4, 11))

        # -- status strip ---------------------------------------------------
        status_row = ctk.CTkFrame(self, fg_color="transparent")
        status_row.grid(row=2, column=0, sticky="ew", padx=24, pady=(12, 0))
        status_row.grid_columnconfigure(1, weight=1)
        self._status_dot = ctk.CTkLabel(
            status_row, text="●", font=self._fonts["tiny"], text_color=theme.FAINT
        )
        self._status_dot.grid(row=0, column=0, sticky="w", padx=(0, 6))
        self.status_label = ctk.CTkLabel(
            status_row,
            text="Choose a folder, then press Scan. A scan never changes any file.",
            font=self._fonts["small"],
            text_color=theme.MUTED,
            anchor="w",
        )
        self.status_label.grid(row=0, column=1, sticky="w")
        self.cancel_button = ctk.CTkButton(
            status_row,
            text="Cancel scan",
            width=98,
            height=26,
            corner_radius=8,
            fg_color="transparent",
            hover_color="#37232a",
            text_color=theme.DANGER,
            border_width=1,
            border_color="#4a2a30",
            font=self._fonts["tiny"],
            state="disabled",
            command=self.cancel_scan,
        )
        self.cancel_button.grid(row=0, column=2, sticky="e")
        self.progress = ctk.CTkProgressBar(
            status_row,
            height=6,
            corner_radius=3,
            mode="determinate",
            progress_color=theme.ACCENT,
            fg_color=theme.SURFACE_ALT,
        )
        self.progress.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        self.progress.set(0)
        self.progress.grid_remove()
        self.cancel_button.grid_remove()

        # -- selection toolbar ----------------------------------------------
        toolbar = ctk.CTkFrame(self, fg_color="transparent")
        toolbar.grid(row=4, column=0, sticky="ew", padx=24, pady=(10, 6))

        # Counts sit on the toolbar so the table keeps its height on small screens.
        self._summary = ctk.CTkFrame(toolbar, fg_color="transparent")
        self._stat_labels: dict[str, ctk.CTkLabel] = {}
        stats = (
            ("ready", "ready", theme.SUCCESS),
            ("review", "to review", theme.WARNING),
            ("skip", "skipped", theme.SKIP),
            ("error", "errors", theme.DANGER),
        )
        for key, label, color in stats:
            chip = ctk.CTkFrame(self._summary, fg_color=theme.SURFACE_ALT, corner_radius=8)
            chip.pack(side="left", padx=(0, 6))
            ctk.CTkLabel(chip, text="●", font=self._fonts["tiny"], text_color=color).pack(
                side="left", padx=(9, 4), pady=3
            )
            value = ctk.CTkLabel(
                chip,
                text=f"0 {label}",
                font=self._fonts["tiny"],
                text_color=theme.MUTED,
            )
            value.pack(side="left", padx=(0, 9), pady=3)
            self._stat_labels[key] = value

        self.select_ready_button = theme.secondary_button(
            toolbar, "Select all ready", self.select_all_ready, width=122
        )
        self.select_ready_button.pack(side="left")
        self.clear_button = theme.secondary_button(
            toolbar, "Clear selection", self.clear_selection, width=112
        )
        self.clear_button.pack(side="left", padx=(8, 0))
        self.match_button = theme.secondary_button(
            toolbar, "Change match…", self.change_match, width=126, height=30
        )
        self.match_button.pack(side="left", padx=(16, 0))
        self.alternatives_button = theme.secondary_button(
            toolbar, "Alternatives (0)", self.show_alternatives, width=126, height=30
        )
        self.alternatives_button.pack(side="left", padx=(8, 0))
        self.warnings_button = theme.secondary_button(
            toolbar, "Warnings (0)", self.toggle_warnings_filter, width=118, height=30
        )
        self.warnings_button.pack(side="right")
        self.selection_label = ctk.CTkLabel(
            toolbar,
            text="Nothing selected",
            font=self._fonts["small"],
            text_color=theme.MUTED,
            anchor="e",
        )
        self.selection_label.pack(side="right", padx=(0, 12))

        # -- table ----------------------------------------------------------
        table_card = theme.card(self)
        table_card.grid(row=5, column=0, sticky="nsew", padx=24, pady=(0, 10))
        table_card.grid_rowconfigure(1, weight=1)
        table_card.grid_columnconfigure(0, weight=1)

        table_head = ctk.CTkFrame(table_card, fg_color="transparent")
        table_head.grid(row=0, column=0, sticky="ew", padx=16, pady=(12, 8))
        table_head.grid_columnconfigure(1, weight=1)
        theme.section_label(table_head, "Preview").grid(row=0, column=0, sticky="w")
        self.table_count_label = ctk.CTkLabel(
            table_head, text="", font=self._fonts["tiny"], text_color=theme.FAINT, anchor="e"
        )
        self.table_count_label.grid(row=0, column=1, sticky="e")

        self._tree_holder = ctk.CTkFrame(
            table_card, fg_color=theme.SURFACE, corner_radius=10
        )
        self._tree_holder.grid(row=1, column=0, sticky="nsew", padx=10, pady=(0, 10))
        self._tree_holder.grid_rowconfigure(0, weight=1)
        self._tree_holder.grid_columnconfigure(0, weight=1)

        self._configure_tree_style()
        columns = ("check", "type", "status", "file", "folder", "note")
        self.tree = ttk.Treeview(
            self._tree_holder, columns=columns, show="headings", style=TREE_STYLE
        )
        headings = {
            "check": "Use",
            "type": "Type",
            "status": "Status",
            "file": "File",
            "folder": "New folder",
            "note": "Note",
        }
        widths = {
            "check": 46,
            "type": 76,
            "status": 104,
            "file": 296,
            "folder": 340,
            "note": 330,
        }
        for column in columns:
            self.tree.heading(column, text=headings[column])
            self.tree.column(
                column,
                width=widths[column],
                minwidth=40,
                stretch=column in {"file", "folder", "note"},
                anchor="w",
            )
        self.tree.tag_configure("even", background=theme.SURFACE)
        self.tree.tag_configure("odd", background=theme.SURFACE_ALT)
        self.tree.tag_configure("ready", foreground=theme.TEXT)
        self.tree.tag_configure("review", background="#33290f", foreground="#ffd79a")
        self.tree.tag_configure("skip", foreground=theme.SKIP)
        self.tree.tag_configure("error", foreground=theme.DANGER)
        self.tree.tag_configure("group", background=theme.GROUP_BG, foreground="#c9d6ea")
        self.tree.grid(row=0, column=0, sticky="nsew")
        self._scrollbar = ctk.CTkScrollbar(
            self._tree_holder,
            command=self.tree.yview,
            width=9,
            fg_color="transparent",
            button_color="#3a4351",
            button_hover_color=theme.MUTED,
        )
        self._scrollbar.grid(row=0, column=1, sticky="ns", padx=(2, 4), pady=6)
        self._scrollbar.grid_remove()
        self.tree.configure(yscrollcommand=self._on_tree_scroll)
        self.tree.bind("<Button-1>", self._on_tree_click)
        self.tree.bind("<ButtonRelease-1>", self._on_tree_click_release)
        self.tree.bind("<space>", self._on_tree_space)
        self.tree.bind("<Double-1>", self._on_tree_double_click)
        self.tree.bind("<<TreeviewSelect>>", self._on_tree_select)

        self._empty_state = ctk.CTkFrame(self._tree_holder, fg_color=theme.SURFACE)
        self._empty_title = ctk.CTkLabel(
            self._empty_state,
            text="Nothing to review yet",
            font=self._fonts["heading"],
            text_color=theme.TEXT,
        )
        self._empty_title.pack(pady=(0, 4))
        self._empty_hint = ctk.CTkLabel(
            self._empty_state,
            text=(
                "Choose a folder above and press Scan.\n"
                f"{APP_DISPLAY_NAME} looks everything up before touching a file."
            ),
            font=self._fonts["small"],
            text_color=theme.MUTED,
            justify="center",
        )
        self._empty_hint.pack()
        self._empty_state.place(relx=0.5, rely=0.5, anchor="center")

        # -- footer ---------------------------------------------------------
        divider = ctk.CTkFrame(self, height=1, fg_color=theme.BORDER)
        divider.grid(row=6, column=0, sticky="ew", padx=24)
        footer = ctk.CTkFrame(self, fg_color="transparent")
        footer.grid(row=7, column=0, sticky="ew", padx=24, pady=(12, 16))
        self.footer_label = ctk.CTkLabel(
            footer,
            text=(
                "Click a Review row to pick its match. "
                "Review rows are never applied unless you tick them. "
                "Double-click a row for details."
            ),
            font=self._fonts["tiny"],
            text_color=theme.FAINT,
            anchor="w",
        )
        self.footer_label.pack(side="left")
        self.apply_button = theme.primary_button(
            footer, "Apply selected (0)", self.confirm_apply, width=172, height=36
        )
        self.apply_button.pack(side="right")
        self.undo_button = theme.secondary_button(
            footer, "Undo last run", self.confirm_undo, width=118
        )
        self.undo_button.pack(side="right", padx=(0, 8))
        self.repair_icons_button = theme.secondary_button(
            footer, "Repair icons…", self.repair_folder_icons, width=118
        )
        self.repair_icons_button.pack(side="right", padx=(0, 8))
        self.refresh_icons_button = theme.secondary_button(
            footer, "Refresh icons", self.refresh_folder_icons, width=118
        )
        self.refresh_icons_button.pack(side="right", padx=(0, 8))

    def _configure_tree_style(self) -> None:
        style = ttk.Style(self)
        with contextlib.suppress(tk.TclError):
            style.theme_use("clam")
        # The base class paints empty space and borders under the custom style.
        style.configure(
            "Treeview",
            background=theme.SURFACE,
            fieldbackground=theme.SURFACE,
            foreground=theme.TEXT,
            borderwidth=0,
        )
        # The clam theme paints a light border around the tree; make it blend
        # into the card so the table looks like one surface.
        style.configure(
            "Treeview",
            bordercolor=theme.SURFACE,
            lightcolor=theme.SURFACE,
            darkcolor=theme.SURFACE,
        )
        style.configure(
            TREE_STYLE,
            background=theme.SURFACE,
            fieldbackground=theme.SURFACE,
            foreground=theme.TEXT,
            borderwidth=0,
            bordercolor=theme.SURFACE,
            lightcolor=theme.SURFACE,
            darkcolor=theme.SURFACE,
            rowheight=36,
            font=theme.TREE_FONT,
        )
        style.configure(
            f"{TREE_STYLE}.Heading",
            background=theme.SURFACE,
            foreground=theme.FAINT,
            relief="flat",
            font=theme.TREE_HEADING_FONT,
            padding=(10, 9),
        )
        style.map(
            TREE_STYLE,
            background=[("selected", "#2b4a8f")],
            foreground=[("selected", "#ffffff")],
        )
        style.map(f"{TREE_STYLE}.Heading", background=[("active", theme.SURFACE_ALT)])
        style.configure(
            "Slim.Vertical.TScrollbar",
            background=theme.BORDER,
            troughcolor=theme.SURFACE,
            bordercolor=theme.SURFACE,
            darkcolor=theme.BORDER,
            lightcolor=theme.BORDER,
            arrowcolor=theme.MUTED,
            width=8,
            arrowsize=8,
        )

    # -- settings -----------------------------------------------------------

    def _load_settings(self) -> None:
        try:
            self.settings = Settings.load()
        except CineFoldError as exc:
            self.settings = Settings()
            self._set_status(f"Settings could not be read: {exc}", error=True)
        self._sync_option_vars()
        self._refresh_option_summary()

    def _sync_option_vars(self) -> None:
        """Mirror the saved action switches in the main window checkboxes."""
        for key, var in getattr(self, "_option_vars", {}).items():
            var.set(bool(getattr(self.settings.actions, key)))
        self._refresh_option_summary()

    def _on_options_toggled(self) -> None:
        """Save the ticked switches and rebuild the preview for the new choices."""
        if self._busy:
            return
        was_info = self.settings.actions.info_page
        actions = self.settings.actions
        for key, var in self._option_vars.items():
            actions = actions.with_switch(key, bool(var.get()))
        if actions.info_page and not was_info:
            language = self._ask_info_language()
            if language is None:
                self._option_vars["info_page"].set(False)
                actions = actions.with_switch("info_page", False)
            else:
                self.settings.info_language = language
        changed = actions != self.settings.actions
        self.settings.actions = actions
        self._refresh_option_summary()
        if not changed:
            return
        with contextlib.suppress(CineFoldError):
            self.settings.save()
        if self._scan_files and self.root_folder is not None:
            self._start_replan()
        elif not self._any_option_on():
            self._set_status("Every action is switched off. Tick at least one to run a plan.")

    def _ask_info_language(self) -> str | None:
        """Ask once which language the generated CineFold.html pages use."""
        note = (
            "TMDb returns the plot and title in this language."
            if self.settings.provider == "tmdb"
            else (
                "Cinemeta only provides English text. Add a free TMDb key in "
                "Settings to generate pages in another language."
            )
        )
        dialog = InfoLanguageDialog(self, self.settings.info_language, note)
        self.wait_window(dialog)
        return dialog.result

    def _refresh_option_summary(self) -> None:
        """Show, in plain words, what the ticked switches will do."""
        hint = getattr(self, "options_hint", None)
        if hint is None:
            return
        enabled = [
            label
            for key, label in OPTION_LABELS.items()
            if getattr(self.settings.actions, key)
        ]
        if len(enabled) == len(OPTION_LABELS):
            text = "Everything is on. Untick anything you don't want in this run."
        elif not enabled:
            text = "All actions are off. Tick at least one to build a plan."
        else:
            text = f"This run: {', '.join(enabled)}."
        hint.configure(text=text, text_color=theme.MUTED if enabled else theme.WARNING)

    def _any_option_on(self) -> bool:
        return any(getattr(self.settings.actions, key) for key in OPTION_LABELS)

    def _start_replan(self) -> None:
        """Re-plan the files from the last scan under the new switches."""
        if self._busy or self.root_folder is None or not self._scan_files:
            return
        self._replanning = True
        self._set_status("Updating the plan for the new choices… Nothing is changed yet.")
        self.progress.configure(mode="determinate")
        self.progress.set(0)
        self._update_controls()
        settings = self.settings
        files = list(self._scan_files)
        thread = threading.Thread(
            target=self._replan_worker,
            args=(files, settings, _make_client(settings)),
            daemon=True,
        )
        thread.start()
        self.after(80, self._poll_events)

    def _replan_worker(
        self, files: list[MediaFile], settings: Settings, client: Any
    ) -> None:
        def report(done: int, total: int, name: str) -> None:
            self._events.put(("progress", ScanProgress(done=done, total=total, name=name)))

        try:
            actions = build_plan(files, settings, client, on_progress=report)
        except CineFoldError as exc:
            self._events.put(("replan_error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - never lose a UI thread silently
            self._events.put(("replan_error", f"Unexpected error: {exc}"))
        else:
            self._events.put(("replan_done", actions))

    def open_settings(self) -> None:
        if self._busy:
            return
        dialog = SettingsDialog(self, self.settings, self._settings_saved)
        dialog.after(200, dialog.focus_set)

    def _settings_saved(self, settings: Settings, path: Path) -> None:
        previous_actions = self.settings.actions
        previous_language = self.settings.info_language
        self.settings = settings
        self._sync_option_vars()
        if settings.actions.info_page and (
            settings.actions != previous_actions or settings.info_language != previous_language
        ) and self._scan_files and not self._busy:
            self._start_replan()
            return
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
        self.mode_label.configure(text=f"Layout: {mode.label}")
        self.recursive_var.set(mode is not LibraryMode.FLAT)

    def start_scan(self) -> None:
        if self._busy:
            return
        session_actions = self.settings.actions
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
        # Keep the switches ticked in this window, even if the file on disk is older.
        self.settings.actions = session_actions
        self._sync_option_vars()
        ready, message = client_is_ready(self.settings)
        if not ready:
            messagebox.showinfo(APP_DISPLAY_NAME, message, parent=self)
            self.open_settings()
            return

        self._update_detected_mode(root)
        self.root_folder = root
        self.actions = []
        self.selected.clear()
        self.approved.clear()
        self._clear_table()
        self._set_empty_state(
            "Scanning…",
            "Reading the folder and matching titles. Nothing is changed, and you can cancel.",
        )
        self._cancel_event.clear()
        self._scanning = True
        self._set_status("Scanning and looking up metadata… No file is changed.")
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
        client: Any,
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
        self._set_status("Cancelling… the current lookup will finish first.")

    def _handle_scan_done(self, actions: list[PlannedAction], report: ScanResult) -> None:
        self._scanning = False
        self._scan_files = list(report.files)
        self.mode_label.configure(text=f"Layout: {report.mode.label}")
        self.recursive_var.set(report.recursive)
        if report.warnings:
            messagebox.showwarning(
                f"{APP_DISPLAY_NAME}: scan limits", "\n".join(report.warnings), parent=self
            )
        self.progress.stop()
        self.progress.configure(mode="determinate")
        if self._cancel_event.is_set():
            self.progress.set(0)
            self._scan_files = []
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
            self._set_empty_state(
                "No video files found",
                "Try another folder, or turn on Include subfolders for a series library.",
            )
        else:
            counts = summarize(actions)
            self._set_status(
                f"{len(actions)} item(s) in the plan: {counts['ready']} ready, "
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
        self.table_count_label.configure(text="")
        self._set_empty_state(
            "Nothing to review yet",
            "Choose a folder above and press Scan.\n"
            f"{APP_DISPLAY_NAME} looks everything up before touching a file.",
        )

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
                tags=(self._zebra_tag(), STATUS_TAGS.get(action.status, "skip")),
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
            self.warnings_button.configure(
                fg_color=theme.ACCENT_SOFT,
                hover_color=theme.SURFACE_HOVER,
                border_color=theme.ACCENT,
                text_color=theme.TEXT,
            )
        else:
            self.warnings_button.configure(
                fg_color=theme.SURFACE_ALT,
                hover_color=theme.SURFACE_HOVER,
                border_color=theme.BORDER,
                text_color=theme.TEXT,
            )
        if self.tree.get_children():
            self._empty_state.place_forget()
            self.table_count_label.configure(
                text=f"{len(self.actions)} file(s) in this plan"
            )
        else:
            self._set_empty_state(
                "No rows to show",
                "This filter has no matching rows. Press Warnings again to show the plan."
                if self._warnings_only
                else "No files to review in this folder.",
            )

    def _on_tree_scroll(self, first: str, last: str) -> None:
        """Keep the scrollbar in sync, and hide it when everything fits."""
        self._scrollbar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            self._scrollbar.grid_remove()
        else:
            self._scrollbar.grid()

    def _zebra_tag(self) -> str:
        """Alternate row backgrounds so wide tables stay scannable."""
        return "odd" if len(self.tree.get_children()) % 2 else "even"

    def _set_empty_state(self, title: str, hint: str) -> None:
        self._empty_title.configure(text=title)
        self._empty_hint.configure(text=hint)
        self._empty_state.place(relx=0.5, rely=0.5, anchor="center")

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
        status_label = {
            PlanStatus.READY: "● Ready",
            PlanStatus.REVIEW: "● Review",
            PlanStatus.SKIP: "● Skipped",
            PlanStatus.ERROR: "● Error",
        }.get(action.status, "—")
        return (
            check,
            type_label,
            status_label,
            display_text(action.source.name, 80),
            display_text(folder_text, 70),
            display_text(note, 120),
        )

    def _refresh_row(self, action: PlannedAction) -> None:
        item = self._rows.get(action_key(action))
        if item is None:
            return
        position = self.tree.index(item)
        self.tree.item(
            item,
            values=self._row_values(action),
            tags=("odd" if position % 2 else "even", STATUS_TAGS.get(action.status, "skip")),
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
        self.tree.selection_set(item)
        self.tree.focus(item)
        self._toggle_row(action)
        return "break"

    def _on_tree_click_release(self, event: tk.Event) -> str | None:
        """Open the alternatives picker for a review row on a plain click.

        The click is acted on at release time, not press time: a press that
        turns into a double-click must not flash the picker open first, and
        the checkbox column keeps its press-to-toggle behaviour.
        """
        if self._busy:
            return None
        if self.tree.identify("region", event.x, event.y) != "cell":
            return None
        if self.tree.identify_column(event.x) in {"#0", "#1"}:
            return None
        item = self.tree.identify_row(event.y)
        if not item or self._group_headers.get(item) is not None:
            return None
        action = self._row_actions.get(item)
        if action is None or not opens_alternatives_on_click(action):
            return None
        self.tree.selection_set(item)
        self.tree.focus(item)
        self._open_review_alternatives(action)
        return "break"

    def _open_review_alternatives(self, action: PlannedAction) -> None:
        """Open the picker for the clicked review row (or its show group).

        Falls back to the match search when the planner stored no candidates
        for the row, so a click on a review row always lets the user choose.
        """
        group = self._group_for_action(action)
        candidates, mode = self._candidates_for(action, group)
        if candidates:
            label = (
                f"{group.label} ({group.episode_count} episode(s))"
                if group is not None
                else action.source.name
            )
            self._open_alternatives_dialog(action, group, candidates, mode, label)
            return
        if group is not None:
            self._open_show_dialog(group)
        else:
            self.change_match()

    def _candidates_for(
        self, action: PlannedAction | None, group: ShowGroup | None
    ) -> tuple[list[dict], str]:
        """Return the candidates for *action*/*group* without touching focus."""
        if group is not None:
            for item in group.actions:
                if item.candidates:
                    return list(item.candidates), "tv"
            return [], "tv"
        if action is not None and action.candidates:
            return list(action.candidates), "movie"
        return [], "movie"

    def _open_alternatives_dialog(
        self,
        action: PlannedAction | None,
        group: ShowGroup | None,
        candidates: list[dict],
        mode: str,
        label: str,
    ) -> None:
        """Show the one-click picker; choosing re-plans the row or the show."""

        def choose(candidate: dict) -> None:
            movie = self._candidate_movie(candidate)
            if movie is None:
                messagebox.showerror(
                    APP_DISPLAY_NAME, "That alternative is missing its id.", parent=self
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
        return self._candidates_for(action, group)

    def _candidate_movie(self, candidate: dict) -> TmdbMovie | None:
        """Build a metadata record from one stored alternatives entry."""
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
            imdb_id=candidate.get("imdb_id"),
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
                "keeps the top metadata candidates for every row it matched.",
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
        self._open_alternatives_dialog(action, group, candidates, mode, label)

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
        # Review rows already had their picker opened by the click that
        # started the double-click; opening details now would stack a
        # second dialog on top of it.
        if action is not None and not opens_alternatives_on_click(action):
            self._show_details(action)
        return "break"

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
                f"Match: {match.movie.title} ({match.movie.year or '—'})",
                "Match id: "
                + (
                    str(getattr(match.movie, "imdb_id", None))
                    if getattr(match.movie, "imdb_id", None)
                    else str(match.movie.tmdb_id)
                ),
                f"Director: {match.director or '—'}",
                f"Match score: {match.score:.2f}",
            ]
        if action.candidates:
            lines += ["", "Candidates:"]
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
            text = f"{total} selected · {reviewed} approved for this run"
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
        moves, icons, renames, subtitles, info_pages = self._selected_kinds()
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
        if info_pages:
            summary.append(f"write {info_pages} info page(s)")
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

    def _selected_kinds(self) -> tuple[int, int, int, int, int]:
        """Count selected rows by action type, plus the subtitles that travel."""
        moves = icons = renames = subtitles = info_pages = 0
        for action in self.actions:
            if action_key(action) not in self.selected:
                continue
            if action.status not in (PlanStatus.READY, PlanStatus.REVIEW):
                continue
            if action.action_type is ActionType.SET_ICON:
                icons += 1
            elif action.action_type is ActionType.RENAME_FOLDER:
                renames += 1
            elif action.action_type is ActionType.INFO_PAGE:
                info_pages += 1
            else:
                moves += 1
                subtitles += len(action.sidecars)
        return moves, icons, renames, subtitles, info_pages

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
        self._scan_files = []
        self.selected = default_selection(self.actions)
        self.approved.clear()
        self._fill_table()

        icons = result.icons
        info_pages = result.info_pages
        warning_count = len(result.warnings)
        self._set_status(
            f"Moved {moved} file(s), set {icons} icon(s), wrote {info_pages} info page(s), "
            f"{failed} failed, {warning_count} warning(s)."
        )
        self._refresh_undo_state()
        self._update_controls()
        text = f"Moved {moved} file(s), set {icons} folder icon(s)."
        if info_pages:
            text += f"\nWrote {info_pages} info page(s) ({INFO_FILE_NAME})."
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
            elif self._replanning:
                self._set_status(f"Rebuilding the plan for {progress.total} file(s)…")
            else:
                self._set_status(f"Scanning… {progress.total} video file(s) found.")
        elif kind == "scan_done":
            actions, report = event[1]
            self._handle_scan_done(actions, report)
        elif kind == "replan_done":
            self._replanning = False
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress.set(1 if event[1] else 0)
            self.actions = event[1]
            self.selected = default_selection(self.actions)
            self.approved.clear()
            self._fill_table()
            counts = summarize(self.actions)
            icons_only = self.settings.actions.icons and not any(
                getattr(self.settings.actions, key) for key in OPTION_LABELS if key != "icons"
            )
            if not self._any_option_on():
                self._set_status(
                    "Every action is switched off. Tick at least one choice above."
                )
            elif icons_only and not any(
                action.action_type is ActionType.SET_ICON for action in self.actions
            ):
                self._set_status(
                    "Only icons is on, but there is no existing show or season folder "
                    "here to put an icon on. Tick Move files to create the folders first."
                )
            else:
                self._set_status(
                    f"Plan updated: {len(self.actions)} item(s), "
                    f"{counts['ready']} ready, {counts['review']} need review. "
                    "Nothing has been moved yet."
                )
            self._update_controls()
        elif kind == "replan_error":
            self._replanning = False
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress.set(0)
            self._set_status(event[1], error=True)
            self._update_controls()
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
        return self._scanning or self._applying or self._undoing or self._replanning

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
        for box in self._option_boxes:
            box.configure(state="disabled" if busy else "normal")

        counts = summarize(self.actions)
        for key, label in (
            ("ready", "ready"),
            ("review", "to review"),
            ("skip", "skipped"),
            ("error", "errors"),
        ):
            self._stat_labels[key].configure(text=f"{counts.get(key, 0)} {label}")
        if self.actions:
            self._summary.pack(side="left", padx=(0, 14), before=self.select_ready_button)
            self.table_count_label.configure(text=f"{len(self.actions)} item(s) in this plan")
        else:
            self._summary.pack_forget()
        if busy:
            self.progress.grid()
        else:
            self.progress.grid_remove()
        if self._scanning:
            self.cancel_button.grid()
        else:
            self.cancel_button.grid_remove()

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.configure(
            text=text,
            text_color=theme.DANGER if error else theme.MUTED,
        )
        self._status_dot.configure(
            text_color=theme.DANGER if error else (theme.ACCENT if self._busy else theme.FAINT)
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
