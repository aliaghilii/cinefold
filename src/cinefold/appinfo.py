"""Application identity.

This module is the only place where the application name and public metadata
are defined. Import from here instead of hardcoding the name, so the app can be
renamed in a single edit.
"""

from __future__ import annotations

APP_NAME = "CineFold"
APP_DISPLAY_NAME = "CineFold"
APP_VERSION = "0.3.0-dev"
APP_DESCRIPTION = (
    "Organize messy movie and TV files into clean folders named from online movie "
    "metadata, with the poster as the folder icon."
)
APP_AUTHOR = "Ali Aghili"
APP_REPOSITORY_URL = "https://github.com/aliaghilii/cinefold"
APP_ISSUES_URL = f"{APP_REPOSITORY_URL}/issues"
TMDB_ATTRIBUTION = "This product uses the TMDB API but is not endorsed or certified by TMDB."
CINEMETA_ATTRIBUTION = (
    "Metadata and posters come from Cinemeta, the metadata addon shipped with Stremio."
)
