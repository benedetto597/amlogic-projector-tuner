"""User configuration storage outside the repository."""

from __future__ import annotations

import json
import os
from pathlib import Path
import sys
from typing import Any

APP_DIR_NAME = "amlogic-projector-tuner"
CONFIG_FILENAME = "config.json"
KNOWN_KEYS = ("adb_path", "last_address", "device_name", "device_mac", "host")


def config_path() -> Path:
    """Return the platform-specific path to config.json."""
    if sys.platform == "win32":
        appdata = os.environ.get("APPDATA")
        base = Path(appdata) if appdata else Path.home() / "AppData" / "Roaming"
    else:
        base = Path.home() / ".config"
    return base / APP_DIR_NAME / CONFIG_FILENAME


def load_config(path: Path | None = None) -> dict[str, Any]:
    """Load JSON configuration, returning an empty dict if missing or corrupt."""
    target = path if path is not None else config_path()
    try:
        raw = target.read_text(encoding="utf-8")
        data = json.loads(raw)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_config(cfg: dict[str, Any], path: Path | None = None) -> None:
    """Write JSON configuration with UTF-8 encoding and 2-space indentation."""
    target = path if path is not None else config_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
