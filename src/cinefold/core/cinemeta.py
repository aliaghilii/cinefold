"""Cinemeta metadata client: keyless movie and TV lookups.

Cinemeta is the metadata addon that ships with Stremio. It needs no API key,
answers from a CDN, and is reachable from networks where TMDb is blocked. This
module adapts its responses to the same records the planner already uses
(:class:`~cinefold.core.models.TmdbMovie`, ``TmdbShow``, ``TmdbSeason``), so
the rest of CineFold does not care which provider answered.

Cinemeta is keyed on IMDb ids, so ``tmdb_id`` carries the numeric part of the
IMDb id (``tt0068646`` -> ``68646``). That keeps the existing dedupe and detail
caches working unchanged; :attr:`TmdbMovie.imdb_id` keeps the exact string.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode

import requests

from cinefold.core.errors import TmdbError, TmdbNotFoundError
from cinefold.core.models import TmdbEpisode, TmdbMovie, TmdbSeason, TmdbShow
from cinefold.core.settings import config_dir

BASE_URL = "https://v3-cinemeta.strem.io"
CACHE_TTL_SECONDS = 30 * 24 * 60 * 60

#: Cinemeta returns poster URLs; ask for the 500x750 variant instead of 300x450.
_POSTER_SIZES = ("/poster/small/", "/poster/medium/")

#: Country names Cinemeta uses, mapped to the two-letter codes CineFold scores.
COUNTRIES = {
    "united states": "US",
    "united states of america": "US",
    "usa": "US",
    "united kingdom": "GB",
    "great britain": "GB",
    "uk": "GB",
    "england": "GB",
    "canada": "CA",
    "australia": "AU",
    "new zealand": "NZ",
    "ireland": "IE",
    "france": "FR",
    "germany": "DE",
    "west germany": "DE",
    "italy": "IT",
    "spain": "ES",
    "portugal": "PT",
    "japan": "JP",
    "south korea": "KR",
    "korea": "KR",
    "north korea": "KP",
    "india": "IN",
    "iran": "IR",
    "sweden": "SE",
    "denmark": "DK",
    "norway": "NO",
    "finland": "FI",
    "netherlands": "NL",
    "belgium": "BE",
    "switzerland": "CH",
    "austria": "AT",
    "poland": "PL",
    "czech republic": "CZ",
    "czechia": "CZ",
    "hungary": "HU",
    "romania": "RO",
    "greece": "GR",
    "turkey": "TR",
    "russia": "RU",
    "soviet union": "SU",
    "ukraine": "UA",
    "china": "CN",
    "hong kong": "HK",
    "taiwan": "TW",
    "thailand": "TH",
    "vietnam": "VN",
    "indonesia": "ID",
    "malaysia": "MY",
    "philippines": "PH",
    "singapore": "SG",
    "pakistan": "PK",
    "afghanistan": "AF",
    "iraq": "IQ",
    "israel": "IL",
    "egypt": "EG",
    "morocco": "MA",
    "south africa": "ZA",
    "nigeria": "NG",
    "brazil": "BR",
    "mexico": "MX",
    "argentina": "AR",
    "chile": "CL",
    "colombia": "CO",
    "peru": "PE",
    "uruguay": "UY",
    "venezuela": "VE",
    "cuba": "CU",
}

_IMDB_DIGITS = re.compile(r"\d+")


def imdb_id_for(movie_id: int) -> str:
    """Return the IMDb id for the numeric id CineFold stores (``137523``)."""
    return f"tt{int(movie_id):07d}"


def id_for_imdb(imdb_id: str) -> int:
    """Return the numeric id CineFold stores for *imdb_id* (``tt0137523``)."""
    digits = _IMDB_DIGITS.findall(imdb_id or "")
    return int(digits[0]) if digits else 0


def _year(value: Any) -> int | None:
    """Read a year from ``"1972"``, ``"2005–2013"`` or ``1972``."""
    text = str(value or "").strip()
    if len(text) >= 4 and text[:4].isdigit():
        return int(text[:4])
    return None


def _runtime(value: Any) -> int | None:
    """Read minutes from Cinemeta's ``"175 min"``."""
    digits = _IMDB_DIGITS.findall(str(value or ""))
    try:
        minutes = int(digits[0])
    except (IndexError, ValueError):
        return None
    return minutes if minutes > 0 else None


def _countries(value: Any) -> tuple[str, ...]:
    """Map Cinemeta's country names to two-letter codes."""
    if isinstance(value, str):
        names = re.split(r"[,/]| and ", value)
    elif isinstance(value, list | tuple):
        names = [str(item) for item in value]
    else:
        return ()
    codes: list[str] = []
    for name in names:
        code = COUNTRIES.get(str(name).strip().casefold())
        if code and code not in codes:
            codes.append(code)
    return tuple(codes)


def _poster(value: Any) -> str | None:
    """Return a larger variant of a Cinemeta poster URL."""
    url = str(value or "").strip()
    if not url:
        return None
    old, new = _POSTER_SIZES
    return url.replace(old, new) if old in url else url


def _text_list(value: Any) -> list[str]:
    """Normalise a Cinemeta string-or-list field into a list of strings."""
    if isinstance(value, str):
        items: list[Any] = re.split(r"[,/]", value)
    elif isinstance(value, list | tuple):
        items = list(value)
    else:
        return []
    result: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip() and item.strip() not in result:
            result.append(item.strip())
    return result


def _first_name(value: Any) -> str | None:
    names = _text_list(value)
    return names[0] if names else None


def _exact_imdb_id(meta: dict[str, Any], fallback: str) -> str:
    for key in ("imdb_id", "id"):
        value = meta.get(key)
        if isinstance(value, str) and value.startswith("tt"):
            return value
    return fallback


class CinemetaClient:
    """Small Cinemeta client with an on-disk cache and retry/backoff.

    Parameters are injectable so tests can use a fake session instead of the
    network, and a temporary cache folder instead of the real profile.
    """

    def __init__(
        self,
        *,
        cache_dir: Path | None = None,
        session: requests.Session | None = None,
        timeout: float = 20.0,
        max_retries: int = 3,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.cache_dir = (
            Path(cache_dir) if cache_dir is not None else config_dir() / "cache" / "cinemeta"
        )
        self.session = session if session is not None else requests.Session()
        self.timeout = timeout
        self.max_retries = max_retries
        self._sleep = sleep
        self._meta_cache: dict[tuple[str, str], dict[str, Any]] = {}
        #: Exact IMDb ids seen so far, so odd ids round-trip without guessing.
        self._imdb_ids: dict[int, str] = {}

    # -- public API ---------------------------------------------------------

    def search_movies(self, title: str, year: int | None = None) -> list[TmdbMovie]:
        """Search Cinemeta for *title*, optionally restricted to *year*."""
        return [item for item in self._search("movie", title, year) if isinstance(item, TmdbMovie)]

    def get_movie(self, movie_id: int) -> TmdbMovie:
        """Return the Cinemeta record for *movie_id* (used by manual matching)."""
        imdb_id = self._id_for(movie_id)
        meta = self._meta("movie", imdb_id)
        if not meta.get("name"):
            raise TmdbNotFoundError(f"Cinemeta has no movie with id {imdb_id}.")
        rating = meta.get("imdbRating")
        try:
            vote = float(rating)
        except (TypeError, ValueError):
            vote = None
        imdb_id = _exact_imdb_id(meta, imdb_id)
        self._remember(movie_id, imdb_id)
        return TmdbMovie(
            tmdb_id=movie_id,
            title=str(meta.get("name") or ""),
            original_title=None,
            year=_year(meta.get("year") or meta.get("releaseInfo")),
            poster_path=_poster(meta.get("poster")),
            vote_average=vote,
            runtime=_runtime(meta.get("runtime")),
            countries=_countries(meta.get("country")),
            alternative_titles=(),
            imdb_id=imdb_id,
        )

    def get_director(self, movie_id: int) -> str | None:
        """Return the first credited director for *movie_id*, if any."""
        directors = self._meta("movie", self._id_for(movie_id)).get("director")
        if isinstance(directors, str):
            directors = [directors]
        if not isinstance(directors, list):
            return None
        for name in directors:
            if isinstance(name, str) and name.strip():
                return name.strip()
        return None

    def get_alternative_titles(self, movie_id: int) -> tuple[str, ...]:
        """Cinemeta has no alternative-title list; keep the interface uniform."""
        return ()

    def get_info(self, kind: str, item_id: int, language: str | None = None) -> dict[str, Any]:
        """Return the details the info page needs (Cinemeta text is English only)."""
        media_kind = "series" if str(kind).casefold() in {"show", "series", "tv"} else "movie"
        meta = self._meta(media_kind, self._id_for(item_id))
        if not meta.get("name"):
            return {}
        rating = meta.get("imdbRating")
        try:
            rating_value = float(rating)
        except (TypeError, ValueError):
            rating_value = None
        seasons: list[dict[str, Any]] = []
        if media_kind == "series":
            grouped: dict[int, list[dict[str, Any]]] = {}
            for video in meta.get("videos") or []:
                if not isinstance(video, dict):
                    continue
                try:
                    season_number = int(video.get("season"))
                    episode_number = int(video.get("number"))
                except (TypeError, ValueError):
                    continue
                if season_number <= 0:
                    continue
                name = video.get("name")
                episode_title = str(name).strip() if isinstance(name, str) else ""
                grouped.setdefault(season_number, []).append(
                    {"number": episode_number, "title": episode_title}
                )
            for season_number in sorted(grouped):
                episodes = sorted(grouped[season_number], key=lambda item: item["number"])
                seasons.append(
                    {
                        "season": season_number,
                        "episode_count": len(episodes),
                        "episodes": episodes,
                    }
                )
        return {
            "kind": "show" if media_kind == "series" else "movie",
            "title": str(meta.get("name") or ""),
            "year": _year(meta.get("year") or meta.get("releaseInfo")),
            "runtime": _runtime(meta.get("runtime")),
            "genres": _text_list(meta.get("genre")),
            "rating": rating_value,
            "plot": str(meta.get("description") or "").strip(),
            "director": _first_name(meta.get("director")),
            "cast": _text_list(meta.get("cast"))[:10],
            "countries": _text_list(meta.get("country")),
            "poster_url": _poster(meta.get("poster")),
            "imdb_id": _exact_imdb_id(meta, self._id_for(item_id)),
            "source": "Cinemeta",
            "language": "en-US",
            "seasons": seasons,
        }

    def search_tv(self, title: str, year: int | None = None) -> list[TmdbShow]:
        """Search Cinemeta for a TV show, optionally by first air year."""
        return [item for item in self._search("series", title, year) if isinstance(item, TmdbShow)]

    def get_tv(self, show_id: int) -> TmdbShow:
        """Return the Cinemeta record for one TV show, including its seasons."""
        imdb_id = self._id_for(show_id)
        meta = self._meta("series", imdb_id)
        if not meta.get("name"):
            raise TmdbNotFoundError(f"Cinemeta has no series with id {imdb_id}.")
        rating = meta.get("imdbRating")
        try:
            vote = float(rating)
        except (TypeError, ValueError):
            vote = None
        seasons = {
            int(video["season"])
            for video in meta.get("videos") or []
            if isinstance(video, dict)
            and isinstance(video.get("season"), int | float)
            and int(video["season"]) > 0
        }
        exact = _exact_imdb_id(meta, imdb_id)
        self._remember(show_id, exact)
        return TmdbShow(
            tmdb_id=show_id,
            title=str(meta.get("name") or ""),
            original_title=None,
            year=_year(meta.get("year") or meta.get("releaseInfo")),
            poster_path=_poster(meta.get("poster")),
            vote_average=vote,
            countries=_countries(meta.get("country")),
            seasons=len(seasons) or None,
            alternative_titles=(),
            imdb_id=exact,
        )

    def get_season(self, show_id: int, season_number: int) -> TmdbSeason:
        """Return one season of a TV show, with its episodes and poster."""
        meta = self._meta("series", self._id_for(show_id))
        episodes: list[TmdbEpisode] = []
        for video in meta.get("videos") or []:
            if not isinstance(video, dict):
                continue
            try:
                number = int(video.get("season"))
                episode = int(video.get("number"))
            except (TypeError, ValueError):
                continue
            if number != int(season_number):
                continue
            name = video.get("name")
            episodes.append(
                TmdbEpisode(
                    season=number,
                    episode=episode,
                    title=str(name).strip() if isinstance(name, str) and name.strip() else None,
                )
            )
        episodes.sort(key=lambda item: item.episode)
        return TmdbSeason(
            season_number=int(season_number),
            # Cinemeta has no per-season poster; the show poster is used instead.
            poster_path=None,
            episodes=episodes,
        )

    # -- internals ----------------------------------------------------------

    def _remember(self, movie_id: int, imdb_id: str) -> None:
        if imdb_id.startswith("tt"):
            self._imdb_ids[int(movie_id)] = imdb_id

    def _search(self, kind: str, title: str, year: int | None) -> list[Any]:
        query = (title or "").strip()
        if not query:
            return []
        path = f"/catalog/{kind}/top/search={quote(query, safe='')}.json"
        payload = self._request(path)
        metas = payload.get("metas")
        if not isinstance(metas, list):
            return []
        results: list[Any] = []
        seen: set[str] = set()
        for meta in metas:
            if not isinstance(meta, dict):
                continue
            imdb_id = _exact_imdb_id(meta, "")
            if not imdb_id or imdb_id in seen:
                continue
            meta_year = _year(meta.get("releaseInfo") or meta.get("year"))
            if year is not None and meta_year is not None and abs(meta_year - year) > 1:
                # The planner retries without the year when this filter is too
                # strict, so a precise search costs nothing in recall.
                continue
            seen.add(imdb_id)
            movie_id = id_for_imdb(imdb_id)
            self._remember(movie_id, imdb_id)
            name = str(meta.get("name") or "")
            if not name:
                continue
            record = {
                "tmdb_id": movie_id,
                "title": name,
                "original_title": None,
                "year": meta_year,
                "poster_path": _poster(meta.get("poster")),
                "imdb_id": imdb_id,
            }
            results.append(
                TmdbMovie(**record) if kind == "movie" else TmdbShow(**record)
            )
        return results

    def _meta(self, kind: str, imdb_id: str) -> dict[str, Any]:
        key = (kind, imdb_id)
        if key in self._meta_cache:
            return self._meta_cache[key]
        payload = self._request(f"/meta/{kind}/{imdb_id}.json")
        meta = payload.get("meta")
        record = meta if isinstance(meta, dict) else {}
        self._meta_cache[key] = record
        return record

    def _id_for(self, movie_id: int) -> str:
        return self._imdb_ids.get(int(movie_id)) or imdb_id_for(movie_id)

    def _request(self, path: str) -> dict[str, Any]:
        cache_file = self.cache_dir / self._cache_name(path)
        cached = self._read_cache(cache_file)
        if cached is not None:
            return cached

        url = f"{BASE_URL}{path}"
        last_error = "unknown error"
        for attempt in range(self.max_retries + 1):
            try:
                response = self.session.get(
                    url, headers={"Accept": "application/json"}, timeout=self.timeout
                )
            except requests.RequestException as exc:
                last_error = str(exc)
                if attempt < self.max_retries:
                    self._sleep(2**attempt)
                    continue
                raise TmdbError(f"Could not reach Cinemeta: {last_error}") from exc

            status = response.status_code
            if status == 429:
                if attempt < self.max_retries:
                    self._sleep(self._retry_delay(response, attempt))
                    continue
                raise TmdbError("Cinemeta rate limit reached. Try again later.")
            if status >= 500:
                last_error = f"HTTP {status}"
                if attempt < self.max_retries:
                    self._sleep(2**attempt)
                    continue
                raise TmdbError(f"Cinemeta is unavailable (HTTP {status}).")
            if status == 404:
                raise TmdbNotFoundError("Cinemeta has no record for that id.")
            if status >= 400:
                raise TmdbError(f"Cinemeta request failed with HTTP {status}.")

            try:
                payload = response.json()
            except ValueError as exc:
                raise TmdbError("Cinemeta returned an invalid response.") from exc
            if not isinstance(payload, dict):
                raise TmdbError("Cinemeta returned an unexpected response.")
            self._write_cache(cache_file, payload)
            return payload

        raise TmdbError(f"Cinemeta request failed: {last_error}")

    @staticmethod
    def _cache_name(path: str) -> str:
        # Search paths already carry the query; meta paths carry the id.
        material = path + "?" + urlencode({})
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
            fd, tmp_name = tempfile.mkstemp(
                dir=str(self.cache_dir), prefix="cinemeta-", suffix=".tmp"
            )
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(text)
            os.replace(tmp_name, cache_file)
        except OSError:
            # The cache is an optimisation; failing to write it must not fail a run.
            return
