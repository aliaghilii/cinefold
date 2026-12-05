# CineFold

CineFold organizes a folder of messily named movie files. For every video it
finds, it looks up the movie on TMDb, creates a folder named from the
metadata (for example `{director}- {title} {year}`), moves the video and its
matching subtitle files into that folder, and sets the movie poster as the
folder icon on Windows.

```
Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
  -> Alfred Hitchcock- Frenzy 1972/Frenzy.1972.720p.BRrip.x264.YIFY.Sermovie.mkv
```

CineFold never overwrites an existing file or folder. Every run writes a JSON
log so it can be undone. A scan never changes any file.

## Requirements

* Windows 10 or later
* Python 3.11 or later (for running from source)
* A free TMDb API key (https://www.themoviedb.org/settings/api)

## Install from source

```bash
git clone https://github.com/aliaghilii/cinefold.git
cd cinefold
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
```

## Configure your TMDb key

Either in the GUI (Settings) or on the command line:

```bash
cinefold config set-key YOUR_KEY
```

The key is stored in `%APPDATA%\CineFold\config.json` and is never committed.

## Usage

Desktop GUI:

```bash
cinefold-gui
# or
python -m cinefold.gui
```

Command line:

```bash
cinefold preview "C:\path\to\movies"     # plan only, no changes
cinefold apply "C:\path\to\movies" --yes        # apply the ready matches
cinefold apply "C:\path\to\movies" --yes --include-review   # also apply flagged matches
cinefold apply "C:\path\to\movies" --yes --no-icon           # skip setting folder icons
cinefold undo                                 # undo the last run
```

`preview` is read-only. `apply` asks for confirmation and never overwrites.

## Folder template

The folder name template is configurable in Settings. Supported fields:
`{director}`, `{title}`, `{year}`, `{original_title}`, `{tmdb_id}`. `{title}`
is required. The default is `{director}- {title} {year}`.

## Third-party notices

CineFold depends on third-party libraries, including guessit (LGPL-3.0). See
[THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).

## License

MIT - see [LICENSE](LICENSE).

This product uses the TMDB API but is not endorsed or certified by TMDB.
```

We need to verify CLI commands: does `cinefold apply` exist? Let's check cli.py commands.<|end|><|start|>start to=run_terminal_command<|channel|>analysis <|constrain|>xml<|message|><rfl:parameter name="command">
cd "/c/Users/Ali Aghili/Desktop/Working" && sed -n '1,120p' src/cinefold/cli.py