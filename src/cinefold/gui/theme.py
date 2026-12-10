"""Shared palette, fonts, and small widget helpers for the desktop UI.

One module owns the look of the app so the main window and the dialogs stay
consistent. Colours are dark-only: the window sets the dark appearance mode
before it is created.
"""

from __future__ import annotations

import contextlib

import customtkinter as ctk

#: Window background.
BG = "#0f1217"
#: Cards, table, and dialog panels.
SURFACE = "#171b22"
#: Inputs, chips, and raised rows.
SURFACE_ALT = "#1e232c"
#: Hover state of secondary controls.
SURFACE_HOVER = "#272d38"
#: Hairlines and card borders.
BORDER = "#2a313c"
#: Primary text.
TEXT = "#e8edf5"
#: Secondary text and hints.
MUTED = "#98a3b6"
#: Lowest-emphasis text.
FAINT = "#6d7788"

ACCENT = "#4d7cff"
ACCENT_HOVER = "#6b92ff"
ACCENT_SOFT = "#22315a"
SUCCESS = "#3ddc97"
WARNING = "#f2b544"
DANGER = "#ff6b6b"
SKIP = "#8892a3"
#: Show-group header band in the table.
GROUP_BG = "#1b2436"

FONT = "Segoe UI"

#: Tk wants plain tuples for ttk styles; CTk widgets want CTkFont.
TREE_FONT = (FONT, 10)
TREE_HEADING_FONT = (FONT, 9, "bold")


def font(size: int = 13, weight: str = "normal") -> ctk.CTkFont:
    """Return a CTkFont in the app typeface."""
    return ctk.CTkFont(family=FONT, size=size, weight=weight)


def card(parent: ctk.CTkBaseClass, **kwargs) -> ctk.CTkFrame:
    """Return a rounded surface panel with a hairline border."""
    options = {
        "fg_color": SURFACE,
        "corner_radius": 14,
        "border_width": 1,
        "border_color": BORDER,
    }
    options.update(kwargs)
    return ctk.CTkFrame(parent, **options)


def primary_button(
    parent: ctk.CTkBaseClass,
    text: str,
    command,
    *,
    width: int = 140,
    height: int = 34,
) -> ctk.CTkButton:
    """Return the one emphasized action on a row."""
    return ctk.CTkButton(
        parent,
        text=text,
        command=command,
        width=width,
        height=height,
        corner_radius=9,
        fg_color=ACCENT,
        hover_color=ACCENT_HOVER,
        text_color="#ffffff",
        font=font(12, "bold"),
    )


def secondary_button(
    parent: ctk.CTkBaseClass,
    text: str,
    command,
    *,
    width: int = 120,
    height: int = 32,
) -> ctk.CTkButton:
    """Return a quiet, outlined action button."""
    return ctk.CTkButton(
        parent,
        text=text,
        command=command,
        width=width,
        height=height,
        corner_radius=9,
        fg_color=SURFACE_ALT,
        hover_color=SURFACE_HOVER,
        text_color=TEXT,
        border_width=1,
        border_color=BORDER,
        font=font(12),
    )


def ghost_button(
    parent: ctk.CTkBaseClass,
    text: str,
    command,
    *,
    width: int = 90,
    height: int = 30,
) -> ctk.CTkButton:
    """Return a borderless, low-emphasis button for the header."""
    return ctk.CTkButton(
        parent,
        text=text,
        command=command,
        width=width,
        height=height,
        corner_radius=8,
        fg_color="transparent",
        hover_color=SURFACE_ALT,
        text_color=MUTED,
        font=font(12),
    )


def entry(
    parent: ctk.CTkBaseClass,
    *,
    width: int = 340,
    height: int = 36,
    placeholder: str = "",
    show: str | None = None,
    textvariable=None,
) -> ctk.CTkEntry:
    """Return a themed single-line input."""
    return ctk.CTkEntry(
        parent,
        width=width,
        height=height,
        corner_radius=9,
        border_width=1,
        border_color=BORDER,
        fg_color=SURFACE_ALT,
        text_color=TEXT,
        placeholder_text=placeholder,
        placeholder_text_color=FAINT,
        show=show,
        textvariable=textvariable,
        font=font(12),
    )


def menu(parent: ctk.CTkBaseClass, values: list[str], variable, *, width: int = 280):
    """Return a themed option menu."""
    return ctk.CTkOptionMenu(
        parent,
        values=values,
        variable=variable,
        width=width,
        height=32,
        corner_radius=9,
        fg_color=SURFACE_ALT,
        button_color=SURFACE_HOVER,
        button_hover_color=BORDER,
        text_color=TEXT,
        dropdown_fg_color=SURFACE_ALT,
        dropdown_hover_color=SURFACE_HOVER,
        dropdown_text_color=TEXT,
        font=font(12),
        dropdown_font=font(12),
    )


def track_scrollbar(frame: ctk.CTkScrollableFrame) -> None:
    """Hide a scrollable frame's bar until its content actually overflows.

    A visible full-height bar reads as a divider, so the CTk scrollbar is only
    shown while there is something to scroll.
    """
    canvas = getattr(frame, "_parent_canvas", None)
    bar = getattr(frame, "_scrollbar", None)
    if canvas is None or bar is None:
        return

    def on_scroll(first: str, last: str) -> None:
        bar.set(first, last)
        if float(first) <= 0.0 and float(last) >= 1.0:
            bar.grid_remove()
        else:
            bar.grid()

    with contextlib.suppress(Exception):
        canvas.configure(yscrollcommand=on_scroll)
        on_scroll("0.0", "1.0")


def section_label(parent: ctk.CTkBaseClass, text: str) -> ctk.CTkLabel:
    """Return a small uppercase-ish section heading."""
    return ctk.CTkLabel(
        parent,
        text=text,
        font=font(12, "bold"),
        text_color=TEXT,
        anchor="w",
    )


def hint(parent: ctk.CTkBaseClass, text: str, *, wrap: int = 0) -> ctk.CTkLabel:
    """Return a muted helper line."""
    return ctk.CTkLabel(
        parent,
        text=text,
        font=font(11),
        text_color=FAINT,
        anchor="w",
        justify="left",
        wraplength=wrap,
    )
