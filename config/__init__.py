"""Chargement des fichiers locaux de configuration."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

_DATA_OPTIONS = (
    "data_saver", "low_resolution_images", "reduce_video_preload",
    "preserve_browser_cache", "stop_idle_downloads", "network_usage_stats",
)


def configure_console() -> None:
    # Sous Windows, une sortie redirigée peut utiliser cp1252 et échouer au premier emoji.
    if sys.platform == "win32":
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8")


def load_env(base: Path) -> None:
    path = base / ".env"
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip("\"'"))


def load_config(base: Path, *, fallback: Path | None = None) -> dict:
    cfg: dict = {
        "main_domain": "",
        "visit_wait_seconds": 2,
        "task_timeout_seconds": 180,
        "mobile": None,  # None = auto (Termux détecté), true/false force la vue
        **dict.fromkeys(_DATA_OPTIONS, True),
        "screenshot_on_success": True,
        "inter_task_delay_max_seconds": 0,
        "instagram_tasks_per_account": 0,
        "headless": True,
        "browser_executable_path": "",
        "generic_click_texts": [],
        "login": {
            "enabled": False,
            "url": "",
            "username_selector": "input[name='username']",
            "password_selector": "input[name='password']",
            "submit_selector": "button[type='submit']",
        },
        "scenarios": [],
    }
    path = base / "config.json"
    if fallback is not None and not path.exists():
        path = fallback
    if path.exists():
        cfg.update(json.loads(path.read_text(encoding="utf-8")))
    limit = cfg["instagram_tasks_per_account"]
    if type(limit) is not int or limit < 0:
        raise ValueError("instagram_tasks_per_account doit être un entier positif ou nul.")
    for option in _DATA_OPTIONS:
        if not isinstance(cfg[option], bool):
            raise ValueError(f"{option} doit valoir true ou false.")
    return cfg
