"""Connexion aux sites, manuelle ou avec les identifiants locaux."""
from __future__ import annotations

import asyncio
import os
from pathlib import Path

from .. import automation as runtime
from ..config.paths import profile_path
from .chromium import _context_kw, _launch_kw
from .links import web_host
from .profiles import (
    _domain_core,
    ensure_instagram_profile,
    find_login_profile,
    rename_generic_instagram_profile,
    save_instagram_profile,
    valid_profile_name,
)


async def manual_login(domain_arg: str, *, cfg: dict, base: Path) -> None:
    """Connexion manuelle dans une vraie fenêtre (PC) : la session du profil
    (cookies) est sauvegardée dans sessions/<réseau>/ et réutilisée par le bot."""
    domain, separator, account = domain_arg.partition(":")
    named = separator and _domain_core(domain) == "instagram"
    if named and not valid_profile_name(account.removeprefix("@")):
        raise SystemExit("Pseudo Instagram invalide. Exemple : python -m smm --login instagram.com:alice")
    prof = find_login_profile(domain_arg, cfg)
    created = False
    if not prof and named:
        prof = ensure_instagram_profile(account, cfg=cfg, base=base, persist=False)
        created = True
    if not prof:
        domaines = ", ".join(p.get("domain", "?") for p in cfg.get("logins", [])) or "(aucun profil)"
        raise SystemExit(f"Aucun profil pour '{domain_arg}'. Profils configurés : {domaines}")
    launch_kw = _launch_kw(cfg, headless=False)
    from playwright.async_api import async_playwright

    data_dir = prof.get("user_data_dir") or f"sessions/{prof['domain'].split('.')[0]}"
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(profile_path(base, data_dir)), **launch_kw, **_context_kw(cfg)
        )
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            if not prof.get("user_data_dir") and prof.get("cookies_file"):
                await runtime._load_cookies(page, prof, base)
            await page.goto(prof.get("url") or f"https://{prof['domain']}",
                            wait_until="domcontentloaded", timeout=60000)
            print(f"Connecte-toi à {prof['domain']} dans la fenêtre ouverte, puis reviens ici.")
            await asyncio.to_thread(input, "Après connexion réussie, appuie sur Entrée pour sauvegarder la session… ")
        finally:
            await ctx.close()
    data_profile = {**prof, "user_data_dir": data_dir}
    session = runtime.profile_session_cookie_names(data_profile, base)
    verified = (bool(await runtime.verified_instagram_username(data_profile, cfg=cfg, base=base))
                if _domain_core(prof["domain"]) == "instagram" else bool(session))
    prof["session_verified"] = verified
    if session and not prof.get("user_data_dir"):
        prof["user_data_dir"] = data_dir
    runtime._save_config(cfg, base)
    if not verified:
        if created:
            print(f"Aucune session confirmée : profil @{prof.get('account')} non enregistré dans config.json.")
        else:
            print("Instagram ne confirme pas ce compte. Son état reste déconnecté.")
        return
    detected = await rename_generic_instagram_profile(prof, cfg=cfg, base=base)
    if created:
        save_instagram_profile(prof, cfg=cfg, base=base)
    print(f"Session {prof['domain']} sauvegardée dans {data_dir}/"
          + (f" Compte : @{detected}" if detected else ""))


async def _submit_login(page, prof: dict, user: str, password: str) -> None:
    login_host = web_host(prof["url"], secure=True)
    for key, value in (("username_selector", user), ("password_selector", password),
                       ("submit_selector", None)):
        if not login_host or web_host(page.url, secure=True) != login_host:
            raise RuntimeError("Connexion interrompue : domaine de connexion inattendu.")
        field = page.locator(prof[key]).first
        if value is None:
            await field.click(timeout=15000)
        else:
            await field.fill(value, timeout=15000)


async def _do_auth(page, prof: dict, task_url: str, require: bool = False) -> bool:
    """Si un formulaire de login est visible (page de la tâche, ou page de login
    du profil quand l'action exige une connexion), le remplit avec les
    identifiants du fichier data/.env puis rouvre la tâche. True si connexion effectuée.
    En session manuelle déjà connectée, aucun formulaire n'est visible : False."""
    user = os.getenv(prof.get("env_user", "SITE_USERNAME"), "")
    password = os.getenv(prof.get("env_pass", "SITE_PASSWORD"), "")
    if await runtime._session_cookie_names(page, prof):
        return False  # déjà connecté (session manuelle/importée) : ne pas naviguer ailleurs
    loc = page.locator(prof["username_selector"]).first
    if not await loc.is_visible():
        if not require or not prof.get("url"):
            return False
        await page.goto(prof["url"], wait_until="domcontentloaded", timeout=60000)
        loc = page.locator(prof["username_selector"]).first
        if not await loc.is_visible():  # déjà connecté (session manuelle) : on revient à la tâche
            await page.goto(task_url, wait_until="domcontentloaded", timeout=60000)
            return False
    if not user or not password:
        raise RuntimeError(
            f"Identifiants absents pour {prof.get('domain')} : remplis "
            f"{prof.get('env_user', 'SITE_USERNAME')}/{prof.get('env_pass', 'SITE_PASSWORD')} dans data/.env, "
            f"ou utilise l’option --login {prof.get('domain')} du programme."
        )
    await _submit_login(page, prof, user, password)
    await page.wait_for_timeout(3000)
    await page.goto(task_url, wait_until="domcontentloaded", timeout=60000)
    return True
