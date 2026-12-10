"""Render the standalone ``CineFold.html`` info page for one folder.

The page is self-contained (inline CSS, no scripts) so it opens with a
double-click, works offline when the poster was downloaded next to it, and
never needs a web server. All metadata is escaped before it reaches the HTML.
"""

from __future__ import annotations

from html import escape
from typing import Any

from cinefold.appinfo import (
    APP_DISPLAY_NAME,
    APP_NAME,
    CINEMETA_ATTRIBUTION,
    TMDB_ATTRIBUTION,
)

__all__ = ["INFO_FILE_NAME", "POSTER_FILE_NAME", "render_info_page"]

INFO_FILE_NAME = f"{APP_NAME}.html"
POSTER_FILE_NAME = f"{APP_NAME}.jpg"

#: Languages whose pages are laid out right-to-left.
_RTL_LANGUAGES = ("fa", "ar", "he", "ur")

_CSS = """
:root { color-scheme: dark; }
* { box-sizing: border-box; }
body {
  margin: 0; padding: 40px 20px 56px;
  background: #0f1217; color: #e7ecf4;
  font: 16px/1.65 "Segoe UI", system-ui, -apple-system, sans-serif;
}
.page { max-width: 960px; margin: 0 auto; }
.hero { display: flex; gap: 28px; flex-wrap: wrap; align-items: flex-start; }
.poster {
  width: 240px; border-radius: 14px; display: block;
  background: #171b22; box-shadow: 0 18px 40px rgba(0, 0, 0, .45);
}
.poster.missing { display: none; }
.headline { flex: 1 1 420px; min-width: 260px; }
h1 { margin: 0 0 6px; font-size: 2.1rem; line-height: 1.2; }
.year { color: #9aa7b8; font-size: 1.05rem; }
.badges {
  display: flex; flex-wrap: wrap; gap: 8px; margin: 16px 0 0;
  padding: 0; list-style: none;
}
.badges li {
  background: #1c2230; border: 1px solid #2a3342; color: #cbd6e6;
  border-radius: 999px; padding: 4px 12px; font-size: .85rem;
}
.rating { color: #ffd166; border-color: #4a3c1a; }
.plot { margin-top: 28px; font-size: 1.02rem; color: #cfd8e6; }
.plot p { margin: 0; }
.facts {
  margin-top: 28px; display: grid; grid-template-columns: 150px 1fr;
  gap: 8px 18px; padding: 20px 22px; background: #171b22;
  border: 1px solid #232b38; border-radius: 14px;
}
.facts dt { color: #8b98ab; }
.facts dd { margin: 0; color: #dfe6f1; }
h2 { margin: 34px 0 10px; font-size: 1.15rem; color: #dfe6f1; }
.seasons { display: grid; gap: 8px; }
details {
  background: #171b22; border: 1px solid #232b38;
  border-radius: 12px; padding: 10px 14px;
}
summary { cursor: pointer; color: #dfe6f1; }
details ol { margin: 10px 0 0; padding-inline-start: 22px; color: #b9c5d6; }
footer {
  margin-top: 42px; padding-top: 16px; border-top: 1px solid #232b38;
  color: #7d8a9d; font-size: .82rem;
}
footer p { margin: 4px 0; }
a { color: #7ea6ff; }
@media (max-width: 620px) {
  .poster { width: 160px; }
  .facts { grid-template-columns: 1fr; }
  .facts dt { margin-top: 8px; }
}
"""


def _text(value: Any) -> str:
    """Return a stripped, HTML-escaped string."""
    if value is None:
        return ""
    return escape(str(value).strip())


def _number(value: Any) -> str:
    """Return an integer-ish string without a trailing ``.0``."""
    if value is None or value == "":
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _runtime(value: Any) -> str:
    try:
        minutes = int(value)
    except (TypeError, ValueError):
        return ""
    if minutes <= 0:
        return ""
    hours, rest = divmod(minutes, 60)
    return f"{hours}h {rest:02d}m" if hours else f"{rest}m"


def _language_is_rtl(language: str) -> bool:
    primary = language.strip().replace("_", "-").split("-")[0].casefold()
    return primary in _RTL_LANGUAGES


def _seasons_html(info: dict[str, Any]) -> str:
    seasons = info.get("seasons")
    if not isinstance(seasons, list) or not seasons:
        return ""
    blocks: list[str] = []
    for season in seasons:
        if not isinstance(season, dict):
            continue
        try:
            number = int(season.get("season") or 0)
        except (TypeError, ValueError):
            continue
        season_name = _text(season.get("name"))
        label = f"Season {number}" if number else season_name or "Season"
        if season_name and number:
            label += f" · {season_name}"
        episodes = season.get("episodes")
        episodes = episodes if isinstance(episodes, list) else []
        items = "".join(
            f"<li>{_episode_label(episode)}</li>"
            for episode in episodes
            if isinstance(episode, dict)
        )
        count = _number(season.get("episode_count")) or (str(len(episodes)) if episodes else "")
        count_text = f" · {count} episode(s)" if count else ""
        if items:
            blocks.append(
                f"<details><summary>{label}{count_text}</summary><ol>{items}</ol></details>"
            )
        else:
            blocks.append(
                f"<details><summary>{label}{count_text}</summary>"
                "<p>Episode titles are not available for this provider.</p></details>"
            )
    if not blocks:
        return ""
    return "<h2>Seasons</h2><div class=\"seasons\">" + "".join(blocks) + "</div>"


def _episode_label(episode: dict[str, Any]) -> str:
    number = _number(episode.get("number"))
    title = _text(episode.get("title"))
    if number and title:
        return f"E{int(number):02d} · {title}" if str(number).isdigit() else f"{number} · {title}"
    if title:
        return title
    return f"Episode {number}" if number else "Episode"


def render_info_page(
    info: dict[str, Any],
    *,
    poster_src: str | None = None,
    language: str = "en-US",
) -> str:
    """Return the complete HTML page for the metadata in *info*.

    ``poster_src`` should be the file name of a downloaded poster relative to
    the page (preferred, works offline) or an absolute URL. When omitted the
    ``poster_url`` from *info* is used if present.
    """
    title = _text(info.get("title")) or "Untitled"
    year = _number(info.get("year"))
    kind = "TV show" if str(info.get("kind")) == "show" else "Movie"
    runtime = _runtime(info.get("runtime"))
    rating = info.get("rating")
    try:
        rating_text = f"★ {float(rating):.1f}/10" if rating is not None else ""
    except (TypeError, ValueError):
        rating_text = ""
    genres = [str(item).strip() for item in info.get("genres") or [] if str(item).strip()]
    director = _text(info.get("director"))
    cast = [str(item).strip() for item in info.get("cast") or [] if str(item).strip()]
    countries = [str(item).strip() for item in info.get("countries") or [] if str(item).strip()]
    plot = _text(info.get("plot"))
    imdb_id = _text(info.get("imdb_id"))
    source = _text(info.get("source")) or "Cinemeta"
    language = str(info.get("language") or language or "en-US")
    direction = "rtl" if _language_is_rtl(language) else "ltr"
    lang_code = _text(language)

    poster = poster_src or info.get("poster_url")
    poster_html = (
        f'<img class="poster" src="{escape(str(poster))}" alt="{title} poster">'
        if poster
        else '<img class="poster missing" alt="">'
    )

    badges = [f"<li>{kind}</li>"]
    if runtime:
        badges.append(f"<li>{runtime}</li>")
    if rating_text:
        badges.append(f'<li class="rating">{_text(rating_text)}</li>')
    for genre in genres[:5]:
        badges.append(f"<li>{_text(genre)}</li>")

    facts: list[str] = []
    if director:
        facts.append(f"<dt>Director</dt><dd>{director}</dd>")
    if cast:
        facts.append(f"<dt>Cast</dt><dd>{_text(', '.join(cast[:8]))}</dd>")
    if countries:
        facts.append(f"<dt>Country</dt><dd>{_text(', '.join(countries))}</dd>")
    if imdb_id:
        facts.append(
            f'<dt>IMDb</dt><dd><a href="https://www.imdb.com/title/{imdb_id}/">'
            f"{imdb_id}</a></dd>"
        )
    facts_html = (
        '<dl class="facts">' + "".join(facts) + "</dl>" if facts else ""
    )
    plot_html = f'<div class="plot"><p>{plot}</p></div>' if plot else ""
    seasons_html = _seasons_html(info)

    attribution = TMDB_ATTRIBUTION if source.casefold() == "tmdb" else CINEMETA_ATTRIBUTION
    return f"""<!DOCTYPE html>
<html lang="{lang_code}" dir="{direction}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — {APP_DISPLAY_NAME}</title>
<style>{_CSS}</style>
</head>
<body>
<div class="page">
  <div class="hero">
    {poster_html}
    <div class="headline">
      <h1>{title}</h1>
      <div class="year">{f"({year})" if year else ""}</div>
      <ul class="badges">{"".join(badges)}</ul>
    </div>
  </div>
  {plot_html}
  {facts_html}
  {seasons_html}
  <footer>
    <p>Data from {source}.</p>
    <p>{_text(attribution)}</p>
    <p>Generated by {APP_DISPLAY_NAME}. This page is a snapshot; delete it to have it recreated.</p>
  </footer>
</div>
</body>
</html>
"""
