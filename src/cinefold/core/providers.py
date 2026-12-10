"""Pick the metadata provider and build its client.

Cinemeta is the default: it needs no API key, answers from a CDN, and is
reachable from networks where TMDb is blocked. TMDb stays available for users
who already have a key and prefer its localized titles.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from cinefold.core.cinemeta import CinemetaClient
from cinefold.core.errors import TmdbAuthError
from cinefold.core.settings import (
    PROVIDER_CINEMETA,
    PROVIDER_LABELS,
    PROVIDER_NAMES,
    PROVIDER_TMDB,
    normalize_provider,
)
from cinefold.core.tmdb import TmdbClient

__all__ = [
    "PROVIDER_CINEMETA",
    "PROVIDER_LABELS",
    "PROVIDER_NAMES",
    "PROVIDER_TMDB",
    "client_is_ready",
    "create_client",
    "provider_label",
    "provider_name",
]


def provider_name(settings: Any) -> str:
    """Return the provider configured in *settings* (Cinemeta when unset)."""
    return normalize_provider(getattr(settings, "provider", PROVIDER_CINEMETA))


def provider_label(settings: Any) -> str:
    """Return the short display label of the configured provider."""
    return PROVIDER_LABELS.get(provider_name(settings), PROVIDER_LABELS[PROVIDER_CINEMETA])


def create_client(
    settings: Any,
    *,
    cache_dir: Path | None = None,
    session: Any = None,
) -> TmdbClient | CinemetaClient:
    """Build the client for the provider in *settings*.

    Cinemeta ignores the API key and the language setting. TMDb keeps its own
    client, cache, and key handling, so a user with a key loses nothing.
    """
    if provider_name(settings) == PROVIDER_TMDB:
        return TmdbClient(
            getattr(settings, "tmdb_api_key", ""),
            language=getattr(settings, "language", "en-US") or "en-US",
        )
    return CinemetaClient(cache_dir=cache_dir, session=session)


def client_is_ready(settings: Any) -> tuple[bool, str]:
    """Return ``(ready, message)`` without touching the network.

    Only TMDb needs a key. The message is meant to be shown to the user when
    ``ready`` is False.
    """
    if provider_name(settings) != PROVIDER_TMDB:
        return True, ""
    if str(getattr(settings, "tmdb_api_key", "") or "").strip():
        return True, ""
    return False, (
        "The TMDb provider needs a free API key.\n"
        "Add one in Settings, choose Cinemeta (no key needed), or run:\n"
        "  cinefold config set-key"
    )


def require_ready(settings: Any) -> None:
    """Raise :class:`TmdbAuthError` when the configured provider cannot run."""
    ready, message = client_is_ready(settings)
    if not ready:
        raise TmdbAuthError(message)
