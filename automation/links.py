"""Extraction et classification des liens de tâches."""
from __future__ import annotations

import re
from urllib.parse import parse_qsl, unquote, urlencode, urlparse

URL_RE = re.compile(r"https?://[^\s<>\"']+")
_INVALID_URL_CHAR = re.compile(r"[\x00-\x1f\s\\]")
_SECONDS_RE = re.compile(r"(?<!\d)(\d+)\s*sec", re.IGNORECASE)
_FOLLOWED = ("Following", "Suivi", "Abonné", "Abonnée", "Abonné(e)")
_REQUESTED = ("Requested", "Demandé", "Demande envoyée")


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
    if _INVALID_URL_CHAR.search(url):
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
        m = re.search(r"wait[:\s]*(\d+)", text, re.IGNORECASE) or _SECONDS_RE.search(text)
        if m:
            wait_s = int(m.group(1))
        if re.search(r"scroll|défil|defil", text, re.IGNORECASE):
            steps.append({"scroll_down": 800})
        if re.search(r"\blike\b|j['’]aime", text, re.IGNORECASE):
            steps.append({"click_any_text": ["Like", "J'aime", "J’aime"],
                          "expect_any_text": ["Unlike", "Aimé", "Liked", "Je n'aime plus", "Je n’aime plus"]})
        if re.search(r"\bfollow\b|\bsuivre\b", text, re.IGNORECASE):
            # Comptes privés : le bouton passe à « Requested » (en attente), pas « Following »
            steps.append({"click_any_text": ["Follow", "Suivre"],
                          "expect_any_text": [*_FOLLOWED, *_REQUESTED]})
        for part in re.split(r"[;\n]", text):
            part = part.strip()
            if part[:6].lower() == "click:" and part[6:].strip():
                steps.append({"click_text": part[6:].strip()})
    return wait_s, steps
