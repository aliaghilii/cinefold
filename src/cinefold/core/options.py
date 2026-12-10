"""What CineFold is allowed to do, as independent switches.

Every switch defaults to on. The switches are persisted with the rest of the
settings and are read by the planner, so a disabled kind of action is simply
not planned. ``separate_library`` routes loose items under Movies/TV Shows
roots; ``reorganize_existing`` additionally allows moving already organized
items, and defaults to off.
"""

from __future__ import annotations

from dataclasses import dataclass, fields
from enum import StrEnum
from typing import Any

from cinefold.core.infopage import INFO_FILE_NAME

__all__ = [
    "ActionOptions",
    "OptionsPreset",
    "PRESET_LABELS",
    "PRESET_NAMES",
]

#: The switches, in the order they are shown in the settings panel.
SWITCH_LABELS: dict[str, str] = {
    "move": "Move into organized folders",
    "rename": "Rename files (video + subtitles)",
    "icons": "Set folder icons",
    "subtitles": "Move/rename subtitles with their video",
    "quality_tag": "Add quality tag to file names",
    "separate_library": "Separate Movies and TV Shows",
    "info_page": f"Write an info page ({INFO_FILE_NAME}) in each folder",
    "reorganize_existing": "Reorganize existing (move already organized items)",
}

#: The switch keys, in display order.
SWITCH_KEYS: tuple[str, ...] = tuple(SWITCH_LABELS)


class OptionsPreset(StrEnum):
    """Named combinations of the switches."""

    EVERYTHING = "everything"
    ICONS_ONLY = "icons"
    RENAME_ONLY = "rename"
    MOVE_ONLY = "move"
    CUSTOM = "custom"

    @property
    def label(self) -> str:
        """Return the human label shown in the GUI and the CLI."""
        return PRESET_LABELS[self.value]


#: Preset display labels, keyed by preset value.
PRESET_LABELS: dict[str, str] = {
    OptionsPreset.EVERYTHING.value: "Everything (recommended)",
    OptionsPreset.ICONS_ONLY.value: "Only icons",
    OptionsPreset.RENAME_ONLY.value: "Only rename",
    OptionsPreset.MOVE_ONLY.value: "Only move",
    OptionsPreset.CUSTOM.value: "Custom",
}

#: Presets a user may pick explicitly (``custom`` is derived, never chosen).
PRESET_NAMES: tuple[str, ...] = (
    OptionsPreset.EVERYTHING.value,
    OptionsPreset.ICONS_ONLY.value,
    OptionsPreset.RENAME_ONLY.value,
    OptionsPreset.MOVE_ONLY.value,
)


@dataclass
class ActionOptions:
    """The independent switches behind "what should CineFold do"."""

    move: bool = True
    rename: bool = True
    icons: bool = True
    subtitles: bool = True
    quality_tag: bool = True
    separate_library: bool = True
    #: Opt-in: writes CineFold.html + poster into each organized folder.
    info_page: bool = False
    reorganize_existing: bool = False

    def to_dict(self) -> dict[str, bool]:
        """Return the switches as a plain JSON-ready mapping."""
        return {field.name: bool(getattr(self, field.name)) for field in fields(self)}

    @classmethod
    def from_mapping(cls, raw: Any) -> ActionOptions:
        """Build options from a mapping, ignoring unknown or non-bool values."""
        options = cls()
        if not isinstance(raw, dict):
            return options
        for field in fields(cls):
            value = raw.get(field.name)
            if isinstance(value, bool):
                setattr(options, field.name, value)
        return options

    @classmethod
    def for_preset(cls, preset: str) -> ActionOptions:
        """Return the switches of a named preset (``custom`` returns defaults)."""
        normalized = str(preset).strip().casefold()
        if normalized == OptionsPreset.ICONS_ONLY.value:
            return cls(
                move=False,
                rename=False,
                icons=True,
                subtitles=False,
                quality_tag=False,
                separate_library=False,
                info_page=False,
                reorganize_existing=False,
            )
        if normalized == OptionsPreset.RENAME_ONLY.value:
            return cls(
                move=False,
                rename=True,
                icons=False,
                subtitles=True,
                quality_tag=True,
                separate_library=False,
                info_page=False,
                reorganize_existing=False,
            )
        if normalized == OptionsPreset.MOVE_ONLY.value:
            return cls(
                move=True,
                rename=False,
                icons=False,
                subtitles=True,
                quality_tag=False,
                separate_library=False,
                info_page=False,
                reorganize_existing=False,
            )
        return cls()

    def preset(self) -> OptionsPreset:
        """Return the preset this combination matches, or ``custom``."""
        for name in PRESET_NAMES:
            if self == ActionOptions.for_preset(name):
                return OptionsPreset(name)
        return OptionsPreset.CUSTOM

    def with_switch(self, switch: str, enabled: bool) -> ActionOptions:
        """Return a copy with one switch changed (unknown names are ignored)."""
        if switch not in SWITCH_LABELS:
            return self
        data = self.to_dict()
        data[switch] = bool(enabled)
        return ActionOptions.from_mapping(data)

    def with_preset(self, preset: str) -> ActionOptions:
        """Return the switches for *preset* (``custom`` keeps the current ones)."""
        if str(preset).strip().casefold() == OptionsPreset.CUSTOM.value:
            return ActionOptions.from_mapping(self.to_dict())
        return ActionOptions.for_preset(preset)

    def enabled_summary(self) -> str:
        """Return a short comma-separated list of the enabled switches."""
        enabled = [label for key, label in SWITCH_LABELS.items() if getattr(self, key)]
        return ", ".join(enabled) if enabled else "nothing"
