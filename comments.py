"""Texte et publication des tâches de commentaire Instagram."""

import asyncio
import re
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import urljoin, urlsplit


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
_MOBILE_EDITOR = (
    ':is(textarea, input[type="text"], input:not([type]), [contenteditable="true"], '
    '[contenteditable="plaintext-only"]):is('
    + ", ".join(f'[{attr}^="{hint}" i]'
                for attr in ("aria-label", "placeholder", "aria-placeholder", "data-placeholder")
                for hint in ("Add a comment", "Ajouter un commentaire", "Comment as ", "Commenter en tant que ",
                             "Commentaire", "Comment"))
    + "):visible"
)
_OPEN_COMMENTS = re.compile(
    r"^(?:[\d.,\s]+[kmb]?\s+)?(?:comments?|commenter|commentaires?|add a comment|ajouter un commentaire)"
    r"(?:\s*[\d.,\s]+[kmb]?|…|\.\.\.)?$", re.I)
_VIEW_COMMENTS = re.compile(
    r"^(?:view (?:all )?(?:[\d.,\s]+ )?comments|(?:voir|afficher) (?:tous )?les (?:[\d.,\s]+ )?commentaires)$", re.I)
_PUBLISH = re.compile(r"^(post|publier)$", re.I)


class CommentUnavailable(RuntimeError):
    """L’éditeur ou le bouton manque avant toute tentative de publication."""


class CommentUnconfirmed(RuntimeError):
    """Le commentaire a été soumis mais sa présence n’a pas pu être confirmée."""


def message_text(message) -> str:
    return getattr(message, "raw_text", None) or getattr(message, "text", None) or ""


def is_task(text: str) -> bool:
    return bool(_ACTION.search(text))


def post_id(url: str, *, allow_comments: bool = False) -> str | None:
    """Identifiant commun aux liens d’une même publication, sans les paramètres de suivi."""
    try:
        parsed = urlsplit(url)
        if (parsed.scheme != "https" or parsed.hostname not in
                {"instagram.com", "www.instagram.com", "m.instagram.com"}
                or parsed.port not in (None, 443) or parsed.username is not None):
            return None
    except ValueError:
        return None
    match = re.fullmatch(r"/(?:p|reel|tv)/([A-Za-z0-9_-]+)(/comments)?/?", parsed.path)
    return match[1] if match and (allow_comments or not match[2]) else None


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


async def _on_screen(page, locator) -> bool:
    """Visible pour Playwright ne suffit pas : le champ du volet mobile peut être sous l'écran."""
    try:
        box = await locator.first.bounding_box(timeout=1000)
        size = await page.evaluate("() => ({width: innerWidth, height: innerHeight})")
    except Exception:
        return False
    if not box or not size:
        return False
    return box["y"] >= -2 and box["y"] + box["height"] <= size["height"] + 2


async def _open_mobile_comments(page, target, media: str, mobile: bool = False) -> None:
    """Le volet peut se refermer au rechargement de la publication."""
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    button = page.get_by_role("button", name=_OPEN_COMMENTS)
    more = page.get_by_role("link", name=_OPEN_COMMENTS).or_(
        page.get_by_role("link", name=_VIEW_COMMENTS)).or_(page.get_by_role("button", name=_VIEW_COMMENTS))
    # Sur mobile réel (Termux lent), l'ouverture du volet ou la page /comments/ dépassent souvent 8 s.
    await target.or_(button).or_(more).first.wait_for(
        state="visible", timeout=30000 if mobile else 8000)
    if await _on_screen(page, target):
        return
    opener = (button if await button.count() else more).first
    href = await opener.get_attribute("href", timeout=8000 if mobile else 3000)
    if href and post_id(urljoin(page.url, href), allow_comments=True) != media:
        raise RuntimeError("Ouverture des commentaires annulée.")
    await opener.click(timeout=10000 if mobile else 5000)
    if href:
        # Le lien charge la page /comments/ : laisser la navigation se terminer avant l'éditeur.
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000 if mobile else 5000)
        except PlaywrightTimeout:
            pass


async def _own_comment(matches, username: str, media: str) -> bool:
    """Le pseudo doit être celui de l'auteur de cette ligne, jamais une mention ou une réponse voisine."""
    if not username or not re.fullmatch(r"[A-Za-z0-9_.]{1,30}", username):
        return False
    return await matches.evaluate_all(r"""(texts, {user, media}) => texts.some(text => {
        if (text.closest('a, header, nav, figcaption, h1, [role="textbox"]')) return false;
        const items = 'li, [role="listitem"], [data-comment-id]';
        const item = text.closest(items);
        for (let row = text.parentElement; row; row = row.parentElement) {
            if (row.matches('ul, ol, article, main, body, [role="list"], [role="dialog"]')) break;
            const links = [...row.querySelectorAll('a[href]')].filter(a =>
                a.closest(items) === item && a.getClientRects().length && !a.closest('header, nav'));
            const refs = links.map(a => a.pathname.match(/^\/(?:p|reel|tv)\/([^/]+)\/c\//)).filter(Boolean);
            // Hors liste, exiger un lien de commentaire ou une ligne datée avec « Répondre ».
            if (row !== item && !refs.length) {
                if (row.querySelectorAll('time').length !== 1 ||
                    ![...row.querySelectorAll('button, [role="button"]')].some(b =>
                        /^(reply|répondre)$/i.test(b.innerText.trim()))) continue;
            }
            if (refs.length > 1 || refs.some(ref => ref[1] !== media)) return false;
            const authors = links.filter(a => a.innerText.trim() &&
                (a.compareDocumentPosition(text) & Node.DOCUMENT_POSITION_FOLLOWING) &&
                /^\/[a-z0-9_.]{1,30}\/?$/i.test(a.pathname));
            if (authors.length !== 1) return false;
            const [author] = authors;
            return /^https:\/\/(?:(?:www|m)\.)?instagram\.com$/.test(author.origin) &&
                author.pathname.split('/')[1].toLowerCase() === user &&
                author.innerText.trim().toLowerCase() === user;
        }
        return false;
    })""", {"user": username.lower(), "media": media})


async def publish(page, url: str, text: str, *, db, profile: str, allowed,
                  username: str = "", mobile: bool = False) -> None:
    """Confirme un commentaire du compte actif ou le soumet une seule fois."""
    from playwright.async_api import Error as PlaywrightError
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    media = post_id(url)

    def on_post() -> bool:
        return post_id(page.url, allow_comments=mobile) == media

    if not media or not on_post() or not _valid_text(text):
        raise RuntimeError("La publication Instagram ou le texte du commentaire est introuvable.")

    editor = page.locator(_MOBILE_EDITOR if mobile else _EDITOR)
    visible_comment = page.get_by_text(text, exact=True).and_(
        page.locator(":visible:not(form *, [contenteditable], [contenteditable] *)"))
    try:
        target = editor.or_(visible_comment)
        if mobile:
            await _open_mobile_comments(page, target, media, mobile)
        await target.first.wait_for(state="visible", timeout=30000 if mobile else 8000)
        if not allowed() or not on_post():
            raise RuntimeError("Publication du commentaire annulée.")
        if await visible_comment.count():
            if not await _own_comment(visible_comment, username, media):
                raise RuntimeError("Commentaire déjà visible. Impossible de confirmer que ce profil en est l’auteur.")
            if not allowed() or not on_post():
                raise RuntimeError("Confirmation du commentaire annulée.")
            _reserve(db, profile, media, url)
            return
        await editor.fill(text, timeout=15000 if mobile else 5000)
    except PlaywrightTimeout as error:
        raise CommentUnavailable("Zone de commentaire indisponible.") from error
    except PlaywrightError as error:
        raise RuntimeError("La zone de commentaire Instagram est inaccessible ou ambiguë.") from error

    form = editor.locator("xpath=ancestor::form[1]")
    if mobile and not await form.count():
        # Hors formulaire, rester dans le bloc de saisie voisin de l'éditeur.
        form = editor.locator("xpath=ancestor::*[position() <= 4 and not(self::html or self::body or "
                              "self::main or self::article)][.//button or .//*[@role='button']][1]")
    publish_button = form.get_by_role("button", name=_PUBLISH)
    try:
        await publish_button.wait_for(state="visible", timeout=15000 if mobile else 5000)
    except PlaywrightTimeout as error:
        raise CommentUnavailable("Bouton Publier introuvable.") from error
    except PlaywrightError as error:
        raise RuntimeError("Le bouton de publication du commentaire est introuvable ou ambigu.") from error

    if not allowed() or not on_post():
        raise RuntimeError("Publication du commentaire annulée.")
    if not _reserve(db, profile, media, url):
        raise RuntimeError("Un commentaire a déjà été tenté sur cette publication avec ce profil.")
    try:
        await publish_button.click(timeout=15000 if mobile else 5000)
        await visible_comment.first.wait_for(state="visible", timeout=30000 if mobile else 10000)
        await page.reload(wait_until="domcontentloaded", timeout=15000)
        if mobile and on_post():
            await _open_mobile_comments(page, editor.or_(visible_comment), media, mobile)
        await visible_comment.first.wait_for(state="visible", timeout=30000 if mobile else 10000)
    except PlaywrightError as error:
        raise CommentUnconfirmed("Commentaire non confirmé après le clic.") from error
    if not on_post():
        raise CommentUnconfirmed("Impossible de confirmer le commentaire sur la publication d’origine.")
