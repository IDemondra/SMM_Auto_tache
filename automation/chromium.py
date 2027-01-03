"""Sélection et configuration de Chromium."""
from __future__ import annotations

import asyncio
import os
import sys
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from .. import automation as runtime

MOBILE_DEVICES = (
    "Xiaomi 18 Pro Max", "Vivo X500 Pro Max", "Oppo Find X10 Pro Max", "Motorola Signature 27",
    "Samsung Galaxy S26 Ultra", "Google Pixel 10 Pro XL", "OnePlus 15",
)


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
    if not headless and _is_termux():
        options["args"].extend(["--window-position=0,0", "--start-maximized"])
    if proxy:
        options["proxy"] = {"server": proxy, "bypass": "<-loopback>"}
        options["args"].extend([
            "--disable-quic", "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ])
    return options


def _is_termux() -> bool:
    if os.getenv("TERMUX_VERSION"):
        return True
    termux_root = "/data/data/com.termux"
    return Path(termux_root).exists() or termux_root in sys.executable or termux_root in sys.prefix


def _mobile_mode(cfg: dict) -> bool:
    return _is_termux() if cfg.get("mobile") is None else bool(cfg["mobile"])


def _context_kw(cfg: dict, *, headless: bool = True) -> dict:
    """La page visible sous Termux suit la surface réelle de Chromium."""
    native = not headless and _is_termux()
    options = {"no_viewport": True} if native else {}
    if _mobile_mode(cfg):
        options["has_touch"] = True
        # Playwright interdit is_mobile et device_scale_factor avec no_viewport.
        if not native:
            light = headless and cfg.get("data_saver") and cfg.get("low_resolution_images", True)
            options.update(viewport={"width": 390, "height": 844}, is_mobile=True, device_scale_factor=1 if light else 2)
    return options


async def _apply_mobile_profile(page, prof: dict | None) -> None:
    """Utiliser la version du processus déjà ouvert, avant la première navigation."""
    model = (prof or {}).get("mobile_device")
    device = f"Android 17; {model}" if model in MOBILE_DEVICES else "Android 13; Pixel 7 Build/TQ3A.230901.001"
    version = page.context.browser.version
    agent = (f"Mozilla/5.0 (Linux; {device}) AppleWebKit/537.36 (KHTML, like Gecko) "
             f"Chrome/{version} Mobile Safari/537.36")
    session = await page.context.new_cdp_session(page)
    await session.send("Emulation.setUserAgentOverride", {"userAgent": agent})


async def _fit_x11(session, bounds: dict) -> None:
    window = await session.send("Browser.getWindowForTarget")
    current = window["bounds"]
    if current["windowState"] not in ("normal", "maximized"):
        return
    if all(abs(current.get(key, 0) - value) <= 1 for key, value in bounds.items()):
        return

    target = {"windowId": window["windowId"]}
    if current["windowState"] == "maximized":
        # Certains serveurs X conservent les dimensions de l’orientation précédente.
        await session.send("Browser.setWindowBounds", {**target, "bounds": {"windowState": "normal"}})
    await session.send("Browser.setWindowBounds", {**target, "bounds": bounds})
    actual = (await session.send("Browser.getWindowBounds", target))["bounds"]
    # La largeur minimale d’une fenêtre normale peut dépasser celle d’un écran étroit.
    if actual["width"] > bounds["width"] + 1 or actual["height"] > bounds["height"] + 1:
        await session.send("Browser.setWindowBounds", {**target, "bounds": {"windowState": "maximized"}})


async def _watch_x11(page) -> None:
    """Sans gestionnaire de fenêtres, X11 peut changer de taille sans redimensionner Chromium."""
    from playwright.async_api import Error as PlaywrightError

    session = None
    previous = None
    try:
        session = await page.context.new_cdp_session(page)
        while not page.is_closed():
            try:
                bounds = await page.evaluate("""() => ({
                    left: screen.availLeft, top: screen.availTop,
                    width: screen.availWidth, height: screen.availHeight
                })""")
            except PlaywrightError:  # Une navigation peut remplacer le document pendant la lecture.
                await asyncio.sleep(1)
                continue
            if bounds != previous and bounds["width"] > 0 and bounds["height"] > 0:
                await _fit_x11(session, bounds)
                previous = bounds
            await asyncio.sleep(1)
    except PlaywrightError:
        if not page.is_closed():
            runtime.log.info("Redimensionnement X11 indisponible. Chromium conserve la taille de sa fenêtre.")
    finally:
        if session is not None:
            with suppress(PlaywrightError):
                await session.detach()


@asynccontextmanager
async def _window_size(page):
    if not _is_termux():
        yield
        return
    watcher = asyncio.create_task(_watch_x11(page))
    try:
        yield
    finally:
        watcher.cancel()
        with suppress(asyncio.CancelledError):
            await watcher


@asynccontextmanager
async def _manual_page(cfg: dict, directory: Path, prof: dict):
    from playwright.async_api import async_playwright

    launch = _launch_kw(cfg, headless=False)
    async with async_playwright() as pw:
        context = await pw.chromium.launch_persistent_context(
            str(directory), **launch, **_context_kw(cfg, headless=False))
        try:
            page = context.pages[0] if context.pages else await context.new_page()
            if _mobile_mode(cfg):
                await _apply_mobile_profile(page, prof)
            async with _window_size(page):
                yield page
        finally:
            await context.close()
