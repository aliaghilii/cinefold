# Documentation assets

This folder holds the screenshots used by [README.md](../README.md) and [README.fa.md](../README.fa.md). The Markdown files already reference these exact paths, so adding the files is enough; no README edit is needed.

## Screenshots to provide

| File | Used for | Suggested size | What to show |
| --- | --- | --- | --- |
| `docs/images/before.png` | Hero "Before" image | 1600 × 900 px, 16:9, PNG, under 400 KB | An Explorer window with a flat folder of messy movie files, preferably using the Frenzy example. |
| `docs/images/after.png` | Hero "After" image | 1600 × 900 px, 16:9, PNG, under 400 KB | The same folder after a run: one folder per movie, poster icons visible, no loose video files. |
| `docs/images/gui.png` | GUI screenshot | 1600 × 980 px (or the native 1240 × 760 window), PNG, under 700 KB | The CineFold window after a scan, with at least one `READY` row and one `REVIEW` row visible. |

Guidelines:

- Use the dark theme so the screenshots match the app and GitHub dark mode.
- Use a generic root such as `D:\Movies`. Do not show a personal user name, email address, taskbar account, notification, or private file name.
- Hide unrelated desktop icons and windows.
- Keep the text readable when the image is displayed at about 900 px wide on GitHub.
- Screenshots should show the current UI. Regenerate them if the window layout changes.

Until the image files are added, GitHub shows a broken image for the three placeholders. That is expected.

`docs/images/tmdb-logo.svg` is the official TMDb logo used for attribution in both READMEs. It is already included from [TMDb's brand assets](https://www.themoviedb.org/about/logos-attribution); do not replace it with a modified logo.

## README status

The READMEs describe the current `0.1.0` app. These items are placeholders or depend on work outside the current app build:

- **Screenshots:** `before.png`, `after.png`, and `gui.png` are not committed yet.
- **Release downloads:** no GitHub release has been published yet. The install section points to the Releases page and tells readers to use the source install if no build is available.
- **Latest release badge:** the badge will show no release until the first tagged release is published.
- **TV series and subtitle downloads:** both are clearly marked as roadmap items, not current features.
- **Manual match choices:** the GUI picker and CLI `--match` exist, but a hand-picked movie is remembered for the current scan only. Both READMEs state this in the limitations section.
