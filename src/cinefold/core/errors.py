"""Exceptions shared by the CineFold core."""

from __future__ import annotations


class CineFoldError(Exception):
    """Base class for all errors raised by CineFold."""


class SettingsError(CineFoldError):
    """The settings file or a settings value is invalid."""


class ScanError(CineFoldError):
    """The folder to scan is missing or unreadable."""


class TmdbError(CineFoldError):
    """A TMDb request failed."""


class TmdbAuthError(TmdbError):
    """TMDb rejected the configured API key (or no key is configured)."""


class TmdbNotFoundError(TmdbError):
    """TMDb has no record for the requested movie id."""
