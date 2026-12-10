**English** | [فارسی](README.fa.md)

# CineFold

[![CI](https://github.com/aliaghilii/cinefold/actions/workflows/ci.yml/badge.svg)](https://github.com/aliaghilii/cinefold/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/aliaghilii/cinefold?label=release)](https://github.com/aliaghilii/cinefold/releases/latest)

**CineFold turns a flat folder of messy movie files into clean movie folders, named from online movie metadata, with the poster as the folder icon.**

Release tags, group names, and random suffixes make a movie collection hard to browse. CineFold reads each file name, finds the movie, creates a folder such as `Alfred Hitchcock- Frenzy 1972`, moves the video and its matching subtitles inside, and gives the folder its poster. Metadata comes from **Cinemeta** by default, so no API key or proxy is needed; **TMDb** is available as an optional provider if you already have a key.

```text
Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
  -> Movies/Alfred Hitchcock- Frenzy 1972/
       Frenzy (1972) [720p BluRay x264-YIFY].mkv
```

It is a small Windows desktop app with a GUI and a CLI. It previews every change before touching a file, never overwrites anything, and can undo the last run.

## See the difference

| Before | After |
| --- | --- |
| ![Loose movie files with release tags in one folder](docs/images/before.png) | ![Movies organized into folders with poster icons](docs/images/after.png) |
| Loose files with release tags | One folder per movie, poster as the icon |

![CineFold desktop app after a scan](docs/images/gui.png)

## Contents

- [Why CineFold](#why-cinefold)
- [Features](#features)
- [Install](#install)
- [Metadata providers](#metadata-providers)
- [Quick start](#quick-start)
- [Choosing what CineFold does](#choosing-what-cinefold-does)
- [TV series libraries](#tv-series-libraries)
- [How matching and review work](#how-matching-and-review-work)
- [Folder templates](#folder-templates)
- [Safety and Undo](#safety-and-undo)
- [FAQ](#faq)
- [Limitations](#limitations)
- [Roadmap](#roadmap)
- [Contributing](#contributing)
- [License and attribution](#license-and-attribution)

## Why CineFold

A folder full of `Movie.Name.2019.1080p.BluRay.x264-GROUP.mkv` files is technically organized but not pleasant to use. Renaming each file and finding a poster by hand takes time, and one mistake can lose a file.

CineFold does the repetitive part while keeping you in control:

1. It reads the file name and looks up the movie in the metadata provider (Cinemeta by default).
2. It shows a plan first. A scan never changes a file.
3. Only confident matches are selected. Anything uncertain is marked for review.
4. You approve the moves. Existing files and folders are never overwritten.
5. If you change your mind, Undo puts the files back.

## Features

- **Messy name parsing.** Handles release tags, group names, years, and multi-word titles. `guessit` is combined with a fallback parser for names it truncates.
- **Keyless metadata.** Uses the title, year, director, IMDb id, runtime, country, and poster from Cinemeta by default. Switch to TMDb in Settings if you want its localized titles and have a free API key.
- **Works where TMDb is blocked.** Cinemeta is served from a CDN and needs no account, so the app is usable without a proxy.
- **Clean folders and file names.** Creates a folder from a template, moves the video in, and renames it to `{title} ({year}) [{quality}]{ext}` (episodes: `{show} - S{season}E{episode} - {episode_title} [{quality}]{ext}`). Missing template tokens collapse with their separators, the quality tag can be switched off, and two qualities of one movie coexist in one folder.
- **Folders as units.** A download folder holding one video moves as a whole: subtitles, `Subs/` contents, `.nfo`, posters and unknown extras travel together, nothing is deleted, and Undo restores the folder name, the file names, and the locations.
- **Subtitle pairing and language names.** Subtitles are paired by shared stem, title+year, `SxxEyy`, or a `Subs/` subfolder (`.srt .ass .ssa .sub .idx .vtt`; `.sub` stays with `.idx`). Language tags are normalized to ISO codes (`farsi → fa`, `eng → en`, …) with `.forced`/`.hi` flags kept, orphans without a strong match stay put and are reported, and several same-language subtitles get numeric suffixes instead of overwriting.
- **Separate Movies and TV Shows.** Loose items are routed under configurable `Movies/` and `TV Shows/` buckets (optionally under a different root); already organized items are never moved unless **Reorganize existing** is on.
- **Series libraries.** Scans nested libraries (`Show/Season 1/episode.mkv`), reads the show title and season from the folder names, groups episodes per show, and creates `Show (year)/Season 01` folders.
- **Show groups.** Files are grouped by the show they belong to. A group header in the GUI shows the episode count, and **Change match** re-plans every episode of that show at once.
- **Icon-only cleanup.** A library that is already organized gets no moves: CineFold only offers to set the missing show and season folder icons.
- **Subtitle sidecars.** Moves paired subtitles (including orphans matched by title+year or `SxxEyy`) into the video's folder with normalized language suffixes; unmatched subtitles stay where they are and are listed in the plan.
- **Poster folder icons.** Writes `folder.ico` and `desktop.ini` (both `IconResource` and `IconFile`) so Explorer shows the poster, verifies the attributes Windows actually kept, and leaves existing icons untouched.
- **Action switches.** Each kind of change (move, rename, icons, subtitles, quality tag) can be switched off in Settings or with `--only`/`--no-*`; a switched-off action is never planned.
- **Preview first.** The GUI and `cinefold preview` are read-only.
- **Review before applying.** `READY`, `REVIEW`, `SKIP`, and `ERROR` rows make uncertainty visible instead of guessing silently.
- **Manual match picker.** For any `READY`, `REVIEW`, or `ERROR` row, **Change match…** searches the provider, lists up to eight results with poster, title, year, and director, and accepts a pasted id or link (`tt0068646` or an IMDb/TMDb link). The row is re-planned and stays unchecked until you tick it. **Alternatives (n)** does the same with the candidates already found, in one click.
- **Safe by default.** Never overwrites a file or folder. Every apply run that moves a file writes a JSON log.
- **Undo.** Restores the files moved by a run and removes only the icon files and empty folders that run created.
- **GUI and CLI.** The desktop app is for browsing and reviewing; the CLI is for repeatable runs and scripting.
- **Custom templates.** Choose the folder name format, for example `{title} ({year})`.
- **Unicode and long paths.** Persian and other Unicode names are supported, and file operations are long-path aware.
- **Local only.** No telemetry. CineFold contacts only the selected metadata provider for metadata and posters; responses are cached locally.

## Install

> Prebuilt Windows builds are published on the [Releases](https://github.com/aliaghilii/cinefold/releases) page. CineFold is at `0.3.0-dev` alpha. If the Releases page has no build yet, use [Run from source](#run-from-source).

Requirements: **Windows 10 or later**. No account or API key is needed with the default Cinemeta provider.

### Installer

1. Download `CineFold-Setup-<version>.exe` from the latest release.
2. Run it. The installer is per-user, so it does not need administrator rights.
3. Start CineFold from the Start menu or the optional desktop shortcut.

### Portable zip

1. Download `CineFold-portable.zip` from the latest release.
2. Extract it to a folder such as `D:\Apps\CineFold`.
3. Run `CineFold.exe`.

The portable build keeps the app files together but still stores settings and run logs in `%APPDATA%\CineFold`. Set `CINEFOLD_CONFIG_DIR` to a folder of your choice if you want to keep them next to the app.

### Unsigned builds and SmartScreen

The current builds are not code-signed, so Windows SmartScreen may show **"Windows protected your PC"** the first time you run the installer or `CineFold.exe`.

If you downloaded the file from the official Releases page:

1. Click **More info**.
2. Check that the app name is CineFold.
3. Click **Run anyway**.

Do not bypass the warning for a file from another site. Verify the checksum first.

### Verify the download

Each release includes `SHA256SUMS.txt`. Compare it with the file you downloaded:

```powershell
Get-FileHash .\CineFold-portable.zip -Algorithm SHA256
```

The hash must match the line for that file in `SHA256SUMS.txt`.

### Run from source

```bash
git clone https://github.com/aliaghilii/cinefold.git
cd cinefold
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
cinefold-gui
```

Python 3.11 or later is required.

### Where settings live

| What | Default location |
| --- | --- |
| Settings and API key | `%APPDATA%\CineFold\config.json` |
| Undo logs | `%APPDATA%\CineFold\runs\` |
| Cinemeta cache | `%APPDATA%\CineFold\cache\cinemeta\` |
| TMDb cache | `%APPDATA%\CineFold\cache\tmdb\` |

The configuration file stores the API key in plain text. Keep it private and never commit it.

## Metadata providers

CineFold can read metadata from two providers.

| Provider | Key | Notes |
| --- | --- | --- |
| **Cinemeta** (default) | none | IMDb-keyed movies and shows with episodes, director, runtime, country, and posters. Reachable where TMDb is blocked and cached by a CDN. |
| **TMDb** (optional) | free API key | Localized titles, alternative titles, and per-season posters. Useful if you already have a key and want Persian or other localized names. |

Switch in **Settings → Metadata provider**, or from the CLI:

```bash
cinefold config set-provider cinemeta
cinefold config set-provider tmdb
```

With Cinemeta no key is stored, so nothing sensitive lives in the config file. The TMDb sections below are only needed if you choose that provider.

## Get a free TMDb API key (optional)

Only the TMDb provider needs a key. It is free for personal use.

1. Create an account at [themoviedb.org](https://www.themoviedb.org/signup) and verify your email address.
2. Sign in, open your profile menu, and go to **Settings**.
3. Open the **API** section and choose **Request an API key**.
4. Choose the **Developer** option and accept the terms of use.
5. Fill in the short form. For a personal project you can use:
   - **Type of use:** personal
   - **Application name:** CineFold
   - **Application URL:** `https://github.com/aliaghilii/cinefold`
   - **Application summary:** a desktop tool that organizes local movie files using movie metadata
6. Submit the form and copy the **API Key (v3 auth)** value.
7. Save the key in CineFold:

```bash
cinefold config set-key
```

The prompt hides the key while you type. You can also paste it into **Settings** in the GUI.

Test it with a read-only preview:

```bash
cinefold preview "D:\Movies"
```

TMDb occasionally changes the labels on that page. Look for the API section under account settings if the wording is different. After saving the key, set the provider to TMDb with `cinefold config set-provider tmdb`.

## Quick start

### GUI

Start the app:

```bash
cinefold-gui
```

Or launch **CineFold** from the Start menu.

1. Open **Settings** and check **Metadata provider** (Cinemeta is ready as-is; TMDb needs a key pasted above it). Click **Save**. The **Actions** section decides what CineFold may plan; the default preset does everything.
2. Choose the root folder, for example `D:\Movies` or a library such as `D:\Series`. The label next to **Include subfolders** shows the detected layout: a library with several shows, a single show, a single season, or a flat folder.
3. Leave **Include subfolders** on for a series library; it is switched on automatically for series-looking folders and off for a flat movie folder.
4. Click **Scan**. Nothing is moved; CineFold only reads the folder and queries the metadata provider.
5. Review the table. **READY** rows are selected. **REVIEW** rows are not selected. Episodes appear under a show header with their episode count.
6. Double-click a row to see the parsed title, the match, its score, and the target folder. If the match is wrong, select the row, or a show header, and click **Change match…**.
7. Tick a **REVIEW** row (or a row you changed by hand) only when the match is correct. Ticking it approves that row for this run.
8. Click **Apply selected** and confirm. Tick the icon-only rows to set the show and season folder posters of a library that is already organized.
9. If the result is wrong, click **Undo last run**.

### CLI

All commands take the folder that contains the loose movie files:

```bash
# Read-only: show what would happen
cinefold preview "D:\Movies"

# Apply only the confident matches
cinefold apply "D:\Movies" --yes

# Apply confident matches and approve every REVIEW row
cinefold apply "D:\Movies" --yes --include-review

# Override the match for one file with a movie id (IMDb tt id or TMDb id)
cinefold apply "D:\Movies" --yes --match "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv=tt0067116"

# Organize a nested series library (recursion is on by default for it)
cinefold preview "D:\Series"

# Pick one show for a whole group of episodes
cinefold apply "D:\Series" --yes --match-show "The Office=tt0386676"

# Only look at the chosen folder, never its subfolders
cinefold preview "D:\Series" --no-recursive

# Skip folder icons
cinefold apply "D:\Movies" --yes --no-icon

# Set only folder icons, change nothing else
cinefold apply "D:\Series" --yes --only icons

# Never change a file name or touch subtitles
cinefold preview "D:\Movies" --no-rename --no-subtitles

# Ask Explorer to re-read the icons under a library
cinefold refresh-icons "D:\Movies"

# Undo the newest run
cinefold undo
```

`apply` without `--yes` prints the plan and stops. Nothing is moved.

| Command | What it does |
| --- | --- |
| `cinefold preview "D:\Movies"` | Prints a read-only plan. |
| `cinefold preview "D:\Movies" --json` | Prints the plan as JSON for scripts. |
| `cinefold apply "D:\Movies"` | Dry run: shows the plan, moves nothing. |
| `cinefold apply "D:\Movies" --yes` | Applies `READY` rows. |
| `cinefold apply "D:\Movies" --yes --include-review` | Also applies `REVIEW` rows. |
| `cinefold apply "D:\Movies" --match "FILE=MOVIE_ID"` | Uses that movie (IMDb `tt…` or TMDb id) for one file; repeatable. Works with `preview` too. |
| `cinefold apply "D:\Movies" --yes --no-icon` | Applies without setting folder icons. |
| `cinefold apply "D:\Series" --yes --only icons` | Sets only folder icons; no moves, no renames. |
| `cinefold preview "D:\Series" --only rename` | Renames files in place, without moving them. |
| `cinefold apply "D:\Movies" --yes --no-rename` | Never changes a file name. |
| `cinefold apply "D:\Movies" --yes --no-subtitles` | Leaves subtitle files where they are. |
| `cinefold apply "D:\Movies" --yes --no-quality-tag` | Does not add a `[1080p]`-style tag to renamed files. |
| `cinefold refresh-icons "D:\Movies"` | Asks Explorer to re-read the icons under the folder and runs `ie4uinit.exe -show`. |
| `cinefold preview "D:\Series"` | Scans a series library, including its season folders. |
| `cinefold preview "D:\Series" --no-recursive` | Reads only the chosen folder. |
| `cinefold apply "D:\Series" --match-show "GROUP=SHOW_ID"` | Re-plans every episode of one show group (IMDb or TMDb id); repeatable and works with `preview`. |
| `cinefold undo` | Undoes the newest run that has not been undone. |
| `cinefold undo --list` | Lists recorded runs. |
| `cinefold undo --run 20261206-101500` | Undoes a specific run. |
| `cinefold config show` | Shows the config path, provider, masked key, template, icon setting, action switches, and language. |
| `cinefold config set-provider cinemeta` | Chooses the metadata provider (`cinemeta` needs no key; `tmdb` needs one). |
| `cinefold config set-key` | Stores the TMDb API key (TMDb provider only). |
| `cinefold config set-template "{title} ({year})"` | Changes the folder template. |
| `cinefold config set-language fa-IR` | Uses Persian metadata where TMDb provides it (TMDb provider only). |
| `cinefold config set-strictness balanced` | Sets how confidently a match must score to be checked. |
| `cinefold preview "D:\Movies" --strictness fast` | Uses another strictness for this run only. |

### Choosing what CineFold does

**Settings → Actions** holds seven independent switches. Six are on by default; the info page is opt-in:

| Switch | What it controls |
| --- | --- |
| Move into organized folders | Plans `Move` rows. When off, movies are not planned, and episodes are renamed in place instead of being moved. |
| Rename files (video + subtitles) | Changes file names to `Show - S01E01 - Title.mkv` and keeps subtitles with them. When off, original names are kept. |
| Set folder icons | Plans `Set icon` rows and the poster icon set after a move. |
| Move/rename subtitles with their video | Moves and renames matching subtitles. When off, subtitle files are ignored. |
| Add quality tag to file names | Appends the resolution found in the original name, for example `Lost - S01E01 - Pilot [1080p].mkv`. |
| Separate Movies and TV Shows | Routes loose movies under `Movies/` and loose episodes under `TV Shows/` (names and root configurable in Settings). |
| Write an info page (CineFold.html) | Off by default. Writes a self-contained `CineFold.html` and `CineFold.jpg` into each organized movie or show folder: poster, plot, year, runtime, genres, rating, cast and an IMDb link. Turning it on asks for the page language. |
| Reorganize existing | Also allows moving items that already look organized. Off by default; organized items are otherwise left alone. |

A switched-off action is **not planned**: it does not appear in the preview, so it cannot be applied by accident. The presets are **Everything (recommended)**, **Only icons**, **Only rename**, and **Only move**; changing a single switch shows **Custom**. The preview table and the apply confirmation follow the switches, and the confirmation counts moves, icons, and folder renames separately.

The same switches exist on the command line: `--only icons|rename|move`, `--no-rename`, `--no-icon`, `--no-subtitles`, `--no-quality-tag`, `--no-separate`, `--reorganize-existing`, `--info-page`, `--no-info-page`, and `--info-language fa-IR`, plus one-run overrides `--file-template`, `--movies-folder`, `--tv-folder`, and `--separate-root`. They apply to that run only; the GUI switches are saved with the other settings.

### The Frenzy example

Given this file in `D:\Movies`:

```text
Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
```

with the default templates, CineFold creates:

```text
D:\Movies\Movies\Alfred Hitchcock- Frenzy 1972\Frenzy (1972) [720p BluRay x264-YIFY].mkv
```

The quality tag is guessed from the original name (resolution, source, codec, group), falling back to MediaInfo for resolution/codec when the name has none. A matching `Frenzy.1972.720p.farsi.srt` becomes `Frenzy (1972) [720p BluRay x264-YIFY].fa.srt` next to it. Turn the **Rename** or **Add quality tag** switch off to keep the original name.

## TV series libraries

A series library is not flat: one folder holds the shows, each show folder holds its seasons, and the episodes inside often carry no title at all. CineFold detects which folder you browsed and fills the missing information from the folder names.

| Detected layout | Example you browse | Subfolders |
| --- | --- | --- |
| A library with several shows | `D:\Series\Lost (2004)\Season 1\01.mkv` | On |
| A single show folder | `D:\Series\Lost (2004)` | On |
| A single season folder | `D:\Series\Lost (2004)\Season 1` | On; the parent is treated as the show |
| A flat folder of loose files | `D:\Movies\Frenzy.1972.mkv` | Off, unless you tick **Include subfolders** |

How a series scan works:

- **Folder-aware names.** `Lost/Season 1/01.mkv`, `Lost/S1/Lost.1x01.mkv`, and `Lost/Series 1/...` all become season 1 episodes of *Lost*. `Specials`, Persian `فصل ۱`, `فصل اول`, and `ویژه` are understood as season folders too.
- **One show per group.** Episodes are grouped by title plus the year and country hints in the file and folder names. `The.Office.UK.S01E01.mkv` and `The.Office.US.S01E01.mkv` stay in separate groups, and so do `The Office (2001)` and `The Office (2005)`.
- **Hints resolve the show.** A group whose name says UK, GB, US, or a year is matched to the show from that country or year. When two shows are still equally plausible, the rows become `REVIEW` and the candidates (title, year, countries, season count) are listed in the row details.
- **Group-wide manual match.** Select a show header (or any episode in it) and click **Change match…**: the picker searches shows with poster, first-air year, origin country, and season count, and also accepts a pasted show id or link (`tt0386676` or an IMDb/TMDb link). The chosen show re-plans every episode of that group: folder name, season folders, episode titles, and icons.
- **Predictable output.** The show folder uses `{title} ({year})`, season folders use `Season 01`, and episodes are renamed to `Show - S01E01 - Episode title.mkv`. Existing show and season folders keep their names, so a well-organized library produces no moves.
- **Already organized libraries.** When nothing needs to move, CineFold still offers icon-only rows for the show folder and each season folder that has no icon yet (a season without its own poster falls back to the show poster). Folders that already contain `desktop.ini` or an `.ico` are skipped with a note and never overwritten.
- **Folder renames are suggestions.** If a show folder is named differently from the canonical metadata name, CineFold proposes a rename as a `REVIEW` row. It is never pre-selected, and the moves still target the existing folder, so applying without the rename stays safe.
- **Scan limits.** The scan goes at most 4 levels below the browsed folder and stops after 2000 video files, with a visible warning, so a wrong root cannot run for minutes.

On the command line, `--recursive` and `--no-recursive` override the automatic choice, and `--match-show "GROUP_OR_FILE=SHOW_ID"` applies a hand-picked show to a whole group; both are repeatable.

## How matching and review work

CineFold parses the file name, searches the metadata provider, scores the candidates, and then decides whether the result is safe to apply.

| Status | Meaning | What happens |
| --- | --- | --- |
| `READY` | A confident match. | Selected by default in the GUI and applied by CLI `apply --yes`. |
| `REVIEW` | A possible match that needs a human decision. | Unchecked in the GUI. Tick it to approve. CLI needs `--include-review` to apply it. |
| `SKIP` | No action is possible or needed. | The target already exists, or another file in the batch would create the same folder. Nothing is moved. |
| `ERROR` | The file cannot be planned. | No usable title, no metadata match, a provider failure, or an empty folder name. Nothing is moved. |

A match becomes `REVIEW` when:

- the parsed file name has low confidence;
- two candidates are almost equally plausible;
- the best match scores below the acceptance threshold;
- the template uses `{director}` but the provider has no director for that movie;
- a show group's country and year hints cannot separate two shows (the candidates are listed in the row details);
- an episode number does not exist for that season.

A show folder rename is always `REVIEW`, even when the match is certain.

### Match confidence and warnings

Every match also gets a confidence tier. The tier decides whether the row is checked, and warnings are shown instead of hiding a plausible match.

| Tier | Row | Meaning |
| --- | --- | --- |
| `HIGH` | Checked, no warning | The title, year, runtime, and country hints all agree. |
| `MEDIUM` | Checked, marked with ⚠ | A good match with something worth knowing, for example “3 films named 'Frenzy' (2019, 1972); picked 2019 by year.” |
| `LOW` | Unchecked, `REVIEW` | Ambiguous, poorly parsed, or below the threshold. Tick it to approve. |

**Settings → Matching strictness** sets the thresholds:

| Strictness | What it accepts |
| --- | --- |
| Cautious | Only very confident matches; this is the previous behaviour. Rows below it stay `REVIEW`. |
| Balanced (default) | Good matches are checked; uncertain ones carry a warning. |
| Fast | Checks more rows and warns about them, so more of the plan is ready at once. |

The same setting is available as `cinefold config set-strictness cautious|balanced|fast`, and `--strictness` overrides it for one `preview` or `apply` run. The GUI toolbar has a **Warnings (n)** button that filters the table to rows with a warning, and the apply confirmation reports how many checked rows carry one.

The planner uses more than the title:

- **Year everywhere.** A year in the file name, in brackets or parentheses, or in the folder around the file is read and dominates a same-title collision.
- **Runtime when the year is missing.** CineFold reads the file's duration with the optional `pymediainfo`/MediaInfo library (no ffmpeg or ffprobe is bundled) and compares it with the provider's runtime for the top candidates. It is a soft signal with a tolerance of about 8 minutes or 10%, and it is skipped silently when the duration cannot be read.
- **Original and alternative titles.** A file named in another language can match the provider's original or alternative titles where it has them (TMDb supplies these; Cinemeta search also accepts non-Latin queries).
- **Country hints.** `UK`, `GB`, `US`, and similar hints from the name or folder help separate same-title shows and movies.

All lookups stay cached and run in background threads, so the GUI never freezes.

### Alternatives in one click

Rows whose search found several plausible candidates get an **Alternatives (n)** button in the GUI toolbar. It lists the stored top candidates with poster thumbnail, title, year, director or country, runtime, and season count. Picking one re-plans that row; for an episode it re-plans the whole show group, exactly like **Change match…**. Nothing needs a second search, and the row stays unchecked until you tick it.

CLI `--include-review` approves every `REVIEW` row in that run. In the GUI, only the rows you tick are approved, which is the safer choice for a mixed folder.

For details, double-click a row in the GUI. It shows the parsed title and year, parse confidence, the matched title and year, its id, director, match score, target folder, and the reason for the status.

### Changing a match by hand

Select a row (any `READY`, `REVIEW`, or `ERROR` row) and click **Change match…**. The dialog searches the provider in the background and shows up to eight results with a poster thumbnail, title, year, and director when the provider has one. You can retry the search with another title or year, or paste a movie id or link: `tt0067116` / `imdb.com/title/tt0067116` with Cinemeta, or a TMDb id / `themoviedb.org/movie/...` link with TMDb.

Picking a result re-plans that row: the folder name is rendered from your template again and the poster of the chosen movie is used for the folder icon. The row is marked as matched by hand and stays unchecked, so you still decide whether to apply it. A chosen movie that would collide with an existing folder is shown as `SKIP`.

For a series, select a show header or an episode row: the same dialog opens in TV mode with the show's title, year, origin country, and season count on each result. Picking a show re-plans the whole group, and the rows stay unchecked until you tick them.

Manual choices are kept for the current scan only. A new scan starts from the automatic match again. On the command line, the same overrides are available as `--match "FILE=MOVIE_ID"` and `--match-show "GROUP_OR_FILE=SHOW_ID"`.

## Folder templates

The folder name is built from a template. Set it in **Settings** or with `cinefold config set-template`.

| Field | Value | Required |
| --- | --- | --- |
| `{title}` | Matched title (localized by the TMDb language setting when TMDb is the provider) | Yes |
| `{original_title}` | Original-language title | No |
| `{year}` | Release year | No |
| `{director}` | First credited director | No |
| `{imdb_id}` | IMDb id, for example `tt0067116` (Cinemeta always has one) | No |
| `{tmdb_id}` | Numeric provider id (the TMDb id, or the IMDb number with Cinemeta) | No |

Examples for `Frenzy` (1972, directed by Alfred Hitchcock, IMDb id `tt0067116`):

| Template | Result |
| --- | --- |
| `{director}- {title} {year}` (default) | `Alfred Hitchcock- Frenzy 1972` |
| `{title} ({year})` | `Frenzy (1972)` |
| `{director} - {title} ({year})` | `Alfred Hitchcock - Frenzy (1972)` |
| `{title} [{imdb_id}]` | `Frenzy [tt0067116]` |
| `{original_title} ({year})` | `Frenzy (1972)` |

`{title}` is required. When a field has no value, CineFold removes it along with separators that would dangle, so `{director}- {title} {year}` with no director still produces `Frenzy 1972`.

The rendered name is made safe for Windows: illegal characters become spaces, reserved device names get a `_` prefix, and long names are truncated to 120 characters. Changing the template affects future runs only; it does not rename existing folders.

With the TMDb provider and `cinefold config set-language fa-IR`, `{title}` uses the Persian title when TMDb has one, while `{original_title}` keeps the original title. Cinemeta has no localized titles, so it always returns the primary (usually English) title.

## Safety and Undo

### Preview is read-only

`cinefold preview` and the GUI **Scan** button only read the folder and query the metadata provider. They do not create, move, rename, or delete anything.

### Apply is explicit

The CLI moves files only with `--yes`. The GUI asks for confirmation and shows how many files will move (with how many subtitles), how many folder icons will be set, and how many folders will be renamed, including any `REVIEW` rows you ticked.

### Nothing is overwritten

Before planning, CineFold checks the target folder, the target video, and matching subtitles. If any of them already exist, the row becomes `SKIP` or fails instead of replacing them. The check is repeated immediately before each move. A target folder or file that exists is never overwritten.

### Every run that moves files has a log

A run log is written **before** the first move and updated after every file:

```text
%APPDATA%\CineFold\runs\20261206-101500.json
```

The log records the source and target of every file, subtitle moves, icon files created, icon diagnostics (drive type, filesystem, Windows version, whether the attributes were kept, icon size and frames), warnings, and failures.

### What Undo restores and removes

`cinefold undo` (or **Undo last run** in the GUI):

- moves every video and subtitle recorded as moved back to its original path;
- deletes only the `folder.ico` and `desktop.ini` files recorded for that run (icons created on already-organized show and season folders included);
- moves a renamed show folder back to its old name when the old path is still free;
- removes a folder only if that run created it and it is now empty;
- skips a file if the target is missing or the original path is occupied again;
- marks the log as undone; the next `cinefold undo` moves on to the previous run, and `undo --run <id>` refuses an already-undone run.

Undo is not a backup. Files you add or move after the run can prevent a clean restore, and files deleted by another program cannot be recovered.

### Folder icons

CineFold writes `folder.ico` and `desktop.ini` in the new movie folder and marks the folder read-only, which is how Windows applies a custom folder icon. The attribute does not make the video files read-only. Series libraries also get a poster on each existing show folder and each season folder (the season poster when TMDb has one, otherwise the show poster); those are separate **Set icon** rows that can be applied on their own. If a folder already has an icon or a `desktop.ini`, CineFold leaves it untouched. An icon failure is a warning and does not block the video move.

The `desktop.ini` is ASCII-only and contains all three keys Explorer understands:

```ini
[.ShellClassInfo]
IconResource=folder.ico,0
IconFile=folder.ico
IconIndex=0
```

Because the icon is referenced by its bare file name, Persian and other non-Latin folder names work: no path is written into the file. `desktop.ini` and `folder.ico` are marked hidden + system, so Explorer hides them with default settings, and the folder is marked read-only.

After writing, CineFold reads the attributes back. If Windows did not keep them (common on exFAT, FAT32, and some network shares), the run does **not** fail: it records a warning with the drive type, filesystem, Windows version, icon size and frames, and whether a `desktop.ini` existed before. The same diagnostics are written to the run log for every icon attempt.

**Refresh icons** in the GUI (or `cinefold refresh-icons "D:\Movies"`) asks Explorer to re-read the tree with `SHChangeNotify` and then calls the safe `ie4uinit.exe -show`. It never deletes your icon cache. **Repair icons…** re-writes `desktop.ini` and re-applies the attributes for folders CineFold iconised in earlier runs (read from the run logs); it reuses the existing `folder.ico` and never downloads posters again.

To see the icon files, enable **View → Show → Hidden items** in Explorer. To remove an icon manually, delete `folder.ico` and `desktop.ini` in that folder; the read-only attribute on the folder can stay, Windows does not use it for anything else.

### Info pages

With **Write an info page** on, every organized movie or show folder also gets a `CineFold.html` and a `CineFold.jpg` poster. Double-click the page to open it in the browser: it shows the poster, plot, year, runtime, genres, rating, director, cast, country and an IMDb link, plus the season and episode list for shows. The page is a single self-contained file (inline CSS, no scripts) and the poster is stored next to it, so it works offline.

Turning the switch on asks for the page language. TMDb returns the plot and title in that language; Cinemeta only has English text, so the dialog says so and the choice is saved for when a TMDb key is added. The page is a snapshot: an existing `CineFold.html` is never overwritten, and **Undo** deletes the page and poster that the run created.

## FAQ

### The folder icon did not change

Explorer caches folder icons aggressively. Try these steps in order:

1. Press `F5` in the folder, then close and reopen the Explorer window.
2. Click **Refresh icons** in the GUI, or run `cinefold refresh-icons "D:\Movies"`.
3. Turn on hidden items and check that `folder.ico` and `desktop.ini` exist inside the movie folder. If they are there but the icon is still wrong, click **Repair icons…**.
4. If the folder lives on a USB stick or another exFAT/FAT32 drive, copy it to an NTFS drive: hidden/system attributes and custom folder icons are only reliable on NTFS. The run log shows the drive type and filesystem that CineFold detected.
5. Rebuild the icon cache from Command Prompt:

   ```bat
   ie4uinit.exe -show
   ```

6. Restart Explorer: open Task Manager, find **Windows Explorer**, and click **Restart**.
7. If the icon is still stale, clear the cache from PowerShell:

   ```powershell
   Stop-Process -Name explorer -Force
   Remove-Item "$env:LOCALAPPDATA\IconCache.db" -Force -ErrorAction SilentlyContinue
   Remove-Item "$env:LOCALAPPDATA\Microsoft\Windows\Explorer\iconcache_*.db" -Force -ErrorAction SilentlyContinue
   Start-Process explorer
   ```

   This resets icons for other apps and folders too. Use it only if the simpler steps fail.

### CineFold matched the wrong movie

Do not tick that `REVIEW` row. Double-click it to see the parsed title, year, and match score.

The most reliable fix is to make the file name unambiguous: use the exact title and the release year, for example `Frenzy (1972).mkv`, then scan again. A year is especially important for remakes and films with the same name.

To replace the match, select the row and click **Change match…**. Search with a clearer title or year, or paste the correct movie id or link (`tt…` with Cinemeta, a TMDb id with TMDb), and pick the result. The row is re-planned and stays unchecked until you tick it. On the command line, use `cinefold apply "D:\Movies" --yes --match "FILE=MOVIE_ID"`.

Fixing the file name is still worth it: the parsed name is what the next scan starts with, and manual choices are not saved between scans.

### Long paths

CineFold uses long-path-aware Windows calls for its own file operations, so the app can handle paths beyond the legacy 260-character limit. Explorer and other applications may still fail on very long paths.

Keep the movie root short, such as `D:\Movies`, and prefer a short folder template. Enabling Windows `LongPathsEnabled` can help other tools, but support varies by application.

### Antivirus or SmartScreen warning

Builds are unsigned. SmartScreen may warn on first launch. Verify the SHA-256 checksum and continue only if the file came from the official Releases page.

Some antivirus tools scan every small file operation. If scanning a large folder is slow, exclude the movie folder from real-time scanning rather than disabling protection for the whole system.

### A file was skipped

A `SKIP` row usually means the target folder or file already exists. CineFold will not merge into or overwrite it. Use a different template, move the existing folder away, or rename the existing file, then scan again.

A file is also skipped when another file in the same batch would create the same folder.

### No video files were found

A flat movie folder is scanned without recursion, so only files directly inside it are considered. Series-looking folders (a library root, a show folder, or a season folder) are scanned recursively, and you can always override that with **Include subfolders** in the GUI or `--recursive`/`--no-recursive` on the command line. Files deeper than 4 levels or after 2000 videos are skipped with a warning. Hidden files and unsupported extensions are ignored. Supported video extensions include `.mkv`, `.mp4`, `.avi`, `.m4v`, `.mov`, `.wmv`, `.mpg`, `.mpeg`, `.ts`, `.m2ts`, `.webm`, `.flv`, `.ogm`, `.divx`, and `.vob`.

### Does CineFold rename video files?

Yes, when the **Rename** switch is on (the default): movies become `Title (Year) [Quality].ext`, episodes become `Show - S01E01 - Episode title [Quality].ext`, and subtitles inherit the video's final name plus a normalized language suffix (`.fa.srt`, `.fa.forced.srt`). Turn **Rename** off to keep every original name.

### Does it work offline?

Previously fetched provider responses are cached for 30 days. New lookups and poster downloads need an internet connection.

### Does it support TV series or subtitle downloads?

TV series are supported: nested show and season folders, episode names, season posters, show-level manual matches, and separation under `TV Shows/`. Subtitle downloads are not supported; CineFold pairs subtitle files that already sit near the video (same folder or a `Subs/` subfolder) and renames them with the video.

## Limitations

- **Windows only.** Folder icons rely on Windows `desktop.ini` behavior.
- **Series numbering is conventional.** `S01E01` and `1x01` are understood; absolute or anime-style numbering is flagged for `REVIEW` and is not applied automatically.
- **One root folder per run.** Each run scans one browsed folder, at most 4 levels deep and 2000 video files.
- **Icons are all-or-nothing per folder.** A show or season folder that already has `desktop.ini` or an `.ico` is left untouched, even if its poster changed.
- **Icons depend on the filesystem.** Hidden/system attributes and custom folder icons are reliable on NTFS; exFAT, FAT32, and network shares may ignore them. CineFold warns instead of pretending it worked.
- **Manual matches are not saved.** A hand-picked movie or show applies to the current scan only; there is no persistent override list yet.
- **Subtitles are paired and renamed, never edited.** Contents and encoding are untouched; downloads and translation are not supported.
- **Weak subtitle matches need review.** A subtitle paired only by title (no year/stem/`SxxEyy` agreement) is marked with a warning; subtitles with no plausible video stay where they are.
- **Two providers.** Cinemeta (IMDb-keyed, no key) and TMDb (needs a key). There is no TVDB or local/NFO metadata provider.
- **No offline mode for new lookups.** The cache helps repeat scans only.
- **Folder names are capped at 120 characters.** Windows path limits can still affect other programs.
- **Unsigned alpha build.** Settings and behavior may change before 1.0.
- **No auto-update.** Download a newer release manually.
- **Network shares are untested.** Long UNC paths are handled, but Explorer icon behavior on a share may vary.

## Roadmap

These are planned, not available in 0.3.0-dev:

- **Absolute and anime numbering.** Map absolute episode numbers onto provider seasons automatically.
- **Saved manual matches.** Keep show and movie overrides between scans.
- **Subtitle downloads.** Fetch subtitles from subtitle providers (not implemented; pairing and renaming of existing files is available).

No release dates are promised. The [issue tracker](https://github.com/aliaghilii/cinefold/issues) is the place to discuss priorities.

## Contributing

Contributions are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the development setup, architecture rules, and pull request process.

Before opening a pull request:

```bash
pytest
ruff check .
ruff format --check .
python scripts/check_secrets.py
```

Small, focused changes with tests are easiest to review. Use conventional commit messages (`feat:`, `fix:`, `docs:`, `test:`, `chore:`).

## License and attribution

CineFold is released under the [MIT License](LICENSE).

Third-party libraries and licenses are listed in [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

<a href="https://www.themoviedb.org/"><img src="docs/images/tmdb-logo.svg" alt="TMDB" width="140"></a>

This product uses the TMDB API but is not endorsed or certified by TMDB.

Metadata and posters come from Cinemeta, the metadata addon shipped with Stremio, and from TMDb when that provider is selected.
