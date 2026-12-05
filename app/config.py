from __future__ import annotations

import sys
from pathlib import Path


APP_NAME = "Link Studio"
APP_VERSION = "1.0.0"
SCAN_TIMEOUT = 8.0


def application_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    if getattr(sys, "_MEIPASS", None):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent.parent
