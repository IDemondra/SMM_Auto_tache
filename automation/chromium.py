"""Sélection et configuration de Chromium."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from .. import automation as runtime


def _chromium_path(cfg: dict) -> str:
    for cand in (
        cfg.get("browser_executable_path", ""),
        os.getenv("CHROMIUM_PATH", ""),
        "/data/data/com.termux/files/usr/bin/chromium-browser",  # Termux
        "/data/data/com.termux/files/usr/bin/chromium",
    ):
        if cand and Path(cand).is_file():
            return str(cand)
    return ""


def _launch_kw(cfg: dict, headless: bool = True, *, proxy: str | None = None) -> dict:
    executable = runtime._chromium_path(cfg)
    if "com.termux" in executable:
        os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", "0")
    options = dict(
        headless=headless,
        executable_path=executable or None,
        args=["--no-sandbox", "--disable-dev-shm-usage"],
    )
    if proxy:
        options["proxy"] = {"server": proxy, "bypass": "<-loopback>"}
        options["args"].extend([
            "--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ])
    return options


def _is_mobile(cfg: dict) -> bool:
    """Mobile explicite, sinon détection Termux/Android de l'appareil compagnon.

    Le user-agent du navigateur n'existe qu'après création du contexte :
    impossible de s'en servir pour décider de ce même contexte.
    """
    setting = cfg.get("mobile")
    if setting is not None:
        return bool(setting)
    if os.getenv("TERMUX_VERSION"):
        return True
    termux_root = "/data/data/com.termux"
    return Path(termux_root).exists() or termux_root in sys.executable or termux_root in sys.prefix


def _context_kw(cfg: dict) -> dict:
    """Vue mobile pour Termux/phone (Chromium uniquement) : écran tactile Android."""
    if not _is_mobile(cfg):
        return {}
    return dict(
        viewport={"width": 390, "height": 844},
        is_mobile=True,
        has_touch=True,
        device_scale_factor=2,
        user_agent=("Mozilla/5.0 (Linux; Android 13; Pixel 7 Build/TQ3A.230901.001) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Mobile Safari/537.36"),
    )
