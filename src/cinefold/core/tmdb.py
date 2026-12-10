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
from cinefold.core.models import TmdbEpisode, TmdbMovie, TmdbSeason, TmdbShow
from cinefold.core.settings import config_dir

BASE_URL = "https://api.themoviedb.org/3"
IMAGE_BASE_URL = "https://image.tmdb.org/t/p"
CACHE_TTL_SECONDS = 30 * 24 * 60 * 60


def poster_url(poster_path: str | None, size: str = "w500") -> str | None:
    """Build a full image URL for a provider poster.

    TMDb returns a relative ``poster_path``; Cinemeta returns an absolute URL.
    Absolute URLs are returned unchanged, so both providers share this helper.
    """
    if not poster_path:
        return None
    if poster_path.startswith(("http://", "https://")):
        return poster_path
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
        """Return the TMDb record for *movie_id* (used by manual matching).

        Alternative titles are requested in the same call, so scoring a
        foreign-language file does not double the number of TMDb requests.
        """
        payload = self._request(
            f"/movie/{int(movie_id)}", {"append_to_response": "alternative_titles"}
        )
        movie = self._to_movie(payload)
        if movie is None:
            raise TmdbError("TMDb returned an unexpected movie record.")
        return movie

    def search_tv(self, title: str, year: int | None = None) -> list[TmdbShow]:
        """Search TMDb for a TV show, optionally by first air year."""
        params: dict[str, str] = {
            "query": title,
            "include_adult": "false",
            "language": self.language,
        }
        if year is not None:
            params["first_air_date_year"] = str(year)
        payload = self._request("/search/tv", params)
        results = payload.get("results")
        if not isinstance(results, list):
            return []
        shows = [self._to_show(item) for item in results if isinstance(item, dict)]
        return [show for show in shows if show is not None]

    def get_tv(self, show_id: int) -> TmdbShow:
        """Return the TMDb record for one TV show."""
        payload = self._request(f"/tv/{int(show_id)}", {})
        show = self._to_show(payload)
        if show is None:
            raise TmdbError("TMDb returned an unexpected TV record.")
        return show

    def get_season(self, show_id: int, season_number: int) -> TmdbSeason:
        """Return one season of a TV show, with its episodes and poster."""
        payload = self._request(f"/tv/{int(show_id)}/season/{int(season_number)}", {})
        season_number_value = payload.get("season_number")
        try:
            number = (
                int(season_number_value) if season_number_value is not None else int(season_number)
            )
        except (TypeError, ValueError):
            number = int(season_number)
        poster_path = payload.get("poster_path")
        episodes: list[TmdbEpisode] = []
        raw_episodes = payload.get("episodes")
        if isinstance(raw_episodes, list):
            for item in raw_episodes:
                if not isinstance(item, dict):
                    continue
                ep_number = item.get("episode_number")
                try:
                    ep_int = int(ep_number)
                except (TypeError, ValueError):
                    continue
                title = item.get("name") or item.get("title")
                episodes.append(
                    TmdbEpisode(season=number, episode=ep_int, title=str(title) if title else None)
                )
        return TmdbSeason(season_number=number, poster_path=poster_path, episodes=episodes)

    def get_alternative_titles(self, movie_id: int) -> tuple[str, ...]:
        """Return the alternative titles TMDb lists for *movie_id*.

        Alternative titles help when the file name is in another language than
        the configured TMDb language. A failed lookup returns an empty tuple so
        it never prevents scoring a candidate.
        """
        try:
            payload = self._request(f"/movie/{int(movie_id)}/alternative_titles", {})
        except TmdbAuthError:
            raise
        except TmdbError:
            return ()
        titles = payload.get("titles")
        if not isinstance(titles, list):
            return ()
        collected: list[str] = []
        seen: set[str] = set()
        for item in titles:
            if not isinstance(item, dict):
                continue
            title = item.get("title")
            if not isinstance(title, str) or not title.strip():
                continue
            folded = title.strip().casefold()
            if folded in seen:
                continue
            seen.add(folded)
            collected.append(title.strip())
        return tuple(collected)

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

    def get_info(self, kind: str, item_id: int, language: str | None = None) -> dict[str, Any]:
        """Return the details the info page needs, in *language* when given."""
        media_kind = "tv" if str(kind).casefold() in {"show", "series", "tv"} else "movie"
        lang = (language or self.language or "en-US").strip() or "en-US"
        payload = self._request(
            f"/{media_kind}/{int(item_id)}",
            {"language": lang, "append_to_response": "credits,external_ids"},
        )
        title = payload.get("title") or payload.get("name") or ""
        if not title:
            return {}
        if media_kind == "movie":
            date = payload.get("release_date") or ""
            runtime = payload.get("runtime")
        else:
            date = payload.get("first_air_date") or ""
            runtimes = payload.get("episode_run_time") or []
            runtime = runtimes[0] if isinstance(runtimes, list) and runtimes else None
        year = int(str(date)[:4]) if isinstance(date, str) and str(date)[:4].isdigit() else None
        rating = payload.get("vote_average")
        try:
            rating_value = float(rating) if rating is not None else None
        except (TypeError, ValueError):
            rating_value = None
        credits = payload.get("credits") if isinstance(payload.get("credits"), dict) else {}
        crew = credits.get("crew") if isinstance(credits.get("crew"), list) else []
        director = next(
            (
                str(member.get("name")).strip()
                for member in crew
                if isinstance(member, dict)
                and member.get("job") == "Director"
                and member.get("name")
            ),
            None,
        )
        cast_members = credits.get("cast") if isinstance(credits.get("cast"), list) else []
        cast = [
            str(member.get("name")).strip()
            for member in cast_members[:10]
            if isinstance(member, dict) and member.get("name")
        ]
        genres = [
            str(genre.get("name")).strip()
            for genre in payload.get("genres") or []
            if isinstance(genre, dict) and genre.get("name")
        ]
        countries = [str(code).upper() for code in payload.get("origin_country") or [] if code]
        raw_external = payload.get("external_ids")
        external = raw_external if isinstance(raw_external, dict) else {}
        imdb_id = payload.get("imdb_id") or external.get("imdb_id")
        seasons: list[dict[str, Any]] = []
        if media_kind == "tv":
            for season in payload.get("seasons") or []:
                if not isinstance(season, dict):
                    continue
                try:
                    number = int(season.get("season_number"))
                except (TypeError, ValueError):
                    continue
                if number <= 0:
                    continue
                seasons.append(
                    {
                        "season": number,
                        "name": str(season.get("name") or "").strip(),
                        "episode_count": season.get("episode_count"),
                        "episodes": [],
                    }
                )
        return {
            "kind": "show" if media_kind == "tv" else "movie",
            "title": str(title),
            "year": year,
            "runtime": int(runtime) if isinstance(runtime, int | float) and runtime > 0 else None,
            "genres": genres,
            "rating": rating_value,
            "plot": str(payload.get("overview") or "").strip(),
            "director": director,
            "cast": cast,
            "countries": countries,
            "poster_url": poster_url(payload.get("poster_path"), size="w500"),
            "imdb_id": str(imdb_id) if imdb_id else None,
            "source": "TMDb",
            "language": lang,
            "seasons": seasons,
        }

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
        runtime_value = item.get("runtime")
        countries: tuple[str, ...] = ()
        raw_countries = item.get("origin_country")
        if isinstance(raw_countries, list):
            countries = tuple(
                str(code).upper() for code in raw_countries if isinstance(code, str) and code
            )
        production = item.get("production_countries")
        if isinstance(production, list):
            codes = {
                str(entry.get("iso_3166_1")).upper()
                for entry in production
                if isinstance(entry, dict) and entry.get("iso_3166_1")
            }
            countries = tuple(dict.fromkeys((*countries, *sorted(codes))))
        alternative: tuple[str, ...] = ()
        raw_alternative = item.get("alternative_titles")
        if isinstance(raw_alternative, dict):
            entries = raw_alternative.get("titles")
            if isinstance(entries, list):
                seen_titles: set[str] = set()
                collected: list[str] = []
                for entry in entries:
                    if not isinstance(entry, dict):
                        continue
                    alt = entry.get("title")
                    if not isinstance(alt, str) or not alt.strip():
                        continue
                    folded = alt.strip().casefold()
                    if folded in seen_titles:
                        continue
                    seen_titles.add(folded)
                    collected.append(alt.strip())
                alternative = tuple(collected)
        return TmdbMovie(
            tmdb_id=movie_id,
            title=str(title),
            original_title=item.get("original_title") or None,
            year=year,
            poster_path=item.get("poster_path") or None,
            vote_average=float(vote) if isinstance(vote, int | float) else None,
            runtime=int(runtime_value)
            if isinstance(runtime_value, int | float) and runtime_value > 0
            else None,
            countries=countries,
            alternative_titles=alternative,
        )

    @staticmethod
    def _to_show(item: dict[str, Any]) -> TmdbShow | None:
        show_id = item.get("id")
        if not isinstance(show_id, int):
            return None
        title = item.get("name") or item.get("title") or item.get("original_name") or ""
        first_air = item.get("first_air_date") or ""
        year = None
        if isinstance(first_air, str) and len(first_air) >= 4 and first_air[:4].isdigit():
            year = int(first_air[:4])
        vote = item.get("vote_average")
        raw_countries = item.get("origin_country") or ()
        if isinstance(raw_countries, str):
            raw_countries = (raw_countries,)
        countries = tuple(
            str(code).upper() for code in raw_countries if isinstance(code, str) and code
        )
        seasons_value = item.get("number_of_seasons")
        return TmdbShow(
            tmdb_id=show_id,
            title=str(title),
            original_title=item.get("original_name") or item.get("original_title") or None,
            year=year,
            poster_path=item.get("poster_path") or None,
            vote_average=float(vote) if isinstance(vote, int | float) else None,
            countries=countries,
            seasons=int(seasons_value) if isinstance(seasons_value, int) else None,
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
