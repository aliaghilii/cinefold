**English** | [فارسی](README.fa.md)

# CineFold

[![CI](https://github.com/aliaghilii/cinefold/actions/workflows/ci.yml/badge.svg)](https://github.com/aliaghilii/cinefold/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
[![Latest release](https://img.shields.io/github/v/release/aliaghilii/cinefold?label=release)](https://github.com/aliaghilii/cinefold/releases/latest)

**CineFold turns a flat folder of messy movie files into clean movie folders, named from TMDb metadata, with the poster as the folder icon.**

Release tags, group names, and random suffixes make a movie collection hard to browse. CineFold reads each file name, finds the movie on TMDb, creates a folder such as `Alfred Hitchcock- Frenzy 1972`, moves the video and its matching subtitles inside, and gives the folder its poster.

```text
Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
  -> Alfred Hitchcock- Frenzy 1972/
       Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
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
- [Get a free TMDb API key](#get-a-free-tmdb-api-key)
- [Quick start](#quick-start)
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

1. It reads the file name and looks up the movie on TMDb.
2. It shows a plan first. A scan never changes a file.
3. Only confident matches are selected. Anything uncertain is marked for review.
4. You approve the moves. Existing files and folders are never overwritten.
5. If you change your mind, Undo puts the files back.

## Features

- **Messy name parsing.** Handles release tags, group names, years, and multi-word titles. `guessit` is combined with a fallback parser for names it truncates.
- **TMDb metadata.** Uses the localized title, original title, year, director, TMDb id, and poster.
- **Clean folders.** Creates a folder from a template and moves the video into it. Video files keep their original names.
- **Subtitle sidecars.** Moves subtitles that share the video's base name (`.srt`, `.ass`, `.sub`, `.vtt`) into the same folder.
- **Poster folder icons.** Writes `folder.ico` and `desktop.ini` so Explorer shows the poster. Existing icons are left untouched.
- **Preview first.** The GUI and `cinefold preview` are read-only.
- **Review before applying.** `READY`, `REVIEW`, `SKIP`, and `ERROR` rows make uncertainty visible instead of guessing silently.
- **Manual match picker.** For any `READY`, `REVIEW`, or `ERROR` row, **Change match…** searches TMDb, lists up to eight results with poster, title, year, and director, and accepts a pasted TMDb movie id or link. The row is re-planned and stays unchecked until you tick it.
- **Safe by default.** Never overwrites a file or folder. Every apply run that moves a file writes a JSON log.
- **Undo.** Restores the files moved by a run and removes only the icon files and empty folders that run created.
- **GUI and CLI.** The desktop app is for browsing and reviewing; the CLI is for repeatable runs and scripting.
- **Custom templates.** Choose the folder name format, for example `{title} ({year})`.
- **Unicode and long paths.** Persian and other Unicode names are supported, and file operations are long-path aware.
- **Local only.** No telemetry. CineFold contacts TMDb for metadata and posters; responses are cached locally.

## Install

> Prebuilt Windows builds are published on the [Releases](https://github.com/aliaghilii/cinefold/releases) page. CineFold is at `0.1.0` alpha. If the Releases page has no build yet, use [Run from source](#run-from-source).

Requirements: **Windows 10 or later** and a free TMDb API key.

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
| TMDb cache | `%APPDATA%\CineFold\cache\tmdb\` |

The configuration file stores the API key in plain text. Keep it private and never commit it.

## Get a free TMDb API key

CineFold needs a TMDb API key. It is free for personal use.

1. Create an account at [themoviedb.org](https://www.themoviedb.org/signup) and verify your email address.
2. Sign in, open your profile menu, and go to **Settings**.
3. Open the **API** section and choose **Request an API key**.
4. Choose the **Developer** option and accept the terms of use.
5. Fill in the short form. For a personal project you can use:
   - **Type of use:** personal
   - **Application name:** CineFold
   - **Application URL:** `https://github.com/aliaghilii/cinefold`
   - **Application summary:** a desktop tool that organizes local movie files using TMDb metadata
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

TMDb occasionally changes the labels on that page. Look for the API section under account settings if the wording is different.

## Quick start

### GUI

Start the app:

```bash
cinefold-gui
```

Or launch **CineFold** from the Start menu.

1. Open **Settings**, paste your TMDb API key, and click **Save**.
2. Choose the folder with your loose movie files, for example `D:\Movies`.
3. Click **Scan**. Nothing is moved; CineFold only reads the folder and queries TMDb.
4. Review the table. **READY** rows are selected. **REVIEW** rows are not selected.
5. Double-click a row to see the parsed title, TMDb match, score, and target folder. If the movie is wrong, select the row and click **Change match…**.
6. Tick a **REVIEW** row (or a row you changed by hand) only when the match is correct. Ticking it approves that row for this run.
7. Click **Apply selected** and confirm.
8. If the result is wrong, click **Undo last run**.

### CLI

All commands take the folder that contains the loose movie files:

```bash
# Read-only: show what would happen
cinefold preview "D:\Movies"

# Apply only the confident matches
cinefold apply "D:\Movies" --yes

# Apply confident matches and approve every REVIEW row
cinefold apply "D:\Movies" --yes --include-review

# Override the match for one file with a TMDb movie id
cinefold apply "D:\Movies" --yes --match "Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv=573"

# Skip folder icons
cinefold apply "D:\Movies" --yes --no-icon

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
| `cinefold apply "D:\Movies" --match "FILE=TMDB_ID"` | Uses that TMDb movie for one file; repeatable. Works with `preview` too. |
| `cinefold apply "D:\Movies" --yes --no-icon` | Applies without setting folder icons. |
| `cinefold undo` | Undoes the newest run that has not been undone. |
| `cinefold undo --list` | Lists recorded runs. |
| `cinefold undo --run 20261206-101500` | Undoes a specific run. |
| `cinefold config show` | Shows the config path, masked key, template, icon setting, and language. |
| `cinefold config set-key` | Stores the TMDb API key. |
| `cinefold config set-template "{title} ({year})"` | Changes the folder template. |
| `cinefold config set-language fa-IR` | Uses Persian metadata where TMDb provides it. |

### The Frenzy example

Given this file in `D:\Movies`:

```text
Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
```

with the default template, CineFold creates:

```text
D:\Movies\Alfred Hitchcock- Frenzy 1972\Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
```

The video keeps its release name. Only the folder is cleaned up. A matching `Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.srt` would move with it.

## How matching and review work

CineFold parses the file name, searches TMDb, scores the candidates, and then decides whether the result is safe to apply.

| Status | Meaning | What happens |
| --- | --- | --- |
| `READY` | A confident match. | Selected by default in the GUI and applied by CLI `apply --yes`. |
| `REVIEW` | A possible match that needs a human decision. | Unchecked in the GUI. Tick it to approve. CLI needs `--include-review` to apply it. |
| `SKIP` | No action is possible or needed. | The target already exists, or another file in the batch would create the same folder. Nothing is moved. |
| `ERROR` | The file cannot be planned. | No usable title, no TMDb match, a TMDb failure, or an empty folder name. Nothing is moved. |

A match becomes `REVIEW` when:

- the parsed file name has low confidence;
- two TMDb candidates are almost equally plausible;
- the best match scores below the acceptance threshold;
- the template uses `{director}` but TMDb has no director for that movie.

CLI `--include-review` approves every `REVIEW` row in that run. In the GUI, only the rows you tick are approved, which is the safer choice for a mixed folder.

For details, double-click a row in the GUI. It shows the parsed title and year, parse confidence, TMDb title and year, director, match score, target folder, and the reason for the status.

### Changing a match by hand

Select a row (any `READY`, `REVIEW`, or `ERROR` row) and click **Change match…**. The dialog searches TMDb in the background and shows up to eight results with a poster thumbnail, title, year, and director when TMDb has one. You can retry the search with another title or year, or paste a TMDb movie id or a `themoviedb.org/movie/...` link.

Picking a result re-plans that row: the folder name is rendered from your template again and the poster of the chosen movie is used for the folder icon. The row is marked as matched by hand and stays unchecked, so you still decide whether to apply it. A chosen movie that would collide with an existing folder is shown as `SKIP`.

Manual choices are kept for the current scan only. A new scan starts from the automatic match again. On the command line, the same override is available as `--match "FILE=TMDB_ID"`.

## Folder templates

The folder name is built from a template. Set it in **Settings** or with `cinefold config set-template`.

| Field | Value | Required |
| --- | --- | --- |
| `{title}` | TMDb title, localized by the TMDb language setting | Yes |
| `{original_title}` | Original-language title | No |
| `{year}` | Release year | No |
| `{director}` | First credited director | No |
| `{tmdb_id}` | Numeric TMDb movie id | No |

Examples for `Frenzy` (1972, directed by Alfred Hitchcock, TMDb id 573):

| Template | Result |
| --- | --- |
| `{director}- {title} {year}` (default) | `Alfred Hitchcock- Frenzy 1972` |
| `{title} ({year})` | `Frenzy (1972)` |
| `{director} - {title} ({year})` | `Alfred Hitchcock - Frenzy (1972)` |
| `{title} [{tmdb_id}]` | `Frenzy [573]` |
| `{original_title} ({year})` | `Frenzy (1972)` |

`{title}` is required. When a field has no value, CineFold removes it along with separators that would dangle, so `{director}- {title} {year}` with no director still produces `Frenzy 1972`.

The rendered name is made safe for Windows: illegal characters become spaces, reserved device names get a `_` prefix, and long names are truncated to 120 characters. Changing the template affects future runs only; it does not rename existing folders.

With `cinefold config set-language fa-IR`, `{title}` uses the Persian title when TMDb has one, while `{original_title}` keeps the original title.

## Safety and Undo

### Preview is read-only

`cinefold preview` and the GUI **Scan** button only read the folder and query TMDb. They do not create, move, rename, or delete anything.

### Apply is explicit

The CLI moves files only with `--yes`. The GUI asks for confirmation and shows how many files will move, including any `REVIEW` rows you ticked.

### Nothing is overwritten

Before planning, CineFold checks the target folder, the target video, and matching subtitles. If any of them already exist, the row becomes `SKIP` or fails instead of replacing them. The check is repeated immediately before each move. A target folder or file that exists is never overwritten.

### Every run that moves files has a log

A run log is written **before** the first move and updated after every file:

```text
%APPDATA%\CineFold\runs\20261206-101500.json
```

The log records the source and target of every file, subtitle moves, icon files created, warnings, and failures.

### What Undo restores and removes

`cinefold undo` (or **Undo last run** in the GUI):

- moves every video and subtitle recorded as moved back to its original path;
- deletes only the `folder.ico` and `desktop.ini` files recorded for that run;
- removes a folder only if that run created it and it is now empty;
- skips a file if the target is missing or the original path is occupied again;
- marks the log as undone; the next `cinefold undo` moves on to the previous run, and `undo --run <id>` refuses an already-undone run.

Undo is not a backup. Files you add or move after the run can prevent a clean restore, and files deleted by another program cannot be recovered.

### Folder icons

CineFold writes `folder.ico` and `desktop.ini` in the new movie folder and marks the folder read-only, which is how Windows applies a custom folder icon. The attribute does not make the movie files read-only. If a folder already has an icon or a `desktop.ini`, CineFold leaves it untouched. An icon failure is a warning and does not block the video move.

## FAQ

### The folder icon did not change

Explorer caches folder icons aggressively. Try these steps in order:

1. Press `F5` in the folder, then close and reopen the Explorer window.
2. Turn on hidden items and check that `folder.ico` and `desktop.ini` exist inside the movie folder.
3. Rebuild the icon cache from Command Prompt:

   ```bat
   ie4uinit.exe -show
   ```

4. Restart Explorer: open Task Manager, find **Windows Explorer**, and click **Restart**.
5. If the icon is still stale, clear the cache from PowerShell:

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

To replace the match, select the row and click **Change match…**. Search with a clearer title or year, or paste the correct TMDb movie id or link, and pick the result. The row is re-planned and stays unchecked until you tick it. On the command line, use `cinefold apply "D:\Movies" --yes --match "FILE=TMDB_ID"`.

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

The scan is not recursive: it looks only at files directly inside the chosen folder. Hidden files and unsupported extensions are ignored. Supported video extensions include `.mkv`, `.mp4`, `.avi`, `.m4v`, `.mov`, `.wmv`, `.mpg`, `.mpeg`, `.ts`, `.m2ts`, `.webm`, `.flv`, `.ogm`, `.divx`, and `.vob`.

### Does CineFold rename video files?

No. It creates a folder and moves the video into it with its original name. Subtitles are also moved with their original names.

### Does it work offline?

Previously fetched TMDb responses are cached for 30 days. New lookups and poster downloads need an internet connection.

### Does it support TV series or subtitle downloads?

Not yet. It handles movies only, and it moves subtitle files that already sit next to the video. See [Roadmap](#roadmap).

## Limitations

- **Windows only.** Folder icons rely on Windows `desktop.ini` behavior.
- **Movies only.** TV series, episodes, and season folders are not supported.
- **One flat folder at a time.** The scan is not recursive, and one run handles one root folder.
- **Video names are not changed.** Only the folder name is generated from TMDb.
- **Manual matches are not saved.** A hand-picked TMDb movie applies to the current scan only; there is no persistent override list yet.
- **Subtitles are only moved.** They are not downloaded, translated, renamed, or synchronized.
- **No subtitle matching beyond the base name.** A subtitle must have the same base name as the video.
- **TMDb only.** There is no IMDb, TVDB, or local metadata provider.
- **No offline mode for new lookups.** The cache helps repeat scans only.
- **Folder names are capped at 120 characters.** Windows path limits can still affect other programs.
- **Unsigned alpha build.** Settings and behavior may change before 1.0.
- **No auto-update.** Download a newer release manually.
- **Network shares are untested.** Long UNC paths are handled, but Explorer icon behavior on a share may vary.

## Roadmap

These are planned, not available in 0.1.0:

- **TV series support.** Recognize episode names, group episodes into season folders, and use series metadata.
- **Subtitle improvements.** Download or select subtitles and rename them to match the video automatically.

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
