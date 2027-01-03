"""Gestion du navigateur Playwright et des contextes de navigation."""
from __future__ import annotations

from contextlib import AsyncExitStack, asynccontextmanager

from .. import automation as runtime
from ..config.paths import profile_path
from .chromium import _apply_mobile_profile, _context_kw, _launch_kw, _mobile_mode, _window_size
from .profiles import (
    _INSTAGRAM_VIEWER,
    InstagramSessionChallenge,
    instagram_session_issue,
    profile_key,
    read_instagram_viewer,
    verified_profile_label,
)


async def _dismiss_interstitial(page) -> None:
    """Ferme les boîtes qui bloquent la page (ex. mobile Instagram :
    « Save your login info? » -> Not now), sans rien valider d'autre."""
    for txt in ("Not now", "Pas maintenant", "Plus tard"):
        loc = page.get_by_role("button", name=txt, exact=True).first
        try:
            if await loc.count() > 0 and await loc.is_visible():
                await loc.click(timeout=3000)
                runtime.log.info("Interstitiel fermé via '%s'", txt)
                await page.wait_for_timeout(1000)
                return
        except Exception:
            continue


class TaskBrowser:
    """Un seul profil ouvert par série. Les appels sont sérialisés par le compagnon."""

    def __init__(self, profiles: dict[str, str]):
        self._stack = AsyncExitStack()
        self._page = None
        self._key = None
        self._verified_key = None
        self._mobile = False
        self.set_profiles(profiles)
        self._observed = {}
        self.crashed = False

    def set_profiles(self, profiles: dict[str, str]) -> None:
        self._users = {key: name for name, key in profiles.items()}

    async def check_user(self, prof, *, require_username: bool = False) -> str:
        issue = instagram_session_issue(self._page.url)
        if issue:
            raise InstagramSessionChallenge(issue)
        key = profile_key(prof)
        alias = str(prof.get("distributor_label") or "").strip()
        viewer = await self._page.evaluate(_INSTAGRAM_VIEWER)
        if not viewer:
            if self._verified_key == key:
                return self._observed.get(key, "") if alias else self._users[key]
            if not require_username and (alias or not verified_profile_label(prof)):
                return ""
            # L'alias du distributeur ne prouve pas l'identité de l'auteur d'un commentaire.
            check = await self._page.context.new_page()
            try:
                if self._mobile:
                    await _apply_mobile_profile(check, prof)
                viewer = await read_instagram_viewer(check)
            finally:
                await check.close()
        expected = self._users[key]
        if alias:
            expected = self._observed.setdefault(key, viewer)
        if viewer.casefold() != expected.casefold():
            raise RuntimeError("Le compte Instagram actif a changé. Vérifie le profil avant de reprendre.")
        self._verified_key = key
        return viewer

    async def close(self):
        self._page = self._key = self._verified_key = None
        try:
            await self._stack.aclose()
        except Exception as error:
            runtime.log.warning("Fermeture du navigateur interrompue (%s)", type(error).__name__)

    def _crashed(self, page):
        if page is self._page:
            self.crashed = True
            self._key = None

    @asynccontextmanager
    async def page_for(self, prof, cfg, base, proxy, route_handler, *, keep):
        from playwright.async_api import async_playwright

        directory = profile_path(base, prof["user_data_dir"]).resolve() if prof and prof.get("user_data_dir") else None
        key = (profile_key(prof), directory) if keep else None
        self.crashed = False
        success = False
        try:
            if not keep or key != self._key or self._page.is_closed():
                await self.close()
                if keep and any(p is not prof and p.get("user_data_dir")
                                and profile_path(base, p["user_data_dir"]).resolve() == directory for p in cfg["logins"]):
                    raise RuntimeError("Deux profils utilisent le même dossier de session.")
                headless = bool(cfg.get("headless", True))
                launch_kw = _launch_kw(cfg, headless=headless, proxy=proxy)
                context_kw = _context_kw(cfg, headless=headless)
                pw = await self._stack.enter_async_context(async_playwright())
                if directory:
                    context = await pw.chromium.launch_persistent_context(
                        str(directory), **launch_kw, **context_kw)
                    self._stack.push_async_callback(context.close)
                    page = context.pages[0] if context.pages else await context.new_page()
                else:
                    browser = await pw.chromium.launch(**launch_kw)
                    self._stack.push_async_callback(browser.close)
                    context = await browser.new_context(**context_kw, service_workers="block")
                    if route_handler is not None:
                        await context.route("**/*", route_handler)
                    page = await context.new_page()
                self._mobile = _mobile_mode(cfg)
                if self._mobile:
                    await _apply_mobile_profile(page, prof)
                if not headless:
                    await self._stack.enter_async_context(_window_size(page))
                if prof:
                    await runtime._load_cookies(page, prof, base)
                self._page, self._key = page, key
                if keep:
                    page.on("crash", self._crashed)
            yield self._page
            if self.crashed:
                raise RuntimeError("Page crashed")
            success = True
        finally:
            if not keep or not success:
                await self.close()
