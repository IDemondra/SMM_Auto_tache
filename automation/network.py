"""Économie de données limitée à la page d'une tâche Instagram."""
from __future__ import annotations

from contextlib import asynccontextmanager, suppress

from .. import automation as runtime

_VIDEO_PATTERNS = [
    {"urlPattern": f"*://*:*/*.{extension}", "block": True}
    for extension in ("mp4", "webm", "m4s", "m3u8", "mpd")
]


@asynccontextmanager
async def task_network(page, cfg: dict, task: dict, *, keep: bool):
    from playwright.async_api import Error as PlaywrightError

    saver = cfg.get("data_saver")
    measure = cfg.get("network_usage_stats")
    disable_cache = saver and not cfg.get("preserve_browser_cache", True)
    limit_video = (saver and cfg.get("reduce_video_preload", True)
                   and task.get("instruction") in ("like", "comment", "follow"))
    session = None
    received = 0

    def finished(event):
        nonlocal received
        received += max(0, event["encodedDataLength"])

    try:
        if measure or disable_cache or limit_video:
            try:
                session = await page.context.new_cdp_session(page)
                await session.send("Network.enable")
                if measure:
                    session.on("Network.loadingFinished", finished)
                if disable_cache:
                    await session.send("Network.setCacheDisabled", {"cacheDisabled": True})
                if limit_video:
                    # Les routes Playwright désactiveraient aussi le cache des scripts et des images.
                    await session.send("Network.setBlockedURLs", {"urlPatterns": _VIDEO_PATTERNS})
            except PlaywrightError as error:
                runtime.log.warning("Réglages réseau indisponibles (%s)", type(error).__name__)
        yield
        if keep and saver and cfg.get("stop_idle_downloads", True):
            try:
                # Libérer le document après les contrôles et les captures, en gardant le profil ouvert.
                await page.goto("about:blank", wait_until="commit", timeout=2000)
            except PlaywrightError as error:
                runtime.log.warning("Mise en veille de l’onglet impossible (%s)", type(error).__name__)
    finally:
        if session is not None:
            with suppress(PlaywrightError):
                await session.detach()
            if measure:
                task["network_bytes"] = task.get("network_bytes", 0) + received
                runtime.log.info("Données reçues pour la tâche · %.2f Mo", task["network_bytes"] / 1_000_000)
