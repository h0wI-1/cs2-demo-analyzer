"""Рабочие каталоги приложения."""
from __future__ import annotations

import os
import sys
from pathlib import Path

SUBDIRS = ("demos", "cache", "reports", "models", "logs")


def app_dir() -> Path:
    """Корень данных приложения (создаётся вместе с подпапками).

    Переопределение: переменная окружения CS2COACH_HOME (удобно для тестов).
    """
    override = os.environ.get("CS2COACH_HOME")
    if override:
        base = Path(override)
    elif sys.platform.startswith("win"):
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "CS2Coach"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
        base = base / "cs2coach"
    base.mkdir(parents=True, exist_ok=True)
    for sub in SUBDIRS:
        (base / sub).mkdir(exist_ok=True)
    return base


def cache_dir(sha1: str) -> Path:
    d = app_dir() / "cache" / sha1
    d.mkdir(parents=True, exist_ok=True)
    return d
