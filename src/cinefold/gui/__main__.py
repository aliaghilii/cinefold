"""Allow ``python -m cinefold.gui`` to start the desktop application."""

from __future__ import annotations

from cinefold.gui.app import main

if __name__ == "__main__":
    raise SystemExit(main())
