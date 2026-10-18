from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


def state_home() -> Path:
    configured = os.getenv("DELPHI_HOME")
    return Path(configured).expanduser().resolve() if configured else Path.cwd() / ".kvasir" / "delphi"


def config_path() -> Path:
    return state_home() / "idea-spark" / "config.json"


def load_config() -> dict[str, Any]:
    try:
        data = json.loads(config_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}
