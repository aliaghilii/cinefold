"""A small picker for the TMDb candidates a plan row already carries.

The planner stores the top candidates on each action, so switching a match is
a single click and never needs a new search. Poster thumbnails download on a
worker thread; the window stays responsive and closes cleanly.
"""

from __future__ import annotations

import contextlib
import io
import queue
import threading
import tkinter as tk
from collections.abc import Callable
from typing import Any

import customtkinter as ctk
from PIL import Image

from cinefold.appinfo import APP_DISPLAY_NAME
from cinefold.core.shows import country_label
from cinefold.core.tmdb import poster_url
from cinefold.gui import theme
from cinefold.gui.match_dialog import POSTER_SIZE, POSTER_TMDB_SIZE, _download_poster
from cinefold.gui.text import display_text

#: ``candidate -> None``; called when the user picks a candidate.
ChooseCandidate = Callable[[dict[str, Any]], None]


class AlternativesDialog(ctk.CTkToplevel):
    """Show the top TMDb candidates for one row or show group."""

    def __init__(
        self,
        master: ctk.CTk,
        *,
        candidates: list[dict[str, Any]],
        title: str,
        mode: str = "movie",
        on_choose: ChooseCandidate,
        fetch_poster: Callable[[str], bytes] | None = None,
    ) -> None:
        super().__init__(master)
        self.title(f"{APP_DISPLAY_NAME}: alternatives")
        self.geometry("760x640")
        self.minsize(600, 420)
        self.transient(master)
        self.configure(fg_color=theme.BG)

        self._candidates = list(candidates)
        self._mode = "tv" if mode == "tv" else "movie"
        self._on_choose = on_choose
        self._fetch_poster = fetch_poster or _download_poster
        self._events: queue.Queue[tuple[int, bytes | None]] = queue.Queue()
        self._images: list[ctk.CTkImage] = []
        self._cards: dict[int, ctk.CTkFrame] = {}
        self._pending = len(self._candidates)
        self._closed = False
        self._chosen = False

        self._small = theme.font(11)
        self._body = theme.font(12)
        self._bold = theme.font(14, "bold")

        body = ctk.CTkFrame(self, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=18, pady=(14, 12))
        ctk.CTkLabel(
            body,
            text=display_text(f"Alternatives for {title}", 100),
            font=self._bold,
            anchor="w",
        ).pack(fill="x", pady=(0, 8))
        ctk.CTkLabel(
            body,
            text=(
                "Picking a show alternative re-plans every episode in the group. "
                "Nothing is written until you press Apply."
            ),
            font=self._small,
            text_color=theme.MUTED,
            anchor="w",
        ).pack(fill="x", pady=(0, 10))

        self.results = ctk.CTkScrollableFrame(
            body,
            fg_color=theme.SURFACE,
            scrollbar_button_color=theme.BORDER,
            scrollbar_button_hover_color=theme.SURFACE_HOVER,
        )
        self.results.pack(fill="both", expand=True)
        self.results.grid_columnconfigure(0, weight=1)
        theme.track_scrollbar(self.results)

        buttons = ctk.CTkFrame(self, fg_color="transparent")
        buttons.pack(fill="x", padx=18, pady=(0, 14))
        theme.secondary_button(buttons, "Close", self._close, width=110).pack(side="right")

        for index, candidate in enumerate(self._candidates):
            self._add_card(index, candidate)
        self.bind("<Escape>", lambda _event: self._close())
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(150, self._grab)
        if self._pending:
            threading.Thread(target=self._poster_worker, daemon=True).start()
            self.after(80, self._poll_posters)

    def _grab(self) -> None:
        try:
            self.grab_set()
        except tk.TclError:
            return

    # -- poster loading -----------------------------------------------------

    def _poster_worker(self) -> None:
        for index, candidate in enumerate(self._candidates):
            url = poster_url(candidate.get("poster_path"), POSTER_TMDB_SIZE)
            data = None
            if url is not None:
                try:
                    data = self._fetch_poster(url)
                except Exception:  # noqa: BLE001 - a thumbnail is never required
                    data = None
            self._events.put((index, data))

    def _poll_posters(self) -> None:
        if self._closed:
            return
        try:
            while True:
                index, data = self._events.get_nowait()
                self._attach_poster(index, data)
                self._pending = max(0, self._pending - 1)
        except queue.Empty:
            pass
        if not self._closed and self._pending > 0:
            self.after(80, self._poll_posters)

    def _attach_poster(self, index: int, data: bytes | None) -> None:
        card = self._cards.get(index)
        if card is None:
            return
        image = self._make_image(data)
        if image is None:
            return
        self._images.append(image)
        label = getattr(card, "_poster_label", None)
        if label is not None:
            label.configure(image=image, text="")

    def _make_image(self, data: bytes | None) -> ctk.CTkImage | None:
        if not data:
            return None
        try:
            with Image.open(io.BytesIO(data)) as opened:
                picture = opened.convert("RGB")
            return ctk.CTkImage(light_image=picture, dark_image=picture, size=POSTER_SIZE)
        except Exception:  # noqa: BLE001 - a broken thumbnail must not break the list
            return None

    # -- cards --------------------------------------------------------------

    def _add_card(self, index: int, candidate: dict[str, Any]) -> None:
        card = ctk.CTkFrame(self.results, fg_color=theme.SURFACE_ALT, corner_radius=10)
        card.pack(fill="x", padx=4, pady=4)
        self._cards[index] = card

        poster = ctk.CTkLabel(
            card,
            text="…",
            width=POSTER_SIZE[0],
            height=POSTER_SIZE[1],
            fg_color=theme.SURFACE,
            corner_radius=6,
            font=self._small,
            text_color=theme.MUTED,
        )
        poster.pack(side="left", padx=(8, 10), pady=8)
        card._poster_label = poster  # type: ignore[attr-defined]

        info = ctk.CTkFrame(card, fg_color="transparent")
        info.pack(side="left", fill="both", expand=True, pady=8)
        year = candidate.get("year")
        heading = (
            f"{candidate.get('title', '?')} ({year})" if year else str(candidate.get("title", "?"))
        )
        ctk.CTkLabel(info, text=display_text(heading, 70), font=self._bold, anchor="w").pack(
            fill="x"
        )

        facts: list[str] = []
        director = candidate.get("director")
        if director:
            facts.append(str(director))
        countries = [country_label(code) for code in candidate.get("countries") or []]
        facts.extend(code for code in countries if code)
        runtime = candidate.get("runtime")
        if runtime:
            facts.append(f"{runtime} min")
        seasons = candidate.get("seasons")
        if seasons is not None:
            facts.append(f"{seasons} season(s)")
        ctk.CTkLabel(
            info,
            text=display_text(" · ".join(facts) or "Country, director, and runtime unknown", 90),
            font=self._small,
            text_color=theme.MUTED,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))
        score = candidate.get("score")
        footer = (
            f"IMDb {candidate['imdb_id']}"
            if candidate.get("imdb_id")
            else f"TMDb id {candidate.get('tmdb_id')}"
        )
        if isinstance(score, int | float):
            footer += f" · score {score:.2f}"
        ctk.CTkLabel(
            info,
            text=footer,
            font=self._small,
            text_color=theme.FAINT,
            anchor="w",
        ).pack(fill="x", pady=(2, 0))

        theme.primary_button(
            card, "Use this", lambda: self._choose(candidate), width=100, height=32
        ).pack(side="right", padx=10)

    # -- closing ------------------------------------------------------------

    def _choose(self, candidate: dict[str, Any]) -> None:
        if self._chosen or self._closed:
            return
        self._chosen = True
        try:
            self._on_choose(candidate)
        finally:
            self._close()

    def _close(self) -> None:
        if self._closed:
            return
        self._closed = True
        with contextlib.suppress(tk.TclError):
            self.grab_release()
        self.destroy()
