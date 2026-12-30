"""Préparation et exécution des tâches de navigation du compagnon SMM."""
from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import re
import sqlite3
import sys
import time
from contextlib import AsyncExitStack, asynccontextmanager, closing
from itertools import chain
from pathlib import Path
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

from . import comments


URL_RE = re.compile(r"https?://[^\s<>\"']+")
_SESSION_COOKIES = ("sessionid",)
_FOLLOWED = ("Following", "Suivi", "Abonné", "Abonnée", "Abonné(e)")
_REQUESTED = ("Requested", "Demandé", "Demande envoyée")
log = logging.getLogger("bot")


def _clean_url(url: str) -> str:
    # Le texte Telegram peut accoler au lien de la ponctuation et des marques invisibles.
    return url.strip().rstrip(").,;:!?>]\"'…\u200b\u200e\u200f\ufeff")


def _task_url_key(url: str) -> str:
    """Clé de déduplication d'un lien de tâche : même post/profil sous des formes différentes = même clé."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if host.startswith("www."):
        host = host[4:]
    elif host.startswith("m."):
        host = host[2:]
    path = parsed.path or "/"
    if host == "instagram.com":
        path = unquote(path)
        post = re.search(r"/(?:p|reel|tv)/([^/]+)", path)
        if post:
            return f"instagram.com/post/{post.group(1).rstrip('.')}"
        segments = [s for s in path.split("/") if s]
        if len(segments) >= 2 and segments[0].casefold() == "stories":
            story_user = segments[1].lstrip("@").rstrip(".")
            if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", story_user):
                return f"instagram.com/stories/{story_user.lower()}"
        if segments:
            profile = segments[0].lstrip("@").rstrip(".")
            if (re.fullmatch(r"[A-Za-z0-9_.]{1,30}", profile)
                    and profile.casefold() not in ("p", "reel", "tv", "explore", "direct", "accounts",
                                                   "stories", "reels", "notifications", "settings")):
                return f"instagram.com/profile/{profile.lower()}"
    path = path.rstrip("/") or "/"
    query = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in ("igsh", "igshid", "fbclid", "gclid")]
    return f"{host}{path}" + (f"?{urlencode(sorted(query))}" if query else "")


def web_host(url: str, *, secure: bool = False) -> str:
    """Hôte HTTP(S) sans identifiants ; HTTPS sur le port standard pour les comptes."""
    if "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
        return ""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("https", "http") or parsed.username is not None:
            return ""
        port = parsed.port
        if secure and (parsed.scheme != "https" or port not in (None, 443)):
            return ""
        return parsed.hostname or ""
    except ValueError:
        return ""


def _matches_domain(host: str, domain: str) -> bool:
    domain = domain.lower()
    return bool(domain and (host == domain or host.endswith("." + domain)))


def classify(url: str, cfg: dict) -> tuple[str, dict | None]:
    """(type, scénario) — 'page_particuliere' si domaine principal + page du scénario."""
    if _matches_domain(web_host(url), cfg.get("main_domain") or ""):
        for sc in cfg.get("scenarios", []):
            if sc.get("url_contains", "") and sc["url_contains"] in url:
                return "page_particuliere", sc
        return "site_principal", None
    return "visite", None


def parse_instruction(text: str) -> tuple[int | None, list]:
    """Instruction en langage simple : 'wait:30' ou 'rester 12 secondes',
    'scroll', 'click:Texte'. Retourne (secondes d'attente, étapes)."""
    steps: list = []
    wait_s = None
    if text:
        m = re.search(r"wait[:\s]*(\d+)", text, re.I) or re.search(r"(\d+)\s*(?:sec|second)", text, re.I)
        if m:
            wait_s = int(m.group(1))
        if re.search(r"scroll|défil|defil", text, re.I):
            steps.append({"scroll_down": 800})
        if re.search(r"\blike\b|j['’]aime", text, re.I):
            steps.append({"click_any_text": ["Like", "J'aime", "J’aime"],
                          "expect_any_text": ["Unlike", "Aimé", "Liked", "Je n'aime plus", "Je n’aime plus"]})
        if re.search(r"\bfollow\b|\bsuivre\b", text, re.I):
            # Comptes privés : le bouton passe à « Requested » (en attente), pas « Following »
            steps.append({"click_any_text": ["Follow", "Suivre"],
                          "expect_any_text": [*_FOLLOWED, *_REQUESTED]})
        for part in re.split(r"[;\n]", text):
            part = part.strip()
            if part[:6].lower() == "click:" and part[6:].strip():
                steps.append({"click_text": part[6:].strip()})
    return wait_s, steps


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
    executable = _chromium_path(cfg)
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


async def _profile_button(page, labels: list, username: str) -> tuple:
    """Bouton du profil ciblé : visible, libellé exact, au-dessus des suggestions.

    La section « Suggested for you » peut se charger dans le même conteneur
    après le clic : la position relative au pseudo et à ce titre fait foi.
    """
    try:
        found = await page.evaluate("""([username, labels]) => {
            const norm = text => (text || '').replace(/\\s+/g, ' ').trim();
            const wanted = norm(username).toLowerCase().replace(/^@/, '');
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.display !== 'none' && style.visibility !== 'hidden';
            };
            const headings = [...document.querySelectorAll('h1, h2, span, a')]
                .filter(el => visible(el)
                    && norm(el.textContent).toLowerCase().replace(/^@/, '') === wanted)
                .sort((a, b) => {
                    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                    return ra.width * ra.height - rb.width * rb.height;
                });
            if (!headings.length) return null;
            const headingRect = headings[0].getBoundingClientRect();
            let suggestedTop = Infinity;
            for (const el of document.querySelectorAll('*')) {
                if (el.children.length === 0 && visible(el)
                        && ['suggested for you', 'suggestions pour vous']
                            .includes(norm(el.textContent).toLowerCase())) {
                    suggestedTop = Math.min(suggestedTop, el.getBoundingClientRect().top);
                }
            }
            const buttons = [...document.querySelectorAll('button, [role="button"]')];
            for (let i = 0; i < buttons.length; i++) {
                const el = buttons[i];
                if (!visible(el)) continue;
                const rect = el.getBoundingClientRect();
                if (rect.top >= suggestedTop || rect.bottom <= headingRect.top) continue;
                const text = (norm(el.innerText || el.textContent) || norm(el.getAttribute('aria-label'))).toLowerCase();
                const label = labels.find(item => norm(item).toLowerCase() === text);
                if (label) return [label, i];
            }
            return null;
        }""", [username, labels])
    except Exception:
        return None, None
    if not found:
        return None, None
    label, index = found
    return page.locator('button, [role="button"]').nth(index), label


async def _action_button(page, labels: list, *, profile_username: str | None = None) -> tuple:
    """Un seul bouton principal, hors listes de commentaires et suggestions."""
    if profile_username is not None:
        return await _profile_button(page, labels, profile_username)
    scope = page
    match = (None, None)
    for label in labels:
        buttons = scope.get_by_role("button", name=str(label), exact=True)
        for i in range(await buttons.count()):
            candidate = buttons.nth(i)
            if not await candidate.is_visible():
                continue
            if not await candidate.evaluate("""el => {
                if (el.closest('li, [role="listitem"], aside, [data-testid*="comment" i], [aria-label*="comment" i]'))
                    return false;
                const {width, height} = (el.querySelector('svg') || el).getBoundingClientRect();
                return width * height >= 300;
            }"""):
                continue
            if match[0] is not None:
                raise RuntimeError("Plusieurs boutons possibles : vérifie la page manuellement.")
            match = (candidate, label)
    return match


async def _wait_profile_button(page, labels: list, username: str) -> None:
    """Attend le bouton du profil (SPA : rendu après le chargement initial)."""
    try:
        await page.wait_for_function("""([username, labels]) => {
            const norm = text => (text || '').replace(/\\s+/g, ' ').trim();
            const wanted = norm(username).toLowerCase().replace(/^@/, '');
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.display !== 'none' && style.visibility !== 'hidden';
            };
            const headings = [...document.querySelectorAll('h1, h2, span, a')]
                .filter(el => visible(el)
                    && norm(el.textContent).toLowerCase().replace(/^@/, '') === wanted)
                .sort((a, b) => {
                    const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
                    return ra.width * ra.height - rb.width * rb.height;
                });
            if (!headings.length) return false;
            const headingRect = headings[0].getBoundingClientRect();
            let suggestedTop = Infinity;
            for (const el of document.querySelectorAll('*')) {
                if (el.children.length === 0 && visible(el)
                        && ['suggested for you', 'suggestions pour vous']
                            .includes(norm(el.textContent).toLowerCase())) {
                    suggestedTop = Math.min(suggestedTop, el.getBoundingClientRect().top);
                }
            }
            return [...document.querySelectorAll('button, [role="button"]')].some(el => {
                if (!visible(el)) return false;
                const rect = el.getBoundingClientRect();
                if (rect.top >= suggestedTop || rect.bottom <= headingRect.top) return false;
                const text = norm(el.innerText || el.textContent) || norm(el.getAttribute('aria-label'));
                return labels.some(item => norm(item).toLowerCase() === text.toLowerCase());
            });
        }""", arg=[username, labels], polling=200, timeout=10000)
    except Exception:
        pass


async def _wait_action_button(page, labels: list) -> None:
    """Attend un bouton d'action visible hors commentaires (SPA Instagram)."""
    try:
        await page.wait_for_function("""(labels) => {
            const norm = text => (text || '').replace(/\\s+/g, ' ').trim();
            const visible = el => {
                const rect = el.getBoundingClientRect();
                const style = getComputedStyle(el);
                return rect.width > 0 && rect.height > 0
                    && style.display !== 'none' && style.visibility !== 'hidden';
            };
            return [...document.querySelectorAll('button, [role="button"]')].some(el => {
                if (!visible(el)) return false;
                if (el.closest('li, [role="listitem"], aside, [data-testid*="comment" i], [aria-label*="comment" i]'))
                    return false;
                const box = (el.querySelector('svg') || el).getBoundingClientRect();
                if (box.width * box.height < 300) return false;
                return labels.some(item => norm(item).toLowerCase()
                    === norm(el.innerText || el.textContent).toLowerCase());
            });
        }""", arg=labels, polling=200, timeout=10000)
    except Exception:
        pass


class MissingActionButton(RuntimeError):
    """Aucun bouton principal identifiable avant le clic."""


class UnconfirmedClick(RuntimeError):
    """Le clic a été effectué mais l'état attendu ne s'est pas confirmé."""


async def _run_step(page, step: dict) -> str | None:
    result = None
    if "wait" in step:
        await page.wait_for_timeout(int(step["wait"]) * 1000)
    if "goto" in step:
        await page.goto(step["goto"], wait_until="domcontentloaded", timeout=60000)
    if "click_text" in step:
        await page.get_by_text(str(step["click_text"]), exact=False).first.click(timeout=15000)
    if "click_any_text" in step:
        expects = step.get("expect_any_text") or []
        labels = step["click_any_text"]
        profile_username = None
        if "Follow" in labels and _matches_domain(web_host(page.url, secure=True), "instagram.com"):
            profile_username = urlparse(page.url).path.strip("/")
        if profile_username is not None:
            await _wait_profile_button(page, labels + expects, profile_username)
        else:
            await _wait_action_button(page, labels + expects)
        button, label = await _action_button(page, labels + expects, profile_username=profile_username)
        if button is None:
            raise MissingActionButton(f"Aucun bouton principal trouvé pour {labels[0]}.")
        if label in expects:
            result = label
        else:
            await button.click(timeout=15000)
            if expects:
                for _ in range(60):
                    _, result = await _action_button(page, labels + expects, profile_username=profile_username)
                    if result in expects:
                        break
                    await page.wait_for_timeout(500)
                else:
                    raise UnconfirmedClick(f"Clic {label} effectué, résultat non confirmé.")
    if "click_selector" in step:
        await page.locator(str(step["click_selector"])).first.click(timeout=15000)
    if "fill_selector" in step:
        value = step.get("text", "") or os.getenv(step.get("text_env", ""), "")
        await page.locator(str(step["fill_selector"])).first.fill(str(value), timeout=15000)
    if "wait_for_selector" in step:
        await page.locator(str(step["wait_for_selector"])).first.wait_for(
            state="visible", timeout=15000
        )
    if "scroll_down" in step:
        await page.evaluate(f"window.scrollBy(0, {int(step['scroll_down'])})")
    return result


def _instagram_story_username(url: str) -> str | None:
    match = re.fullmatch(r"/stories/([A-Za-z0-9_.]+)(?:/[^/]+)?/?", urlparse(url).path)
    return match.group(1).lower() if match else None


async def _view_all_stories(page, cfg: dict) -> None:
    """Avance dans les stories (flèche droite) jusqu'à la fermeture du viewer."""
    deadline = time.monotonic() + float(cfg.get("story_view_timeout_seconds", 120))
    viewer = page.locator('[role="dialog"]')
    appeared = False
    while time.monotonic() < deadline:
        visible = await viewer.count() > 0 and await viewer.first.is_visible()
        if visible:
            appeared = True
            await page.keyboard.press("ArrowRight")
        elif appeared:
            return
        await page.wait_for_timeout(1000)
    raise UnconfirmedClick("Stories non confirmées : le viewer ne s'est pas terminé.")


def _domain_core(domain: str) -> str:
    return str(domain or "").lower().removeprefix("www.").removesuffix(".com")


def valid_profile_name(name: str) -> bool:
    # Le pseudo non vide sert aussi de nom de dossier et doit tenir dans un bouton Telegram.
    return bool(re.fullmatch(r"[\w.-]*[\w-]", name) and len(f"authclient:instagram.com:{name}".encode()) <= 64)


def profile_account_id(prof: dict) -> str:
    """Identifiant de compte du profil : champ `account`, sinon le domaine nu."""
    account = str(prof.get("account") or "").strip().lstrip("@").casefold()
    return account or _domain_core(prof.get("domain", ""))


def profile_key(prof: dict) -> str:
    """Clé stable d'un profil : domaine seul (historique) ou domaine:compte."""
    domain = str(prof.get("domain", "")).lower()
    account = str(prof.get("account") or "").strip().lstrip("@").casefold()
    return f"{domain}:{account}" if account and domain else domain


def profile_display(prof: dict, label: str | None = None) -> str:
    """Nom affichable : « Instagram » ou « Instagram @alice » si compte nommé."""
    base = label or _domain_core(prof.get("domain", "")).title()
    handle = str(prof.get("label") or prof.get("account") or "").strip().lstrip("@")
    return f"{base} @{handle}" if handle else base


def profiles_for_domain(domain: str, cfg: dict) -> list:
    """Tous les profils d'un domaine (plusieurs comptes possibles), dans l'ordre de config."""
    wanted = _domain_core(domain)
    return [p for p in cfg.get("logins", [])
            if _domain_core(p.get("domain", "")) == wanted]


def _matches_account(prof: dict, account: str | None) -> bool:
    if not account:
        return True
    wanted = str(account).strip().lstrip("@").casefold()
    return wanted in (profile_key(prof).casefold(), profile_account_id(prof),
                      str(prof.get("label") or "").strip().lstrip("@").casefold())


def find_login_profile(query: str, cfg: dict, account: str | None = None) -> dict | None:
    if "://" in query:
        return login_profile_for(query, cfg, account=account)
    q = str(query or "").strip()
    if ":" in q and "." in q.split(":", 1)[0]:
        domain, wanted = q.split(":", 1)
        return find_login_profile(domain, cfg, account=wanted)
    q = q.lower().removeprefix("www.")
    for p in cfg.get("logins", []):
        dom = str(p.get("domain", "")).lower()
        if dom and q in (dom, _domain_core(dom)) and _matches_account(p, account):
            return p
    return None


def login_profile_for(url: str, cfg: dict, account: str | None = None) -> dict | None:
    host = web_host(url, secure=True)
    return next((p for p in cfg.get("logins", [])
                 if _matches_domain(host, p["domain"]) and _matches_account(p, account)), None)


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
            str(base / data_dir), **launch_kw, **_context_kw(cfg)
        )
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(prof.get("url") or f"https://{prof['domain']}",
                            wait_until="domcontentloaded", timeout=60000)
            print(f"Connecte-toi à {prof['domain']} dans la fenêtre ouverte, puis reviens ici.")
            await asyncio.to_thread(input, "Après connexion réussie, appuie sur Entrée pour sauvegarder la session… ")
        finally:
            await ctx.close()
    if created and not profile_session_cookie_names(prof, base):
        print(f"Aucune session confirmée : profil @{prof.get('account')} non enregistré dans config.json.")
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
    identifiants du .env puis rouvre la tâche. True si connexion effectuée.
    En session manuelle déjà connectée, aucun formulaire n'est visible : False."""
    user = os.getenv(prof.get("env_user", "SITE_USERNAME"), "")
    password = os.getenv(prof.get("env_pass", "SITE_PASSWORD"), "")
    if await _session_cookie_names(page, prof):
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
            f"{prof.get('env_user', 'SITE_USERNAME')}/{prof.get('env_pass', 'SITE_PASSWORD')} dans .env, "
            f"ou utilise l’option --login {prof.get('domain')} du programme."
        )
    await _submit_login(page, prof, user, password)
    await page.wait_for_timeout(3000)
    await page.goto(task_url, wait_until="domcontentloaded", timeout=60000)
    return True


def _profile_cookies(path: Path, domain: str):
    """Filtrer le même export pour le statut local et l'import Chromium."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    cookies = data.get("cookies") if isinstance(data, dict) else data
    if not isinstance(cookies, list) or not domain:
        return
    target = domain.lower()
    for cookie in cookies:
        if not isinstance(cookie, dict) or not isinstance(cookie.get("name"), str):
            continue
        url = cookie.get("url")
        if url is not None and (not isinstance(url, str) or not _matches_domain(web_host(url, secure=True), target)):
            continue
        host = str(cookie.get("domain") or "").lstrip(".").lower()
        if host:
            if not (_matches_domain(host, target) or ("." in host and target.endswith("." + host))):
                continue
        elif not url:
            continue
        yield cookie


def _normalize_cookies(cookies) -> list:
    """Cookies exportés (extension navigateur ou DevTools) -> format Playwright."""
    out = []
    for c in cookies:
        if not isinstance(c.get("value"), str) or not (c.get("url") or c.get("path")):
            continue
        item = {k: c[k] for k in ("name", "value", "url", "domain", "path",
                                  "expires", "httpOnly", "secure", "sameSite") if k in c}
        if "expires" not in item and "expirationDate" in c:
            item["expires"] = c["expirationDate"]
        out.append(item)
    return out


async def _load_cookies(page, prof: dict, base: Path) -> bool:
    """Charge sessions/<réseau>_cookies.json (exportés depuis ton navigateur connecté)."""
    rel = prof.get("cookies_file")
    if not rel:
        return False
    cookies = _normalize_cookies(_profile_cookies(base / rel, prof.get("domain", "")))
    if not cookies:
        return False
    await page.context.add_cookies(cookies)
    log.info("Cookies importés pour %s (%s cookies)", prof.get("domain"), len(cookies))
    return True


async def _session_cookie_names(page, prof: dict) -> list:
    """Noms des cookies de session présents pour ce domaine (valeurs jamais lues)."""
    wanted = prof.get("session_cookies") or _SESSION_COOKIES
    try:
        cookies = await page.context.cookies(f"https://{prof.get('domain', '')}")
    except Exception:
        return []
    return [c.get("name") for c in cookies if c.get("name") in wanted]


def _cookie_names_in_db(path: Path, domain: str) -> set:
    """Noms des cookies Chromium du domaine et de ses sous-domaines."""
    if not domain:
        return set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            return {row[0] for row in con.execute(
                "SELECT name FROM cookies WHERE host_key = ? COLLATE NOCASE OR host_key LIKE ?",
                (domain, f"%.{domain}"))}
    except (OSError, sqlite3.Error):
        return set()


def profile_session_cookie_names(prof: dict, base: Path) -> list:
    """Cookies de session présents dans le profil local du réseau (aucune valeur lue)."""
    wanted = prof.get("session_cookies") or _SESSION_COOKIES
    domain = prof.get("domain", "")
    found: set = set()
    data_dir = prof.get("user_data_dir")
    if data_dir:
        root = base / data_dir
        # Essayer les chemins usuels avant de parcourir le cache du navigateur.
        usual = (root / "Default/Network/Cookies", root / "Default/Cookies", root / "Network/Cookies")
        seen = set()
        for path in chain(usual, root.rglob("Cookies")):
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            found.update(_cookie_names_in_db(path, domain))
            if all(name in found for name in wanted):
                return list(wanted)
    rel = prof.get("cookies_file")
    if rel:
        found.update(c["name"] for c in _profile_cookies(base / rel, domain))
    return [n for n in wanted if n in found]


# Le compte connecté (PolarisViewer) est distinct de l’auteur de la publication.
_INSTAGRAM_VIEWER = r"""() => {
    for (const script of document.querySelectorAll('script[type="application/json"]')) {
        if (!script.textContent.includes('"PolarisViewer"')) continue;
        let pending;
        try { pending = [JSON.parse(script.textContent)]; }
        catch { continue; }
        while (pending.length) {
            const node = pending.pop();
            if (!node || typeof node !== "object") continue;
            if (Array.isArray(node) && node[0] === "PolarisViewer" && node[2]?.data?.username)
                return node[2].data.username;
            for (const value of Object.values(node)) pending.push(value);
        }
    }
    if (!/^\/accounts\/edit\/?$/.test(location.pathname)) return "";
    const field = document.querySelector('input[name="username"]');
    return field?.form?.querySelector('input[type="password"]') ? "" : field?.value;
}"""


async def instagram_username(prof: dict, *, cfg: dict, base: Path) -> str:
    """Lit uniquement le pseudo du compte actif sur la page d’édition du profil."""
    if not profile_session_cookie_names(prof, base):
        return ""
    launch_kw = _launch_kw(cfg)
    from playwright.async_api import TimeoutError as PlaywrightTimeout, async_playwright

    data_dir = prof.get("user_data_dir")
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(base / data_dir) if data_dir else "", **launch_kw, **_context_kw(cfg))
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await _load_cookies(page, prof, base)
            response = await page.goto("https://www.instagram.com/accounts/edit/",
                                       wait_until="domcontentloaded", timeout=15000)
            if (not response or not response.ok
                    or web_host(page.url, secure=True) not in ("instagram.com", "www.instagram.com")
                    or urlparse(page.url).path.rstrip("/") != "/accounts/edit"):
                return ""
            try:
                handle = await page.wait_for_function(_INSTAGRAM_VIEWER, polling=200, timeout=5000)
            except PlaywrightTimeout:
                return ""
            username = await handle.json_value()
            return username if isinstance(username, str) and re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username) else ""
        finally:
            await ctx.close()


def _save_config(cfg: dict, base: Path) -> None:
    """Sauvegarde la config locale (sans secrets en mémoire) dans config.json."""
    path = base / "config.json"
    data = {key: value for key, value in cfg.items() if not key.startswith("_")}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def save_instagram_profile(prof: dict, *, cfg: dict, base: Path) -> dict:
    """Enregistre un profil temporaire seulement après confirmation de sa session."""
    profiles = cfg.get("logins", [])
    if not any(p is prof for p in profiles):
        profiles = [*profiles, prof]
    _save_config({**cfg, "logins": profiles}, base)
    cfg["logins"] = profiles
    return prof


def ensure_instagram_profile(label: str | None = None, *, cfg: dict, base: Path,
                             persist: bool = True) -> dict:
    """Profil Instagram demandé, créé et sauvegardé s'il n'existe pas encore (sans limite de nombre)."""
    wanted = (label or "").strip().lstrip("@")
    if label is not None and not valid_profile_name(wanted):
        raise ValueError("Pseudo Instagram invalide.")
    prof = find_login_profile("instagram.com", cfg, account=wanted or None) if wanted else None
    if prof is not None:
        return prof
    profs = profiles_for_domain("instagram.com", cfg)
    template = next((p for p in profs if p.get("user_data_dir")), profs[0] if profs else None)
    if template is None:
        raise RuntimeError("Aucun profil Instagram modèle dans la configuration.")
    if not wanted:
        taken = {profile_account_id(p) for p in profs}
        number = 2
        while f"compte{number}" in taken or (base / f"sessions/instagram-compte{number}").exists():
            number += 1
        wanted = f"compte{number}"
    folder = f"sessions/instagram-{wanted}"
    existing_dirs = {p.get("user_data_dir") for p in cfg.get("logins", [])}
    base_folder, suffix = folder, 2
    while folder in existing_dirs:
        folder = f"{base_folder}-{suffix}"
        suffix += 1
    prof = {k: v for k, v in template.items() if k not in ("label", "username", "distributor_label")}
    prof["account"] = wanted
    prof["user_data_dir"] = folder
    prof["cookies_file"] = f"{folder}_cookies.json"
    env_base = re.sub(r"[^A-Z0-9]+", "_", wanted.upper()).strip("_") or "COMPTE"
    prof["env_user"] = f"IG_{env_base}_USERNAME"
    prof["env_pass"] = f"IG_{env_base}_PASSWORD"
    return save_instagram_profile(prof, cfg=cfg, base=base) if persist else prof


async def rename_generic_instagram_profile(prof: dict, *, cfg: dict, base: Path) -> str:
    """Renomme un profil compteN créé à la volée avec le pseudo réellement connecté."""
    if _domain_core(prof.get("domain", "")) != "instagram" \
            or not re.fullmatch(r"compte\d+", str(prof.get("account") or ""), re.I):
        return ""
    try:
        detected = await instagram_username(prof, cfg=cfg, base=base)
    except Exception:
        return ""
    if not detected or detected.casefold() == str(prof["account"]).casefold():
        return ""
    if any(other is not prof and profile_account_id(other) == detected.casefold()
           for other in profiles_for_domain("instagram.com", cfg)):
        return ""
    profiles = cfg.get("logins", [])
    if any(p is prof for p in profiles):
        updated = [{**p, "account": detected} if p is prof else p for p in profiles]
        _save_config({**cfg, "logins": updated}, base)
    prof["account"] = detected
    return detected


async def _dismiss_interstitial(page) -> None:
    """Ferme les boîtes qui bloquent la page (ex. mobile Instagram :
    « Save your login info? » -> Not now), sans rien valider d'autre."""
    for txt in ("Not now", "Pas maintenant", "Plus tard"):
        loc = page.get_by_role("button", name=txt, exact=True).first
        try:
            if await loc.count() > 0 and await loc.is_visible():
                await loc.click(timeout=3000)
                log.info("Interstitiel fermé via '%s'", txt)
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
        self._users = {key: name for name, key in profiles.items()}
        self._observed = {}

    async def check_user(self, prof):
        # Certaines pages ne publient pas le pseudo. Le profil et la session restent obligatoires.
        viewer = await self._page.evaluate(_INSTAGRAM_VIEWER)
        if not viewer:
            return
        key = profile_key(prof)
        expected = self._users[key]
        if prof.get("distributor_label"):
            expected = self._observed.setdefault(key, viewer)
        if viewer.casefold() != expected.casefold():
            raise RuntimeError("Le compte Instagram actif a changé. Vérifie le profil avant de reprendre.")

    async def close(self):
        self._page = self._key = None
        try:
            await self._stack.aclose()
        except Exception as error:
            log.warning("Fermeture du navigateur interrompue (%s)", type(error).__name__)

    def _crashed(self, page):
        if page is self._page:
            self._key = None

    @asynccontextmanager
    async def page_for(self, prof, cfg, base, proxy, route_handler, *, keep):
        from playwright.async_api import async_playwright

        directory = (base / prof["user_data_dir"]).resolve() if prof and prof.get("user_data_dir") else None
        key = (profile_key(prof), directory) if keep else None
        success = False
        try:
            if not keep or key != self._key or self._page.is_closed():
                await self.close()
                if keep and any(p is not prof and p.get("user_data_dir")
                                and (base / p["user_data_dir"]).resolve() == directory for p in cfg["logins"]):
                    raise RuntimeError("Deux profils utilisent le même dossier de session.")
                launch_kw = _launch_kw(cfg, headless=bool(cfg.get("headless", True)), proxy=proxy)
                pw = await self._stack.enter_async_context(async_playwright())
                if directory:
                    context = await pw.chromium.launch_persistent_context(
                        str(directory), **launch_kw, **_context_kw(cfg))
                    self._stack.push_async_callback(context.close)
                    page = context.pages[0] if context.pages else await context.new_page()
                else:
                    browser = await pw.chromium.launch(**launch_kw)
                    self._stack.push_async_callback(browser.close)
                    context = await browser.new_context(**_context_kw(cfg), service_workers="block")
                    if route_handler is not None:
                        await context.route("**/*", route_handler)
                    page = await context.new_page()
                if prof:
                    await _load_cookies(page, prof, base)
                self._page, self._key = page, key
                if keep:
                    page.on("crash", self._crashed)
            yield self._page
            success = True
        finally:
            if not keep or not success:
                await self.close()


_INSTAGRAM_UNAVAILABLE = re.compile(
    r"^(?:(?:Sorry,? )?(?:This )?(?:page|post|content|profile|reel) "
    r"(?:isn['’]t available|is unavailable|is no longer available)"
    r"|(?:Désolé,? )?(?:Cette (?:page|publication)|Ce (?:contenu|profil|reel)) "
    r"(?:n['’]est (?:malheureusement )?(?:pas|plus) disponible|est indisponible))[.!]?", re.I)


def _instagram_target(url: str, action: str) -> str | None:
    if action in ("like", "comment"):
        return comments.post_id(url)
    if action == "follow":
        username = urlparse(url).path.strip("/")
        if re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username):
            return username.lower()
    return None


async def execute_task(task: dict, *, cfg: dict, base: Path, screenshots: Path,
                       proxy: str | None = None, route_handler=None, comment_db: Path | None = None,
                       browser: TaskBrowser | None = None) -> None:
    """Exécute une tâche dans le navigateur. Un gestionnaire de routes impose une visite anonyme."""
    visit_only = route_handler is not None
    account = task.get("account")
    prof = None if visit_only else login_profile_for(task["url"], cfg, account=account)
    comment_text = task.get("comment_text")
    if comment_text is not None and (comment_db is None or prof is None or not comments.post_id(task["url"])):
        raise RuntimeError("Aucun profil Instagram disponible pour cette publication.")
    series = (browser is not None and not proxy and not visit_only
              and _matches_domain(web_host(task["url"], secure=True), "instagram.com"))
    if series and (not prof or profile_key(prof) != account or account not in browser._users):
        raise RuntimeError("Le compte Instagram demandé ne correspond pas à un profil de la série.")
    action = str(task.get("instruction") or "").strip().lower()
    # Un scénario personnalisé peut avoir déjà effectué une autre action.
    can_skip = series and not (task.get("scenario") or {}).get("steps")
    target = _instagram_target(task["url"], action) if can_skip else None
    verify_follow = task.get("verify_follow", False)
    if verify_follow and (action != "follow" or not target):
        raise RuntimeError("Impossible de rattacher la preuve à un profil Instagram.")
    keep = bool(series and prof.get("user_data_dir"))
    browser = browser or TaskBrowser({})
    try:
        async with browser.page_for(prof, cfg, base, proxy, route_handler, keep=keep) as page:
            completed = False
            try:
                login = {} if visit_only or verify_follow or comment_text is not None else cfg.get("login", {})
                host = web_host(task["url"], secure=True)
                if login.get("enabled") and host and host == web_host(login["url"], secure=True):
                    user, password = os.getenv("SITE_USERNAME", ""), os.getenv("SITE_PASSWORD", "")
                    if not (user and password):
                        raise RuntimeError("Identifiants site absents du .env (SITE_USERNAME/SITE_PASSWORD)")
                    await page.goto(login["url"], wait_until="domcontentloaded", timeout=60000)
                    await _submit_login(page, login, user, password)
                    await page.wait_for_timeout(2000)
                response = await page.goto(task["url"], wait_until="domcontentloaded", timeout=60000)
                status = response.status if response else 0
                missing = status in (404, 410) and target is not None
                if status >= 400 and not missing:
                    raise RuntimeError(f"Page inaccessible (HTTP {status}).")
                # Les actions SMM attendent déjà le bouton ou l’éditeur sur la nouvelle page.
                wait_s = task.get("wait_seconds")
                if wait_s is not None or not (keep and (task.get("instruction_steps") or comment_text)):
                    await page.wait_for_timeout(
                        int(wait_s if wait_s is not None else cfg.get("visit_wait_seconds", 2)) * 1000
                    )
                if prof:
                    if login_profile_for(page.url, cfg, account=account) is not prof:
                        raise RuntimeError("Redirection vers un domaine inattendu.")
                    if (not missing and not verify_follow and comment_text is None
                            and (not keep or prof.get("username_selector"))):
                        require = bool(task.get("auth_requested") or task.get("instruction_steps"))
                        task["auth_done"] = await _do_auth(page, prof, task["url"], require=require)
                        if login_profile_for(page.url, cfg, account=account) is not prof:
                            raise RuntimeError("Redirection vers un domaine inattendu après connexion.")
                    task["session_cookies"] = await _session_cookie_names(page, prof)
                needs_session = keep or verify_follow or task.get("auth_requested") or comment_text is not None
                if needs_session and not task.get("session_cookies"):
                    raise RuntimeError("Connexion non confirmée : vérifie la session du réseau.")
                if keep or verify_follow:
                    await browser.check_user(prof)
                if target:
                    # Instagram peut servir une page indisponible (404/410 ou erreur 200)
                    # sous une autre URL : l’indisponibilité prime sur la redirection.
                    if missing:
                        task["skip_reason"] = f"Page Instagram indisponible (HTTP {status})."
                        return
                    if await page.get_by_role("heading", name=_INSTAGRAM_UNAVAILABLE).first.is_visible():
                        task["skip_reason"] = "Instagram indique que cette page est indisponible."
                        return
                    if _instagram_target(page.url, action) != target:
                        # Hors permalink, l'accueil, le profil de l'auteur ou le texte d'erreur prouvent l'indisponibilité.
                        if urlparse(page.url).path in ("", "/"):
                            task["skip_reason"] = "Instagram a renvoyé vers l'accueil : contenu indisponible."
                            return
                        # Un permalink Like/Commentaire renvoyé vers le profil de l'auteur = post inaccessible au compte connecté.
                        path = urlparse(page.url).path.strip("/")
                        if (action in ("like", "comment") and "/" not in path
                                and re.fullmatch(r"[A-Za-z0-9_.]{1,30}", path)
                                and path.casefold() not in ("explore", "direct", "notifications", "settings")):
                            task["skip_reason"] = "Instagram a renvoyé le post vers le profil de l’auteur : contenu inaccessible."
                            return
                        if await page.get_by_text(_INSTAGRAM_UNAVAILABLE).first.is_visible():
                            task["skip_reason"] = "Instagram indique que cette page est indisponible."
                            return
                        raise RuntimeError("Redirection Instagram : vérifie la connexion et le lien de la tâche.")
                if not visit_only:
                    await _dismiss_interstitial(page)
                check_access = task.get("check_access")
                if verify_follow:
                    # Relever l’état sans rejouer le clic, même si le bouton Suivre est réapparu.
                    labels = ["Follow", "Suivre", *_FOLLOWED, *_REQUESTED]
                    await _wait_profile_button(page, labels, target)
                    button, label = await _action_button(page, labels, profile_username=target)
                    if (button is None or label not in _FOLLOWED or _instagram_target(page.url, action) != target
                            or login_profile_for(page.url, cfg, account=account) is not prof):
                        task["skip_reason"] = "Abonnement non confirmé sur le profil demandé."
                        return
                elif comment_text is not None:
                    await comments.publish(page, task["url"], comment_text, db=comment_db,
                                           profile=profile_key(prof), allowed=task["comment_allowed"])
                    task["comment_confirmed"] = True
                elif (not visit_only and _instagram_story_username(task["url"])
                        and not task.get("instruction_steps")
                        and not (task.get("scenario") or {}).get("steps")):
                    await _view_all_stories(page, cfg)
                elif not visit_only:
                    for txt in cfg.get("generic_click_texts", []):
                        try:
                            loc = page.get_by_text(str(txt), exact=False).first
                            if await loc.count() > 0:
                                if check_access:
                                    check_access()
                                await loc.click(timeout=5000)
                        except Exception as e:  # un clic générique ne doit pas faire échouer la visite
                            log.warning("Clic générique ignoré (%s)", type(e).__name__)
                    steps = task.get("instruction_steps", []) + (task.get("scenario") or {}).get("steps", [])
                    for step in steps:
                        if check_access:
                            check_access()
                        result = await _run_step(page, step)
                        if result in _REQUESTED:
                            task["requested"] = True
                completed = True
            except (MissingActionButton, UnconfirmedClick, comments.CommentUnavailable,
                    comments.CommentUnconfirmed) as error:
                if not can_skip:
                    raise
                task["skip_reason"] = str(error)
            finally:
                # La preuve du Follow est obligatoire, même si les captures de confort sont désactivées.
                capture = not task.get("skip_reason") and (
                    not completed or (series and action == "follow")
                    or (action != "like" and cfg.get("screenshot_on_success", True)))
                if page is not None and action != "comment" and comment_text is None and capture:
                    try:
                        screenshots.mkdir(exist_ok=True)
                        shot = screenshots / f"{int(time.time())}_{os.urandom(8).hex()}.jpg"
                        await page.screenshot(path=str(shot), type="jpeg", quality=75, timeout=5000)
                        task["screenshot"] = str(shot)
                    except Exception as e:
                        log.warning("Capture impossible (%s)", type(e).__name__)
                if completed and not visit_only and not keep:
                    try:  # passage humain : un scroll aléatoire avant de quitter la page
                        fraction = random.uniform(0.4, 1.0)
                        await page.evaluate(
                            f"window.scrollTo(0, document.documentElement.scrollHeight * {fraction:.3f})")
                        await page.wait_for_timeout(random.randint(300, 800))
                    except Exception as e:
                        log.warning("Scroll final ignoré (%s)", type(e).__name__)
    except ImportError as e:
        raise RuntimeError(
            "Playwright introuvable. Suis la procédure d’installation pour ton appareil dans le guide."
        ) from e


def action_label(task: dict) -> str:
    """Action réellement demandée par l'utilisateur (pas le type de lien)."""
    instr = (task.get("instruction") or "").lower()
    if instr == "story":
        return "📖 Story"
    if instr == "comment":
        return "💬 Commentaire"
    if "follow" in instr or "suivre" in instr:
        return "➕ Follow"
    if "like" in instr or "j'aime" in instr:
        return "❤️ Like"
    if task.get("auth_requested"):
        return "🔐 Connecté + visite"
    if task.get("instruction_steps"):
        return "🎯 Action personnalisée"
    return "👁 Visite"


def failure_reason(error: Exception) -> str:
    if isinstance(error, asyncio.TimeoutError) or type(error).__name__ == "TimeoutError":
        return "Délai dépassé. Le résultat de cette tâche est incertain."
    if isinstance(error, RuntimeError) and str(error):
        return str(error)[:400]
    return f"Action interrompue ({type(error).__name__}). Le résultat est incertain."


def task_timeout(cfg: dict) -> float:
    return float(cfg.get("task_timeout_seconds", 180))


async def wait_between_tasks(last_finished: float | None, cfg: dict) -> None:
    if last_finished is None:
        return
    maximum = min(120.0, max(0.0, float(cfg.get("inter_task_delay_max_seconds", 0))))
    if maximum == 0:
        return
    remaining = random.uniform(0, maximum) - (time.monotonic() - last_finished)
    if remaining > 0:
        log.info("Pause de %.0f s avant la prochaine tâche", remaining)
        await asyncio.sleep(remaining)


def make_task(url: str, instruction: str = "", *, cfg: dict, account=None) -> dict:
    kind, scenario = classify(url, cfg)
    instruction = URL_RE.sub("", instruction).strip()
    wait_s, steps = parse_instruction(instruction)
    return {
        "url": url, "kind": kind, "scenario": scenario,
        "instruction": instruction, "wait_seconds": wait_s, "instruction_steps": steps,
        "auth_requested": bool(re.search(r"auth|connect|login", instruction or "", re.I)),
        "auth_done": False, "account": account,
    }
