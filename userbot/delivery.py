"""Envoi des rapports, actions Telegram et passage à la tâche suivante."""
from __future__ import annotations

import asyncio
import re

from .. import automation
from .. import userbot as runtime
from ..messages import send_report
from .guards import check_task_allowed
from .parsing import _flatten_buttons
from .storage import _discard_follow


async def report_owner(text: str, photo: str | None = None) -> None:
    """Rapport via le bot choisi pour SMM ou résumé dans le terminal."""
    token, chat_id = runtime.CFG.get("_report_token"), runtime.CFG.get("_report_chat_id")
    if not token or not chat_id:
        runtime.log.info("[rapport console] %s", text.splitlines()[0] if text else "")
        return
    from telegram import Bot

    try:
        async with Bot(token) as b:
            await send_report(b, chat_id, {"screenshot": photo}, text)
    except Exception as e:
        runtime.log.warning("Rapport Telegram indisponible (%s)", type(e).__name__)


def _button_index(msg, allowed) -> int | None:
    matches = []
    for i, btn in enumerate(_flatten_buttons(msg)):
        label = re.sub(r"^\W+|\W+$", "", str(getattr(btn, "text", "") or "").lower())
        if label in allowed and not getattr(btn, "url", None):
            matches.append(i)
    return matches[0] if len(matches) == 1 else None


async def _send_task_action(send, *args):
    """Borner l’envoi sans rejouer une action dont la réception est incertaine."""
    from telethon.errors import FloodWaitError

    check_task_allowed()
    timeout = automation.task_timeout(runtime.CFG)
    try:
        return await asyncio.wait_for(send(*args), timeout=timeout)
    except FloodWaitError as error:
        _note_flood_wait(error.seconds)
        await runtime._wait_while_running(max(1, error.seconds))
        raise


async def _skip_task(msg, action: str, alternate=None) -> runtime.TaskResult | None:
    """La tâche est déjà réservée en base. Le clavier peut accompagner le texte du commentaire."""
    _require_access()
    if runtime.STOP_REQUESTED or runtime.DRY_RUN:
        return None
    try:
        message_id = msg.id
        index = _button_index(msg, runtime.SKIP_WORDS)
        if index is None and alternate is not None and alternate is not msg:
            msg = alternate
            index = _button_index(msg, runtime.SKIP_WORDS)
        if index is None:
            if runtime.RUN_ACTIVE and action == "follow" and action in runtime.TASK_TYPES:
                await runtime.report_owner("⚠️ Abonnement non confirmé. Impossible de choisir le bouton Skip. Cette tâche ne compte pas.")
                return "failed"
            runtime.log.info("Tâche %s ignorée : aucun bouton Skip unique, reprise au menu.", action)
            return None
        if action == "follow":
            _discard_follow(message_id)
        await _send_task_action(msg.click, index)
    except Exception as error:
        runtime.log.warning("Skip non cliqué (%s)", type(error).__name__)
        return "failed"
    runtime.log.info("Tâche %s ignorée : Skip envoyé.", action)
    return "skip"


def _require_access() -> None:
    # Au réveil de Termux, les travaux en cours peuvent reprendre avant le minuteur.
    if runtime.ACCESS is None or not runtime.ACCESS.active:
        raise asyncio.CancelledError


def _note_flood_wait(seconds) -> None:
    runtime.POLL_INTERVAL = min(5.0, max(runtime.POLL_INTERVAL * 1.5, float(seconds or 0) / 2))


async def _wait_while_running(seconds: int) -> None:
    """Laisser Stop interrompre une pause sans annuler une tâche en cours."""
    deadline = runtime.time.monotonic() + seconds
    while runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED and (remaining := deadline - runtime.time.monotonic()) > 0:
        await asyncio.sleep(min(0.5, remaining))
