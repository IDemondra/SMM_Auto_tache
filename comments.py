"""Texte et publication des tâches de commentaire Instagram."""

import asyncio
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import urlsplit


_ACTION = re.compile(
    r"^[^\w\n]*action\s*:\s*(?:(?:(?:leave|write|post|add|make) (?:a |the |your )?)?comment"
    r"|(?:(?:laisser?|publier?) (?:un |le )?)?commentaire|commenter?)\b",
    re.I | re.M,
)
_TEXT = re.compile(r"^[^\w\n]*(?:comment(?: text)?|commentaire) *:[ \t]*([^\r\n]+)", re.I | re.M)
_REWARD = re.compile(r"[-─—\s]*(?:[^\w\n]*reward\s*:\s*[\d.,]+\s*cashcoins?)?", re.I)
_FORMATS = {"MessageEntityPre", "MessageEntityCode", "MessageEntityBlockquote"}
_EDITOR = (
    'form :is(textarea, [contenteditable="true"]):is('
    '[aria-label^="Add a comment" i], [placeholder^="Add a comment" i], '
    '[aria-label^="Ajouter un commentaire" i], [placeholder^="Ajouter un commentaire" i]):visible'
)
_PUBLISH = re.compile(r"^(post|publier)$", re.I)


class CommentUnavailable(RuntimeError):
    """L’éditeur ou le bouton manque avant toute tentative de publication."""


class CommentUnconfirmed(RuntimeError):
    """Le commentaire a été soumis mais sa présence n’a pas pu être confirmée."""


def message_text(message) -> str:
    return getattr(message, "raw_text", None) or getattr(message, "text", None) or ""


def is_task(text: str) -> bool:
    return bool(_ACTION.search(text))


def post_id(url: str) -> str | None:
    """Identifiant commun aux liens d’une même publication, sans les paramètres de suivi."""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in
                {"instagram.com", "www.instagram.com", "m.instagram.com"}
                or parsed.port not in (None, 443) or parsed.username is not None):
            return None
    except ValueError:
        return None
    match = re.fullmatch(r"/(?:p|reel|tv)/([A-Za-z0-9_-]+)/?", parsed.path)
    return match.group(1) if match else None


def _valid_text(text: str) -> str | None:
    text = text.strip()
    if (not 1 <= len(text) <= 2200 or text.startswith("/")
            or re.search(r"https?://|[\x00-\x08\x0b-\x1f\x7f]", text, re.I)):
        return None
    return text


def standalone_text(message) -> str | None:
    """Un seul bloc de texte du distributeur, éventuellement suivi de son indicateur ✅."""
    raw = message_text(message).strip()
    if not raw or is_task(raw):
        return None
    labeled = _TEXT.fullmatch(raw)
    if labeled:
        return labeled.group(1)
    entities = getattr(message, "get_entities_text", None)
    if not entities:
        return None
    blocks = [text.strip() for entity, text in entities() if type(entity).__name__ in _FORMATS]
    if len(blocks) == 1 and (raw == blocks[0] or raw.removesuffix("✅").strip() == blocks[0]):
        return blocks[0]
    return None


async def read_task_text(client, peer, task, *, allowed, timeout: float = 12):
    """Lit le texte joint ou le tout premier message qui suit dans ce chat privé."""
    raw = message_text(task)
    inline = list(_TEXT.finditer(raw))
    if inline:
        if len(inline) != 1 or not _REWARD.fullmatch(raw[inline[0].end():].strip()):
            return None, task
        return _valid_text(inline[0].group(1)), task
    if client is None or peer is None:
        return None, task

    async def next_message():
        while allowed():
            following = await client.get_messages(peer, min_id=task.id, reverse=True, limit=1)
            if following:
                message = following[0]
                peer_id = getattr(peer, "id", peer)
                if (message.id <= task.id or getattr(message, "out", False) or getattr(message, "fwd_from", None)
                        or getattr(message, "sender_id", peer_id) != peer_id
                        or getattr(message, "reply_to_msg_id", None) not in (None, task.id)):
                    return None, task
                return _valid_text(standalone_text(message) or ""), message
            await asyncio.sleep(0.5)
        return None, task

    try:
        return await asyncio.wait_for(next_message(), timeout)
    except asyncio.TimeoutError:
        return None, task


def _reserve(db, profile: str, media: str, url: str) -> bool:
    # On garde la réservation si la publication échoue ou si sa confirmation se perd.
    with closing(sqlite3.connect(db)) as conn, conn:
        inserted = conn.execute(
            "INSERT OR IGNORE INTO seen (key, url, action, created_at) VALUES (?, ?, ?, ?)",
            (f"comment:{profile}:{media}", url, "comment", datetime.now(timezone.utc).isoformat()),
        )
        return inserted.rowcount == 1


async def publish(page, url: str, text: str, *, db, profile: str, allowed) -> None:
    """Soumet une fois et confirme la présence du commentaire après rechargement."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    media = post_id(url)
    if not media or post_id(page.url) != media or not _valid_text(text):
        raise RuntimeError("La publication Instagram ou le texte du commentaire est introuvable.")

    editor = page.locator(_EDITOR)
    visible_comment = page.get_by_text(text, exact=True).and_(page.locator(":visible:not(form *)"))
    try:
        await editor.wait_for(state="visible", timeout=8000)
        if await visible_comment.count():
            raise RuntimeError("Ce commentaire est déjà visible sur la publication.")
        await editor.fill(text, timeout=5000)
    except PlaywrightTimeout as error:
        raise CommentUnavailable("Zone de commentaire indisponible.") from error
    except PlaywrightError as error:
        raise RuntimeError("La zone de commentaire Instagram est inaccessible ou ambiguë.") from error

    publish_button = editor.locator("xpath=ancestor::form[1]").get_by_role("button", name=_PUBLISH)
    try:
        await publish_button.wait_for(state="visible", timeout=5000)
    except PlaywrightTimeout as error:
        raise CommentUnavailable("Bouton Publier introuvable.") from error
    except PlaywrightError as error:
        raise RuntimeError("Le bouton de publication du commentaire est introuvable ou ambigu.") from error

    if not allowed() or post_id(page.url) != media:
        raise RuntimeError("Publication du commentaire annulée.")
    if not _reserve(db, profile, media, url):
        raise RuntimeError("Un commentaire a déjà été tenté sur cette publication avec ce profil.")
    try:
        await publish_button.click(timeout=5000)
        await visible_comment.first.wait_for(state="visible", timeout=10000)
        await page.reload(wait_until="domcontentloaded", timeout=15000)
        await visible_comment.first.wait_for(state="visible", timeout=10000)
    except PlaywrightError as error:
        raise CommentUnconfirmed("Commentaire non confirmé après le clic.") from error
    if post_id(page.url) != media:
        raise CommentUnconfirmed("Impossible de confirmer le commentaire sur la publication d’origine.")
