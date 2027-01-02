"""Lecture de l’historique Telegram et gestion des délais."""
from __future__ import annotations

import asyncio

from .. import automation, comments
from .. import userbot as runtime
from .delivery import _note_flood_wait, _require_access
from .guards import _process_flagged
from .parsing import extract_task_urls, is_task_offer


class LiveReplies:
    """Réponses reçues par Telethon, dédoublonnées pour la série en cours."""

    def __init__(self):
        self._messages = {}
        self._ready = asyncio.Event()
        self.checked_id = None
        self.checked_at = 0.0

    def clear(self):
        self._messages.clear()
        self._ready.clear()
        self.checked_id = None
        self.checked_at = 0.0

    def add(self, msg):
        if (getattr(msg, "out", False) or getattr(msg, "fwd_from", None)
                or runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(msg))):
            return
        self._messages[msg.id] = msg
        if len(self._messages) > 32:
            del self._messages[min(self._messages)]
        self._ready.set()

    async def read(self, after, timeout):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED and not runtime.GUARD.paused:
            replies = [self._messages[mid] for mid in sorted(self._messages, reverse=True) if mid > after]
            if replies:
                return replies
            remaining = deadline - loop.time()
            if remaining <= 0:
                break
            self._ready.clear()
            try:
                await asyncio.wait_for(self._ready.wait(), min(remaining, 0.25))
            except asyncio.TimeoutError:
                pass  # Vérifier Stop sans solliciter Telegram.
        return []


def live_replies(client):
    if runtime.RUN_ACTIVE and runtime.RUN_MENU and runtime.CLIENT is client:
        return runtime.LIVE_REPLIES
    return None


def _note_poll_duration(elapsed: float) -> None:
    if elapsed >= 2.5:
        _note_flood_wait(elapsed)
    else:
        runtime.POLL_INTERVAL = max(1.0, runtime.POLL_INTERVAL * 0.9)


async def _sleep_poll(seconds: float) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0 and not runtime.STOP_REQUESTED:
        step = min(0.5, remaining)
        await asyncio.sleep(step)
        remaining -= step


async def _history_messages(client, entity, limit, *, offset_id=0):
    """Lecture d'historique espacée et adaptée si Telegram impose une attente."""
    from telethon.errors import FloodWaitError

    while True:
        if runtime.LAST_HISTORY_CALL and runtime.POLL_INTERVAL > 1.0:
            wait = runtime.POLL_INTERVAL - (runtime.time.monotonic() - runtime.LAST_HISTORY_CALL)
            if wait > 0:
                await runtime._sleep_poll(wait)
        started = runtime.time.monotonic()
        runtime.LAST_HISTORY_CALL = started
        try:
            timeout = min(20.0, automation.task_timeout(runtime.CFG))
            options = {"offset_id": offset_id} if offset_id else {}
            messages = await asyncio.wait_for(client.get_messages(entity, limit=limit, **options), timeout=timeout)
        except FloodWaitError as error:
            runtime.LAST_HISTORY_CALL = runtime.time.monotonic()
            _note_flood_wait(error.seconds)
            await runtime._sleep_poll(max(1.0, float(error.seconds)))
            if runtime.STOP_REQUESTED:
                raise
            continue
        finished = runtime.time.monotonic()
        _note_poll_duration(finished - started)
        runtime.LAST_HISTORY_CALL = finished
        return messages


async def guarded_history(client, entity, limit, *, after=None, offset_id=0, live_after=None, wait=0):
    """Pendant un CAPTCHA, seule la lecture des réponses reste autorisée."""
    live = live_replies(client)
    messages = []
    if live and live_after is not None:
        messages = await live.read(max(live_after, runtime.GUARD.resume_after), wait)
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            return []
    if not messages:
        options = {"offset_id": offset_id} if offset_id else {}
        messages = await runtime._history_messages(client, entity, limit, **options)
    await _process_flagged(messages)
    if after is not None and runtime.RUN_ACTIVE:
        replies = [msg for msg in messages if msg.id > after and not getattr(msg, "out", False)
                   and not runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(msg))]
        if replies and all(getattr(msg, "photo", None) and not comments.message_text(msg).strip()
                           and not getattr(msg, "buttons", None) for msg in replies):
            await _process_flagged(replies, image_only=True)
    while runtime.GUARD.paused:
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            return []
        await runtime._sleep_poll(max(3.0, runtime.POLL_INTERVAL))
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            return []
        _require_access()
        messages = await runtime._history_messages(client, entity, 12)
        await _process_flagged(messages)
    cutoff = runtime.GUARD.resume_after
    if live and not offset_id:
        live.checked_id = max(cutoff, messages[0].id if messages else 0)
        live.checked_at = runtime.time.monotonic()
    return [msg for msg in messages if msg.id > cutoff] if cutoff else messages


def tasks_after(messages, after: int) -> list:
    """Extraire les nouvelles propositions de l’historique, de la plus ancienne à la plus récente."""
    return [msg for msg in reversed(messages) if msg.id > after and not getattr(msg, "out", False)
            and extract_task_urls(msg)]


async def send_and_wait(client, entity, text: str, timeout: float = 20, interval: float = 2,
                        after_task: int | None = None) -> list:
    """Avant une relance du menu, donner priorité aux tâches arrivées depuis la dernière lecture."""
    _require_access()
    if runtime.DRY_RUN:
        raise RuntimeError("Envoi bloqué en lecture seule.")
    if runtime.RUN_ACTIVE and runtime.STOP_REQUESTED:
        return []
    cutoff = runtime.GUARD.resume_after
    live = live_replies(client)
    opening = (runtime.RUN_ACTIVE and runtime.RUN_MENU and not runtime.RUN_MENU.last_chosen
               and after_task is None and text in ("📝Tasks📝", "Instagram"))
    # Les étapes consécutives d'un même menu ont déjà un repère vérifié.
    if (live and after_task is None and live.checked_id is not None and live.checked_id >= cutoff
            and not runtime.GUARD.paused
            and runtime.time.monotonic() - live.checked_at < 1.0):
        before = live.checked_id
        msgs = await live.read(before, 0) if opening else []
    else:
        msgs = await guarded_history(client, entity, 12 if opening or after_task is not None else 1)
        before = msgs[0].id if msgs else runtime.GUARD.resume_after
    if (runtime.GUARD.paused or runtime.GUARD.resume_after != cutoff
            or text.strip().lstrip("@").casefold() in runtime.FLAGGED_ACCOUNTS):
        return []
    _require_access()
    if runtime.RUN_ACTIVE and runtime.STOP_REQUESTED:
        return []
    if after_task is not None and (pending := tasks_after(msgs, after_task)):
        return pending
    if opening:
        # Un crédit tardif peut masquer une offre arrivée entre la lecture du menu et l'envoi.
        latest = next((msg for msg in msgs if getattr(msg, "out", False)
                       or not runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(msg))), None)
        if latest and is_task_offer(latest):
            return [latest]
    sent = await asyncio.wait_for(client.send_message(entity, text), timeout=automation.task_timeout(runtime.CFG))
    if live and after_task is None and isinstance(getattr(sent, "id", None), int):
        before = max(before, sent.id)
    deadline = runtime.time.monotonic() + timeout
    while runtime.time.monotonic() < deadline:
        if runtime.RUN_ACTIVE and runtime.STOP_REQUESTED:
            return []
        wait = min(runtime.POLL_INTERVAL, deadline - runtime.time.monotonic())
        msgs = await guarded_history(client, entity, 5, after=before, live_after=before, wait=wait)
        if runtime.STOP_REQUESTED or runtime.GUARD.paused:
            return []
        new = [m for m in msgs if getattr(m, "id", 0) > before and not getattr(m, "out", False)
               and not runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(m))]
        if new:
            return list(reversed(new))
        if runtime.GUARD.resume_after > before:
            return []
        if not live:
            await runtime._sleep_poll(runtime.POLL_INTERVAL if runtime.POLL_INTERVAL > 1.0 else float(interval))
    return []


async def test_click(client, entity, timeout: float = 20, interval: float = 2,
                     after_task: int | None = None) -> list:
    """Test réel du clic SMM : envoyer « 📝Tasks📝 » (= toucher le bouton du bas)."""
    return await runtime.send_and_wait(client, entity, "📝Tasks📝", timeout, interval, after_task)
