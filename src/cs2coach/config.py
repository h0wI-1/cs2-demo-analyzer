"""config.json в app_dir()."""
from __future__ import annotations

import json
from typing import Any

from .paths import app_dir

DEFAULTS: dict[str, Any] = {
    "faceit_api_key": "",
    "downloads_token": "",
    "watch_dirs": [],
    "demo_count": 30,
    "lang": "ru",
    "llm_enabled": True,
}


def load_config() -> dict[str, Any]:
    cfg = dict(DEFAULTS)
    cfg["watch_dirs"] = []
    p = app_dir() / "config.json"
    if p.exists():
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                cfg.update({k: v for k, v in data.items()})
        except (OSError, ValueError):
            pass  # битый конфиг -> значения по умолчанию
    return cfg


def save_config(cfg: dict[str, Any]) -> None:
    merged = dict(DEFAULTS)
    merged.update(cfg)
    p = app_dir() / "config.json"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
