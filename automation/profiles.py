"""Profils, cookies et comptes des réseaux sociaux."""
from __future__ import annotations

import hashlib
import json
import random
import re
import sqlite3
from contextlib import closing
from itertools import chain
from pathlib import Path
from urllib.parse import urlparse

from .. import automation as runtime
from ..config.paths import profile_path
from .chromium import MOBILE_DEVICES, _apply_mobile_profile, _context_kw, _launch_kw, _mobile_mode
from .links import _matches_domain, web_host

_SESSION_COOKIES = ("sessionid",)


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


def screenshot_prefix(prof: dict) -> str:
    """Le dossier reste stable quand le pseudo provisoire est remplacé."""
    identity = prof.get("user_data_dir") or profile_key(prof)
    return "ig_" + hashlib.sha256(str(identity).encode()).hexdigest()[:32] + "_"


def profile_display(prof: dict, label: str | None = None) -> str:
    """Nom affichable : « Instagram » ou « Instagram @alice » si compte nommé."""
    base = label or _domain_core(prof.get("domain", "")).title()
    handle = str(prof.get("label") or prof.get("account") or "").strip().lstrip("@")
    if not handle and base == "Instagram" and prof.get("session_verified") is False:
        return "Instagram (profil par défaut)"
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


class InstagramLookupError(Exception):
    """Motif de détection affichable sans exposer les données du navigateur."""

    def __init__(self, reason: str, *, retryable: bool = True):
        super().__init__(reason)
        self.retryable = retryable


class InstagramSessionChallenge(InstagramLookupError):
    """Instagram demande une action humaine avant de reprendre la session."""


def instagram_session_issue(url: str) -> str:
    """Motif si la page courante exige une reconnexion ou une vérification Instagram."""
    host = web_host(url, secure=True)
    if host and not _matches_domain(host, "instagram.com"):
        return "Instagram a redirigé vers un autre site."
    path = urlparse(url).path.rstrip("/").casefold()
    if path.startswith("/accounts/login"):
        return "Instagram demande une reconnexion."
    if path.startswith(("/challenge", "/checkpoint", "/accounts/suspended", "/accounts/disabled", "/auth_platform/")):
        return "Instagram demande une vérification de sécurité."
    if path.startswith("/accounts/confirm"):
        return "Instagram demande de confirmer l’identité du compte."
    return ""


_INSTAGRAM_WARNING = r"""() => {
    const warnings = [
        /automated (?:behaviou?r|activity)|(?:activité|comportement) automatisé/i,
        /(?:restrict|limit) certain activity|(?:limitons|restreignons) certaines activités/i,
        /we limit how often you can|nous limitons la fréquence|action (?:blocked|bloquée)/i,
        /confirm (?:your identity|it['’]s you)|confirme[rz]? (?:votre identité|ton identité|que c['’]est)/i,
        /suspicious login attempt|tentative de connexion suspecte|help us confirm you own this account/i,
        /your account (?:has been |was |is )?(?:suspended|temporarily locked|restricted|compromised)/i,
        /(?:votre|ton) compte (?:a été |est )?(?:suspendu|temporairement bloqué|restreint|compromis)/i,
        /we suspended your account|nous avons suspendu (?:votre|ton) compte/i
    ];
    const selector = 'dialog,[role="dialog"],[role="alertdialog"],[role="alert"],[role="status"],'
        + '[aria-live],h1,h2,[role="heading"],main,[role="main"]';
    for (const el of document.querySelectorAll(selector)) {
        if (!el.getClientRects().length || getComputedStyle(el).visibility !== 'visible'
                || el.closest('article,[role="article"]') || el.querySelector('article,[role="article"]')) continue;
        const text = (el.innerText || '').replace(/\s+/g, ' ').trim();
        if (warnings.some(rule => rule.test(text))) return true;
        if (el.matches('dialog,[role="dialog"],[role="alertdialog"],[role="alert"]')
                && /^(?:try again later|réessa(?:ie|yez) plus tard)\b/i.test(text)
                && /(?:restrict|limit|activit|communaut|community|restreign)/i.test(text)) return true;
    }
    return false;
}"""


async def check_instagram_page(page) -> None:
    """Ne remonter que des motifs fixes, jamais le contenu du compte."""
    issue = instagram_session_issue(page.url)
    if issue:
        raise InstagramSessionChallenge(issue)
    if await page.evaluate(_INSTAGRAM_WARNING) is True:
        raise InstagramSessionChallenge("Instagram affiche un avertissement ou une demande de vérification.")


def _profile_cookies(path: Path, domain: str, *, strict: bool = False):
    """Filtrer le même export pour le statut local et l'import Chromium."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return
    except (OSError, ValueError, RecursionError):
        if strict:
            raise InstagramLookupError("Le fichier de session Instagram est illisible.") from None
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
    cookies = _normalize_cookies(_profile_cookies(profile_path(base, rel), prof.get("domain", "")))
    if not cookies:
        return False
    await page.context.add_cookies(cookies)
    runtime.log.info("Cookies importés pour %s (%s cookies)", prof.get("domain"), len(cookies))
    return True


async def _session_cookie_names(page, prof: dict) -> list:
    """Noms des cookies de session présents pour ce domaine (valeurs jamais lues)."""
    wanted = prof.get("session_cookies") or _SESSION_COOKIES
    try:
        cookies = await page.context.cookies(f"https://{prof.get('domain', '')}")
    except Exception:
        return []
    return [c.get("name") for c in cookies if c.get("name") in wanted]


def _cookie_names_in_db(path: Path, domain: str) -> set | None:
    """Noms des cookies Chromium du domaine, ou None si la base est illisible."""
    if not domain:
        return set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            return {row[0] for row in con.execute(
                "SELECT name FROM cookies WHERE host_key = ? COLLATE NOCASE OR host_key LIKE ?",
                (domain, f"%.{domain}"))}
    except (OSError, sqlite3.Error):
        return None


def profile_session_cookie_names(prof: dict, base: Path, *, strict: bool = False) -> list:
    """Cookies de session présents dans le profil local du réseau (aucune valeur lue)."""
    wanted = prof.get("session_cookies") or _SESSION_COOKIES
    domain = prof.get("domain", "")
    found: set = set()
    unreadable = False
    data_dir = prof.get("user_data_dir")
    if data_dir:
        root = profile_path(base, data_dir)
        # Essayer les chemins usuels avant de parcourir le cache du navigateur.
        usual = (root / "Default/Network/Cookies", root / "Default/Cookies", root / "Network/Cookies")
        seen = set()
        for path in chain(usual, root.rglob("Cookies")):
            if path in seen or not path.is_file():
                continue
            seen.add(path)
            names = _cookie_names_in_db(path, domain)
            if names is None:
                unreadable = True
                continue
            found.update(names)
            if all(name in found for name in wanted):
                return list(wanted)
    rel = prof.get("cookies_file")
    if rel:
        cookies = _profile_cookies(profile_path(base, rel), domain, strict=strict and found.isdisjoint(wanted))
        found.update(c["name"] for c in cookies)
    session = [n for n in wanted if n in found]
    if strict and unreadable and not session:
        raise InstagramLookupError("La base de session Instagram est illisible ou verrouillée.")
    return session


def profile_is_connected(prof: dict, base: Path) -> bool:
    """Une session invalide après contrôle ne compte plus comme une connexion."""
    return bool(profile_session_cookie_names(prof, base)) and prof.get("session_verified") is not False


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


def verified_profile_label(prof: dict) -> str:
    """Un nom confirmé à la connexion peut servir au menu avant d’ouvrir Chromium."""
    if prof.get("session_verified") is not True or not prof.get("user_data_dir"):
        return ""
    name = str(prof.get("account") or "").strip().lstrip("@")
    if not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", name) or re.fullmatch(r"compte\d+", name, re.IGNORECASE):
        return ""
    return name


async def read_instagram_viewer(page) -> str:
    """Lire le compte connecté dans un onglet réservé à la vérification."""
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    try:
        response = await page.goto("https://www.instagram.com/accounts/edit/",
                                   wait_until="domcontentloaded", timeout=15000)
    except PlaywrightTimeout:
        raise InstagramLookupError("La page du profil ne s’est pas chargée en 15 secondes.") from None
    if not response:
        raise InstagramLookupError("La page du profil ne répond pas.")
    await check_instagram_page(page)
    if not response.ok:
        raise InstagramLookupError(f"Instagram a répondu avec le code HTTP {response.status}.")
    if urlparse(page.url).path.rstrip("/") != "/accounts/edit":
        raise InstagramSessionChallenge("Instagram a redirigé vers une autre page.")
    try:
        handle = await page.wait_for_function(_INSTAGRAM_VIEWER, polling=200, timeout=5000)
    except PlaywrightTimeout:
        await check_instagram_page(page)
        raise InstagramLookupError("Le pseudo n’est pas apparu en 5 secondes.") from None
    await check_instagram_page(page)
    username = await handle.json_value()
    if not isinstance(username, str) or not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username):
        raise InstagramLookupError("Le pseudo lu sur Instagram est invalide.")
    return username


async def instagram_username(prof: dict, *, cfg: dict, base: Path, strict: bool = False) -> str:
    """Lit uniquement le pseudo du compte actif sur la page d’édition du profil."""
    if not runtime.profile_session_cookie_names(prof, base, strict=strict):
        if strict:
            raise InstagramLookupError("Aucune session Instagram détectée.", retryable=False)
        return ""
    launch_kw = _launch_kw(cfg)
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import async_playwright

    data_dir = prof.get("user_data_dir")
    async with async_playwright() as pw:
        ctx = None
        failure = "Impossible d’ouvrir le profil dans le navigateur."
        try:
            ctx = await pw.chromium.launch_persistent_context(
                str(profile_path(base, data_dir)) if data_dir else "", **launch_kw, **_context_kw(cfg))
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            if _mobile_mode(cfg):
                await _apply_mobile_profile(page, prof)
            failure = "Impossible de charger la session Instagram."
            await runtime._load_cookies(page, prof, base)
            failure = "Impossible de charger la page du profil Instagram."
            return await read_instagram_viewer(page)
        except InstagramSessionChallenge:
            raise
        except InstagramLookupError:
            if strict:
                raise
            return ""
        except PlaywrightError:
            if not strict:
                raise
            raise InstagramLookupError(failure) from None
        finally:
            if ctx is not None:
                await ctx.close()


async def verified_instagram_username(prof: dict, *, cfg: dict, base: Path) -> str:
    """Retourne le compte uniquement si Instagram confirme le profil actif."""
    if not profile_session_cookie_names(prof, base):
        return ""
    try:
        detected = await instagram_username(prof, cfg=cfg, base=base)
    except Exception:
        return ""
    expected = str(prof.get("account") or "").strip().lstrip("@")
    if expected and not re.fullmatch(r"compte\d+", expected, re.I) and detected.casefold() != expected.casefold():
        return ""
    return detected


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
    runtime._save_config({**cfg, "logins": profiles}, base)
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
    profs = runtime.profiles_for_domain("instagram.com", cfg)
    template = next((p for p in profs if p.get("user_data_dir")), profs[0] if profs else None)
    if template is None:
        # Après le dernier retrait, la configuration reste vide jusqu'au prochain ajout.
        template = {
            "domain": "instagram.com", "url": "https://www.instagram.com/accounts/login/",
            "session_cookies": ["sessionid"], "username_selector": "input[name='username']",
            "password_selector": "input[name='password']", "submit_selector": "button[type='submit']",
        }
    if not wanted:
        taken = {profile_account_id(p) for p in profs}
        number = 2
        while f"compte{number}" in taken or profile_path(base, f"sessions/instagram-compte{number}").exists():
            number += 1
        wanted = f"compte{number}"
    folder = f"sessions/instagram-{wanted}"
    existing_dirs = {p.get("user_data_dir") for p in cfg.get("logins", [])}
    base_folder, suffix = folder, 2
    while folder in existing_dirs:
        folder = f"{base_folder}-{suffix}"
        suffix += 1
    prof = {k: v for k, v in template.items()
            if k not in ("label", "username", "distributor_label", "session_verified", "mobile_device")}
    prof["account"] = wanted
    prof["user_data_dir"] = folder
    prof["cookies_file"] = f"{folder}_cookies.json"
    if not profile_session_cookie_names(prof, base):
        used = {p.get("mobile_device") for p in profs}
        available = [model for model in MOBILE_DEVICES if model not in used]
        prof["mobile_device"] = random.choice(available or MOBILE_DEVICES)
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
        detected = await runtime.instagram_username(prof, cfg=cfg, base=base)
    except Exception:
        return ""
    if not detected or detected.casefold() == str(prof["account"]).casefold():
        return ""
    if any(other is not prof and profile_account_id(other) == detected.casefold()
           for other in runtime.profiles_for_domain("instagram.com", cfg)):
        return ""
    profiles = cfg.get("logins", [])
    if any(p is prof for p in profiles):
        updated = [{**p, "account": detected} if p is prof else p for p in profiles]
        runtime._save_config({**cfg, "logins": updated}, base)
    prof["account"] = detected
    return detected
