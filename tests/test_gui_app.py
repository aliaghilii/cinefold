"""The GUI entry point imports and parses arguments without opening a window."""

from __future__ import annotations

import pytest

from cinefold.appinfo import APP_DISPLAY_NAME, APP_VERSION
from cinefold.gui import app


def test_gui_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        app.main(["--version"])

    assert exit_info.value.code == 0
    assert f"{APP_DISPLAY_NAME} {APP_VERSION}" in capsys.readouterr().out
