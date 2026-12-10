"""The "Change match" dialog: search TMDb, pick a result, or paste an id.

Every network call runs on a worker thread and reports back through a queue
that the dialog polls with ``after``, so the window never freezes. The dialog
owns no file operations: it only reports the chosen movie to the caller, which
re-plans the row.
"""

from __future__ import annotations

import contextlib
import io
import queue
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox

import customtkinter as ctk
import requests
from PIL import Image

from cinefold.appinfo import APP_DISPLAY_NAME
from cinefold.core.errors import CineFoldError
from cinefold.core.matching import MatchCandidate
from cinefold.core.models import TmdbMovie
from cinefold.core.shows import country_label
from cinefold.core.tmdb import poster_url
from cinefold.gui import theme
from cinefold.gui.text import display_text

#: Size of the poster thumbnails in the result cards, in pixels.
POSTER_SIZE = (92, 138)
#: TMDb image size requested for the thumbnails.
POSTER_TMDB_SIZE = "w185"
#: Smallest plausible release year accepted from the year box.
MIN_YEAR = 1888

#: ``(title, year) -> candidates``; normally :func:`search_candidates`.
SearchCallback = Callable[[str, int | None], list[MatchCandidate]]
#: ``text -> candidate``; normally :func:`lookup_movie_input`.
LookupCallback = Callable[[str], MatchCandidate]
#: ``(movie, director) -> None``; called when the user picks a result.
ChooseCallback = Callable[[TmdbMovie, str | None], None]


def _download_poster(url: str, timeout: float = 10.0) -> bytes:
    """Download one poster thumbnail and return its bytes."""
    response = requests.get(url, timeout=timeout)
    response.raise_for_status()
    return response.content


class ChangeMatchDialog(ctk.CTkToplevel):
    """Let the user search TMDb and choose the movie for one row."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        source_name: str,
        title: str,
        year: int | None,
        on_choose: ChooseCallback,
        search: SearchCallback,
        lookup: LookupCallback,
        fetch_poster: Callable[[str], bytes] | None = None,
        mode: str = "movie",
    ) -> None:
        super().__init__(master)
        self._mode = "tv" if mode == "tv" else "movie"
        self.title(f"{APP_DISPLAY_NAME}: change match")
        self.geometry("820x680")
        self.minsize(660, 500)
        self.transient(master)
        self.configure(fg_color=theme.BG)

        self._on_choose = on_choose
        self._search = search
        self._lookup = lookup
        self._fetch_poster = fetch_poster or _download_poster
        self._events: queue.Queue[tuple] = queue.Queue()
        self._images: list[ctk.CTkImage] = []
        self._pending = 0
        self._loading = False
        self._closed = False
        self._chosen = False

        self._small = theme.font(11)
        self._body = theme.font(12)
        self._bold = theme.font(14, "bold")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=(14, 12))
        body.grid_columnconfigure(1, weight=1)
        body.grid_rowconfigure(5, weight=1)

        ctk.CTkLabel(
            body,
            text=display_text(f"Change the match for {source_name}", 100),
            font=self._bold,
            anchor="w",
        ).grid(row=0, column=0, columnspan=4, sticky="ew", pady=(0, 10))

        ctk.CTkLabel(
            body, text="Title", font=self._body, text_color=theme.MUTED
        ).grid(row=1, column=0, sticky="w")
        self.title_entry = theme.entry(body, width=320)
        self.title_entry.insert(0, title or "")
        self.title_entry.grid(row=1, column=1, sticky="ew", padx=(8, 8))
        self.year_entry = theme.entry(body, width=80, placeholder="Year")
        if year is not None:
            self.year_entry.insert(0, str(year))
        self.year_entry.grid(row=1, column=2, padx=(0, 8))
        self.search_button = theme.primary_button(
            body, "Search", self._on_search, width=100, height=32
        )
        self.search_button.grid(row=1, column=3)

        ctk.CTkLabel(
            body,
            text="Show id" if self._mode == "tv" else "Movie id",
            font=self._body,
            text_color=theme.MUTED,
        ).grid(row=2, column=0, sticky="w", pady=(10, 0))
        placeholder = (
            "tt0386676 or themoviedb.org tv link"
            if self._mode == "tv"
            else "tt0068646 or themoviedb.org movie link"
        )
        self.id_entry = theme.entry(body, placeholder=placeholder)
        self.id_entry.grid(row=2, column=1, sticky="ew", padx=(8, 8), pady=(10, 0))
        self.id_button = theme.secondary_button(
            body, "Use id", self._on_use_id, width=100, height=32
        )
        self.id_button.grid(row=2, column=2, columnspan=2, sticky="w", pady=(10, 0))

        self.status_label = ctk.CTkLabel(
            body, text="", font=self._small, text_color=theme.MUTED, anchor="w"
        )
        self.status_label.grid(row=3, column=0, columnspan=4, sticky="ew", pady=(8, 0))

        self.results = ctk.CTkScrollableFrame(
            body,
            fg_color=theme.SURFACE,
            scrollbar_button_color=theme.BORDER,
            scrollbar_button_hover_color=theme.SURFACE_HOVER,
        )
        self.results.grid(row=5, column=0, columnspan=4, sticky="nsew", pady=(8, 0))
        self.results.grid_columnconfigure(0, weight=1)
        theme.track_scrollbar(self.results)
        self._set_status(
            "Search for the right show, or paste its id."
            if self._mode == "tv"
            else "Search for the right movie, or paste its id."
        )

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=18, pady=(0, 14))
        theme.secondary_button(buttons, "Close", self._close, width=110).pack(side="right")

        self.title_entry.bind("<Return>", lambda _event: self._on_search())
        self.year_entry.bind("<Return>", lambda _event: self._on_search())
        self.id_entry.bind("<Return>", lambda _event: self._on_use_id())
        self.bind("<Escape>", lambda _event: self._close())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(150, self._grab)
        self.after(120, self._start_initial_search)

    # -- initial state ------------------------------------------------------

    def _grab(self) -> None:
        with contextlib.suppress(tk.TclError):
            self.grab_set()

    def _start_initial_search(self) -> None:
        if self._closed:
            return
        if self.title_entry.get().strip():
            self._on_search()
        else:
            self.title_entry.focus_set()

    # -- search -------------------------------------------------------------

    def _on_search(self) -> None:
        if self._closed or self._loading:
            return
        title = self.title_entry.get().strip()
        if not title:
            self._set_status(
                "Enter a show title to search."
                if self._mode == "tv"
                else "Enter a movie title to search.",
                error=True,
            )
            self.title_entry.focus_set()
            return
        year, problem = self._read_year()
        if problem:
            self._set_status(problem, error=True)
            self.year_entry.focus_set()
            return
        self._start_search(title, year)

    def _read_year(self) -> tuple[int | None, str]:
        raw = self.year_entry.get().strip()
        if not raw:
            return None, ""
        try:
            year = int(raw)
        except ValueError:
            return None, "The year must be a number, for example 1972."
        if year < MIN_YEAR or year > 2100:
            return None, f"The year must be between {MIN_YEAR} and 2100."
        return year, ""

    def _start_search(self, title: str, year: int | None) -> None:
        self._set_loading(True)
        self._set_status("Searching…")
        threading.Thread(target=self._search_worker, args=(title, year), daemon=True).start()
        self._start_polling()

    def _search_worker(self, title: str, year: int | None) -> None:
        try:
            candidates = self._search(title, year)
            results = [
                (candidate, self._poster_bytes(candidate.movie.poster_path))
                for candidate in candidates
            ]
        except CineFoldError as exc:
            self._events.put(("error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - never lose a worker silently
            self._events.put(("error", f"Unexpected error while searching: {exc}"))
        else:
            self._events.put(("results", results))

    def _poster_bytes(self, poster_path: str | None) -> bytes | None:
        url = poster_url(poster_path, POSTER_TMDB_SIZE)
        if url is None:
            return None
        try:
            return self._fetch_poster(url)
        except Exception:  # noqa: BLE001 - a missing thumbnail is not an error
            return None

    # -- id lookup ----------------------------------------------------------

    def _on_use_id(self) -> None:
        if self._closed or self._loading:
            return
        text = self.id_entry.get().strip()
        if not text:
            self._set_status(
                "Paste a show id or link first."
                if self._mode == "tv"
                else "Paste a movie id or link first.",
                error=True,
            )
            self.id_entry.focus_set()
            return
        self._set_loading(True)
        self._set_status(
            "Loading the show…" if self._mode == "tv" else "Loading the movie…"
        )
        threading.Thread(target=self._lookup_worker, args=(text,), daemon=True).start()
        self._start_polling()

    def _lookup_worker(self, text: str) -> None:
        try:
            candidate = self._lookup(text)
        except CineFoldError as exc:
            self._events.put(("error", str(exc)))
        except Exception as exc:  # noqa: BLE001 - never lose a worker silently
            self._events.put(("error", f"Unexpected error while loading the id: {exc}"))
        else:
            self._events.put(("candidate", candidate))

    # -- events -------------------------------------------------------------

    def _start_polling(self) -> None:
        self._pending += 1
        if self._pending == 1:
            self.after(80, self._poll_events)

    def _poll_events(self) -> None:
        if self._closed:
            return
        try:
            while True:
                event = self._events.get_nowait()
                self._pending = max(0, self._pending - 1)
                self._handle_event(event)
        except queue.Empty:
            pass
        if not self._closed and self._pending > 0:
            self.after(80, self._poll_events)

    def _handle_event(self, event: tuple) -> None:
        kind = event[0]
        self._set_loading(False)
        if kind == "results":
            self._show_results(event[1])
        elif kind == "candidate":
            self._choose(event[1])
        else:
            message = str(event[1])
            self._set_status(message, error=True)
            messagebox.showerror(f"{APP_DISPLAY_NAME}: change match", message, parent=self)

    # -- results ------------------------------------------------------------

    def _show_results(self, results: list[tuple[MatchCandidate, bytes | None]]) -> None:
        self._clear_results()
        if not results:
            self._set_status("No results. Try another spelling or clear the year.")
            ctk.CTkLabel(
                self.results,
                text="No results.",
                font=self._body,
                text_color=theme.MUTED,
            ).pack(padx=12, pady=24)
            return
        target = "show" if self._mode == "tv" else "movie"
        self._set_status(f"{len(results)} result(s). Pick the right {target}.")
        for candidate, data in results:
            self._add_card(candidate, data)

    def _clear_results(self) -> None:
        for child in self.results.winfo_children():
            child.destroy()
        self._images.clear()

    def _add_card(self, candidate: MatchCandidate, data: bytes | None) -> None:
        movie = candidate.movie
        card = ctk.CTkFrame(self.results, fg_color=theme.SURFACE_ALT, corner_radius=10)
        card.pack(fill="x", padx=4, pady=4)

        image = self._make_image(data)
        poster = ctk.CTkLabel(
            card,
            text="" if image is not None else "No poster",
            image=image,
            width=POSTER_SIZE[0],
            height=POSTER_SIZE[1],
            fg_color=theme.SURFACE,
            corner_radius=6,
            font=self._small,
            text_color=theme.MUTED,
            wraplength=POSTER_SIZE[0] - 8,
        )
        poster.pack(side="left", padx=(8, 10), pady=8)
        if image is not None:
            self._images.append(image)

        info = ctk.CTkFrame(card, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, pady=8)
        heading = f"{movie.title} ({movie.year})" if movie.year else movie.title
        ctk.CTkLabel(info, text=display_text(heading, 70), font=self._bold, anchor="w").pack(
            fill="x"
        )
        if self._mode == "tv":
            facts: list[str] = []
            countries = [country_label(code) for code in candidate.countries]
            facts.extend(code for code in countries if code)
            if candidate.seasons is not None:
                facts.append(f"{candidate.seasons} season(s)")
            details = [" · ".join(facts) if facts else "Origin and seasons unknown"]
        else:
            details = [candidate.director or "Director unknown"]
        if movie.original_title and movie.original_title != movie.title:
            details.append(movie.original_title)
        ctk.CTkLabel(
            info,
            text=display_text(" · ".join(details), 90),
            font=self._small,
            text_color=theme.MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))
        ctk.CTkLabel(
            info,
            text=(
                f"IMDb {movie.imdb_id}"
                if getattr(movie, "imdb_id", None)
                else f"TMDb id {movie.tmdb_id}"
            ),
            font=self._small,
            text_color=theme.FAINT,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        theme.primary_button(
            card, "Use this", lambda: self._choose(candidate), width=100, height=32
        ).pack(side="right", padx=10)

    def _make_image(self, data: bytes | None) -> ctk.CTkImage | None:
        if not data:
            return None
        try:
            with Image.open(io.BytesIO(data)) as opened:
                picture = opened.convert("RGB")
            return ctk.CTkImage(light_image=picture, dark_image=picture, size=POSTER_SIZE)
        except Exception:  # noqa: BLE001 - a broken thumbnail must not break the dialog
            return None

    # -- closing ------------------------------------------------------------

    def _choose(self, candidate: MatchCandidate) -> None:
        if self._chosen or self._closed:
            return
        self._chosen = True
        try:
            self._on_choose(candidate.movie, candidate.director)
        finally:
            self._close()

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_label.configure(
            text=display_text(text, 140),
            text_color=theme.DANGER if error else theme.MUTED,
        )

    def _set_loading(self, loading: bool) -> None:
        self._loading = loading
        state = "disabled" if loading else "normal"
        for widget in (self.search_button, self.id_button):
            widget.configure(state=state)

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(tk.TclError):
            self.grab_release()
        self.destroy()
