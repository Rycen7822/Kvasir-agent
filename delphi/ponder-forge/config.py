from __future__ import annotations

import os
from pathlib import Path


def state_dir(home: Path | None = None) -> Path:
    configured = os.getenv("DELPHI_HOME")
    root = home if home is not None else (
        Path(configured).expanduser().resolve() if configured else Path.cwd() / ".kvasir" / "delphi")
    return root / "ponder_forge"


def runs_dir(home: Path | None = None) -> Path:
    return state_dir(home) / "runs"


def db_path(home: Path | None = None) -> Path:
    return state_dir(home) / "state.sqlite3"
