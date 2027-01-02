"""Lecture des boutons, des liens et des récompenses du distributeur."""
from __future__ import annotations

import re
from itertools import chain
from urllib.parse import urlparse

from .. import automation, comments
from .. import userbot as runtime
from ..messages import distributor_account_status

# Ne pas réessayer chaque suffixe d'un montant sans unité.
_REWARD_RE = re.compile(r"(?<![\d.,])[\d.,]+\s*cashcoins?", re.IGNORECASE)


def _flatten_buttons(msg) -> list:
    out = []
    for item in getattr(msg, "buttons", None) or []:
        if isinstance(item, (list, tuple)):
            out.extend(item)
        else:
            out.append(item)
    return out


def _telegram_urls(msg, text: str):
    """Repérer le libellé d'un lien sans masquer les autres URL du message."""
    spans = []
    entities = getattr(msg, "entities", None) or ()
    for item in chain(entities, _flatten_buttons(msg), automation.URL_RE.finditer(text)):
        visible = isinstance(item, re.Match)
        raw = item.group() if visible else getattr(item, "url", None)
        if not isinstance(raw, str) or not raw:
            continue
        url = automation._clean_url(raw)
        if not automation.login_profile_for(url, runtime.CFG):
            continue
        key = automation._task_url_key(url)
        # Une barre finale, une requête ou un fragment délimite déjà le pseudo.
        open_path = not url.endswith("/") and "?" not in url and "#" not in url
        if not visible:
            offset, length = getattr(item, "offset", None), getattr(item, "length", None)
            if isinstance(offset, int) and isinstance(length, int) and offset >= 0 and length > 0:
                spans.append((offset, offset + length, key))
        elif open_path and spans:
            # Telegram compte les positions en unités UTF-16, notamment après un emoji.
            start = len(text[:item.start()].encode("utf-16-le")) // 2
            end = start + len(url.encode("utf-16-le")) // 2
            if any(left <= start and end <= right and target != key and target.startswith(key)
                   for left, right, target in spans):
                continue
        suffix = raw[len(url):]
        if key in ("instagram.com/p", "instagram.com/reel", "instagram.com/tv"):
            continue  # Il manque le code du post. Une cible complète peut figurer dans le bouton.
        preview = (open_path and key.startswith(("instagram.com/profile/", "instagram.com/post/"))
                   and ("…" in suffix or "..." in suffix))
        yield key, url, preview


def extract_task_urls(msg) -> list:
    text = comments.message_text(msg) or getattr(msg, "caption", None) or ""
    if runtime._COMPLETION_RECEIPT_RE.match(text) or distributor_account_status(text) or comments.standalone_text(msg):
        return []
    by_key: dict[str, str] = {}
    previews = set()
    for key, url, preview in _telegram_urls(msg, text):
        if preview:
            previews.add(key)
        elif key not in by_key or len(url) < len(by_key[key]):
            by_key[key] = url
    # Un aperçu seul ne permet pas de reconstituer la cible.
    for prefix in previews:
        if not any(key.startswith(prefix) for key in by_key):
            return []
    return _single_task_url(by_key, text)


def is_task_offer(msg) -> bool:
    """Une fiche avec un lien tronqué occupe aussi le clavier de SMM."""
    if getattr(msg, "out", False):
        return False
    if extract_task_urls(msg):
        return True
    text = comments.message_text(msg)
    return (not runtime._COMPLETION_RECEIPT_RE.match(text)
            and all(re.search(pattern, text, re.I) for pattern in (r"\blink\s*:", r"\baction\s*:", r"\breward\s*:")))


def _single_task_url(by_key: dict[str, str], text: str) -> list[str]:
    """Un seul lien à retenir quand le message mélange un post et un profil."""
    urls = list(by_key.values())
    if len(urls) <= 1:
        return urls
    if re.search(r"\bstor(?:y|ies)\b", text, re.IGNORECASE):
        stories = [key for key in by_key if key.startswith("instagram.com/stories/")]
        if len({key.split("/")[2].casefold() for key in stories}) == 1:
            return [min((by_key[key] for key in stories), key=len)]
    if runtime._FOLLOW_ACTION_RE.search(text):
        prefix = "instagram.com/profile/"
    elif comments.is_task(text) or re.search(r"\b(like|j['’]aime)\b", automation.URL_RE.sub("", text), re.IGNORECASE):
        prefix = "instagram.com/post/"
    else:
        return urls
    wanted = [url for key, url in by_key.items() if key.startswith(prefix)]
    return wanted if len(wanted) == 1 else urls


def guess_action(text: str, url: str) -> str:
    if comments.is_task(text or ""):
        return "comment"
    low = automation.URL_RE.sub("", text or "").lower()
    if re.search(r"\b(follow|suivre)\b", low):
        return "follow"
    if re.search(r"\b(like|j['’]aime)\b", low):
        return "like"
    if automation._instagram_story_username(url):
        return "story"
    path = urlparse(url).path.strip("/")
    if automation._matches_domain(automation.web_host(url, secure=True), "instagram.com") and path and "/" not in path:
        return "follow"  # profil instagram.com/<compte>
    return ""  # type inconnu : aucune tâche « visite » chez le distributeur, elle sera ignorée


def parse_reward(text: str) -> str:
    match = _REWARD_RE.search(text or "")
    return match.group() if match else ""
