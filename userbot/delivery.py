"""Envoi des rapports, actions Telegram et passage à la tâche suivante."""
from __future__ import annotations

import asyncio
import logging
import re

from .. import automation
from .. import userbot as runtime
from ..access import CompanionAccess
from ..messages import send_report, task_success_message
from .guards import check_task_allowed
from .parsing import _flatten_buttons
from .storage import _discard_follow


def _console_text(text: str) -> str:
    text = re.sub(r"\[SMM(?:\s+dry-run)?\]\s*", "", text, flags=re.I)
    text = re.sub(r"\bSMM\s+Kingdom\b", "service de tâches", text, flags=re.I)
    text = re.sub(r"\bSMM\b", "", text, flags=re.I)
    return re.sub(r"[ \t]{2,}", " ", text)


async def report_owner(text: str, photo: str | None = None) -> None:
    """Envoie le rapport au bot configuré ou affiche son contenu dans la console."""
    token, chat_id = runtime.CFG.get("_report_token"), runtime.CFG.get("_report_chat_id")
    if not token or not chat_id:
        console_text = _console_text(text)
        level = logging.WARNING if text.lstrip().startswith(("⚠️", "❌", "🔐")) else logging.INFO
        runtime.log.log(level, "%s", console_text)
        return
    from telegram import Bot

    try:
        async with Bot(token) as b:
            await send_report(b, chat_id, {"screenshot": photo}, text)
    except Exception as e:
        runtime.log.warning("Rapport Telegram indisponible (%s)", type(e).__name__)


async def _report_task_completed(action: str) -> None:
    text = task_success_message(action)
    if not text:
        return
    runtime.log.info("%s", text)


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
            if runtime.RUN_ACTIVE and action == "follow":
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


class AccessPaused(asyncio.CancelledError):
    """Interrompre l'action en cours sans transformer une panne en révocation."""


def _require_access() -> None:
    # Au réveil de Termux, les travaux en cours peuvent reprendre avant le minuteur.
    access = runtime.ACCESS
    if isinstance(access, CompanionAccess) and not access.revoked.is_set() and runtime.SHUTDOWN_TASK is None:
        if not access.active or access.waiting_control:
            raise AccessPaused
    if access is None or not access.active:
        raise asyncio.CancelledError


def _note_flood_wait(seconds) -> None:
    runtime.POLL_INTERVAL = min(5.0, max(runtime.POLL_INTERVAL * 1.5, float(seconds or 0) / 2))


async def _wait_while_running(seconds: int) -> None:
    """Laisser Stop interrompre une pause sans annuler une tâche en cours."""
    deadline = runtime.time.monotonic() + seconds
    while runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED and (remaining := deadline - runtime.time.monotonic()) > 0:
        await asyncio.sleep(min(0.5, remaining))
