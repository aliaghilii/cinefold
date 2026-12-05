"""Allow ``python -m cinefold`` to run the CLI."""

from __future__ import annotations

from cinefold.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
