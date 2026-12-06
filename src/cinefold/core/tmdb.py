"""TMDb API v3 client with an on-disk cache and retry/backoff.

Only the endpoints CineFold needs are implemented: movie search and movie
credits (for the director). Responses are cached in the user's config folder
so previews stay fast and work offline after the first lookup.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests

from cinefold.core.errors import TmdbAuthError, TmdbError, TmdbNotFoundError
from cinefold.core.models import TmdbMovie
from cinefold.core.settings import config_dir

BASE_URL = "https://api.themoviedb.org/3"
IMAGE_BASE_URL = "https://image.tmdb.org/t/p"
CACHE_TTL_SECONDS = 30 * 24 * 60 * 60


def poster_url(poster_path: str | None, size: str = "w500") -> str | None:
    """Build a full image URL for a TMDb ``poster_path``."""
    if not poster_path:
        return None
    return f"{IMAGE_BASE_URL}/{size}{poster_path}"


class TmdbClient:
    """Small TMDb client.

    Parameters are injectable so tests can use a fake session instead of the
    network, and a temporary cache folder instead of the real profile.
    """

    def __init__(
        self,
        api_key: str,
        *,
        language: str = "en-US",
        cache_dir: Path | None = None,
        session: requests.Session | None = None,
        timeout: float = 15.0,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.api_key = (api_key or "").strip()
        self.language = language or "en-US"
        self.cache_dir = (
            Path(cache_dir) if cache_dir is not None else config_dir() / "cache" / "tmdb"
        )
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep

    # -- public API ---------------------------------------------------------

    def search_movies(self, title: str, year: int | None = None) -> list[TmdbMovie]:
        """Search TMDb for *title*, optionally restricted to *year*."""
        params: dict[str, str] = {
            "query": title,
            "include_adult": "false",
            "language": self.language,
        }
        if year is not None:
            params["year"] = str(year)
        payload = self._request("/search/movie", params)
        results = payload.get("results")
        if not isinstance(results, list):
            return []
        movies = [self._to_movie(item) for item in results if isinstance(item, dict)]
        return [movie for movie in movies if movie is not None]

    def get_movie(self, movie_id: int) -> TmdbMovie:
        """Return the TMDb record for *movie_id* (used by manual matching)."""
        payload = self._request(f"/movie/{int(movie_id)}", {})
        movie = self._to_movie(payload)
        if movie is None:
            raise TmdbError("TMDb returned an unexpected movie record.")
        return movie

    def get_director(self, movie_id: int) -> str | None:
        """Return the first credited director for *movie_id*, if any."""
        payload = self._request(f"/movie/{movie_id}/credits", {})
        crew = payload.get("crew")
        if not isinstance(crew, list):
            return None
        for member in crew:
            if isinstance(member, dict) and member.get("job") == "Director":
                name = member.get("name")
                if isinstance(name, str) and name.strip():
                    return name.strip()
        return None

    # -- internals ----------------------------------------------------------

    @staticmethod
    def _to_movie(item: dict[str, Any]) -> TmdbMovie | None:
        movie_id = item.get("id")
        if not isinstance(movie_id, int):
            return None
        title = item.get("title") or item.get("original_title") or ""
        release_date = item.get("release_date") or ""
        year = None
        if isinstance(release_date, str) and len(release_date) >= 4 and release_date[:4].isdigit():
            year = int(release_date[:4])
        vote = item.get("vote_average")
        return TmdbMovie(
            tmdb_id=movie_id,
            title=str(title),
            original_title=item.get("original_title") or None,
            year=year,
            poster_path=item.get("poster_path") or None,
            vote_average=float(vote) if isinstance(vote, int | float) else None,
        )

    @staticmethod
    def _is_bearer_token(api_key: str) -> bool:
        return api_key.count(".") == 2 or len(api_key) > 40

    def _request(self, path: str, params: dict[str, str]) -> dict[str, Any]:
        if not self.api_key:
            raise TmdbAuthError(
                "No TMDb API key is configured. Add one with `cinefold config set-key`."
            )
        cache_file = self.cache_dir / self._cache_name(path, params)
        cached = self._read_cache(cache_file)
        if cached is not None:
            return cached

        url = f"{BASE_URL}{path}"
        headers = {"Accept": "application/json"}
        request_params = dict(params)
        if self._is_bearer_token(self.api_key):
            headers["Authorization"] = f"Bearer {self.api_key}"
        else:
            request_params["api_key"] = self.api_key

        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    url, params=request_params, headers=headers, timeout=self.timeout
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                if attempt < self.max_retries:
                    self._sleep(2**attempt)
                    continue
                raise TmdbError(f"Could not reach TMDb: {last_error}") from exc

            status = response.status_code
            if status == 401:
                raise TmdbAuthError("TMDb rejected the API key. Check it in Settings.")
            if status == 429:
                if attempt < self.max_retries:
                    self._sleep(self._retry_delay(response, attempt))
                    continue
                raise TmdbError("TMDb rate limit reached. Try again later.")
            if status >= 500:
                last_error = f"HTTP {status}"
                if attempt < self.max_retries:
                    self._sleep(2**attempt)
                    continue
                raise TmdbError(f"TMDb is unavailable (HTTP {status}).")
            if status >= 400:
                if status == 404:
                    raise TmdbNotFoundError("TMDb could not find that movie.")
                raise TmdbError(f"TMDb request failed with HTTP {status}.")

            try:
                payload = response.json()
            except ValueError as exc:
                raise TmdbError("TMDb returned an invalid response.") from exc
            if not isinstance(payload, dict):
                raise TmdbError("TMDb returned an unexpected response.")
            self._write_cache(cache_file, payload)
            return payload

        raise TmdbError(f"TMDb request failed: {last_error}")

    @staticmethod
    def _cache_name(path: str, params: dict[str, str]) -> str:
        material = path + "?" + urlencode(sorted(params.items()))
        return hashlib.sha256(material.encode("utf-8")).hexdigest() + ".json"

    @staticmethod
    def _retry_delay(response: Any, attempt: int) -> float:
        retry_after = getattr(response, "headers", {}).get("Retry-After")
        try:
            return max(0.0, float(retry_after))
        except (TypeError, ValueError):
            return float(2**attempt)

    def _read_cache(self, cache_file: Path) -> dict[str, Any] | None:
        try:
            raw = json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(raw, dict):
            return None
        fetched_at = raw.get("fetched_at")
        payload = raw.get("payload")
        if not isinstance(fetched_at, int | float) or not isinstance(payload, dict):
            return None
        if time.time() - float(fetched_at) > CACHE_TTL_SECONDS:
            return None
        return payload

    def _write_cache(self, cache_file: Path, payload: dict[str, Any]) -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            text = json.dumps({"fetched_at": time.time(), "payload": payload}, ensure_ascii=False)
            fd, tmp_name = tempfile.mkstemp(dir=str(self.cache_dir), prefix="tmdb-", suffix=".tmp")
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            os.replace(tmp_name, cache_file)
        except OSError:
            # The cache is an optimisation; failing to write it must not fail a run.
            return
