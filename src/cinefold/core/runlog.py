"""Reading and writing apply-run logs used by Undo."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from cinefold.appinfo import APP_VERSION
from cinefold.core.models import RunLog
from cinefold.core.settings import config_dir


def runs_dir() -> Path:
    """Return the folder where run logs live."""
    return config_dir() / "runs"


def new_run_id(log_dir: Path) -> str:
    """Return a sortable, unique run id such as ``20261205-174530``."""
    base = datetime.now().strftime("%Y%m%d-%H%M%S")
    candidate = base
    suffix = 2
    while (log_dir / f"{candidate}.json").exists():
        candidate = f"{base}-{suffix}"
        suffix += 1
    return candidate


def new_log(*, run_id: str, root: Path, template: str) -> RunLog:
    return RunLog(
        run_id=run_id,
        started_at=datetime.now().isoformat(timespec="seconds"),
        finished_at=None,
        root=str(root),
        template=template,
        app_version=APP_VERSION,
    )


def write_log(path: Path, log: RunLog) -> None:
    """Write *log* atomically so a crash cannot leave a truncated file."""
    write_json(path, log.to_dict())


def write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, indent=2, ensure_ascii=False) + "\n"
    fd, tmp_name = tempfile.mkstemp(dir=str(path.parent), prefix=path.name, suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_name, path)
    finally:
        if os.path.exists(tmp_name):
            with contextlib.suppress(OSError):
                os.unlink(tmp_name)


def read_log(path: Path) -> dict[str, Any]:
    """Read a run log; raises ``OSError`` or ``ValueError`` on bad files."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or not isinstance(raw.get("entries"), list):
        raise ValueError(f"Not a run log: {path}")
    return raw
