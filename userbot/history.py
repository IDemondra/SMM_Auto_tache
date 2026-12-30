"""Lecture de l’historique Telegram et gestion des délais."""
from __future__ import annotations

import asyncio

from .. import automation, comments
from .. import userbot as runtime
from .delivery import _note_flood_wait, _require_access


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


async def _history_messages(client, entity, limit):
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
            messages = await asyncio.wait_for(client.get_messages(entity, limit=limit), timeout=timeout)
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


async def send_and_wait(client, entity, text: str, timeout: float = 20, interval: float = 2) -> list:
    """Envoie un texte (= clic sur un bouton de réponse) et attend la réponse."""
    _require_access()
    if runtime.DRY_RUN:
        raise RuntimeError("Envoi bloqué en lecture seule.")
    if runtime.RUN_ACTIVE and runtime.STOP_REQUESTED:
        return []
    msgs = await runtime._history_messages(client, entity, 1)
    _require_access()
    if runtime.RUN_ACTIVE and runtime.STOP_REQUESTED:
        return []
    before = msgs[0].id if msgs else 0
    await asyncio.wait_for(client.send_message(entity, text), timeout=automation.task_timeout(runtime.CFG))
    deadline = runtime.time.monotonic() + timeout
    while runtime.time.monotonic() < deadline:
        if runtime.RUN_ACTIVE and runtime.STOP_REQUESTED:
            return []
        msgs = await runtime._history_messages(client, entity, 5)
        new = [m for m in msgs if getattr(m, "id", 0) > before and not getattr(m, "out", False)
               and not runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(m))]
        if new:
            if runtime.RUN_ACTIVE and all(getattr(m, "photo", None) and not comments.message_text(m).strip()
                                  and not getattr(m, "buttons", None) for m in new):
                raise RuntimeError("SMM Kingdom a répondu par une image seule. Nouvelle lecture nécessaire.")
            return list(reversed(new))
        await runtime._sleep_poll(runtime.POLL_INTERVAL if runtime.POLL_INTERVAL > 1.0 else float(interval))
    return []


async def test_click(client, entity, timeout: float = 20, interval: float = 2) -> list:
    """Test réel du clic SMM : envoyer « 📝Tasks📝 » (= toucher le bouton du bas)."""
    return await runtime.send_and_wait(client, entity, "📝Tasks📝", timeout, interval)
