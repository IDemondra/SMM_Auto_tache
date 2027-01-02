"""Reconstituer l'étape en cours dans la conversation SMM au lancement d'une série."""
from __future__ import annotations

import re
from datetime import datetime

from .. import automation, comments
from .. import userbot as runtime
from ..messages import SMM_TASK_TYPES, distributor_account_status
from .accounts import (
    _ACCOUNT_LABEL_RE,
    _account_buttons,
    _account_label_key,
    _detected_distributor_accounts,
    _domain_for_url,
    _is_account_prompt,
    _matching_accounts,
)
from .guards import account_blocked
from .history import guarded_history
from .parsing import _flatten_buttons, extract_task_urls, guess_action, is_task_offer
from .proofs import _requests_proof
from .storage import db_new_task, interrupted_task, last_task_profile


class ResumeUnavailable(RuntimeError):
    """La conversation ne permet pas de continuer la reprise en sécurité."""


def _receipt(msg):
    return not getattr(msg, "out", False) and runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(msg))


async def _current_messages(client, entity):
    """Remonter les lots de reçus jusqu'à l'étape active et au dernier choix de compte."""
    recent = []
    limit, offset = 32, 0
    newest = None
    cutoff = runtime.GUARD.resume_after
    while not runtime.STOP_REQUESTED:
        page = await guarded_history(client, entity, limit, offset_id=offset)
        if runtime.STOP_REQUESTED or runtime.GUARD.paused:
            return []
        if offset and runtime.GUARD.resume_after != cutoff:
            return None
        if offset and page and page[0].id >= offset:
            raise ResumeUnavailable("Historique SMM incomplet. Relance l’automatisation pour vérifier la tâche.")
        if not offset and page:
            newest = page[0].id
            cutoff = runtime.GUARD.resume_after
        visible = [m for m in page if not _receipt(m)]
        recent.extend(visible)
        if len(page) < limit:
            break
        if recent:
            latest = recent[0]
            if getattr(latest, "out", False) or not (extract_task_urls(latest) or comments.standalone_text(latest)):
                break
            if visible and _task_owner(visible) is not None:
                break
        offset, limit = page[-1].id, 100
    if offset and not runtime.STOP_REQUESTED:
        # Une sélection plus récente invalide les pages lues, un crédit seul ne change rien.
        head = await guarded_history(client, entity, 32)
        if not any(m.id == newest for m in head) or any(m.id > newest and not _receipt(m) for m in head):
            return None
    return recent


async def initial_history(client, entity, timeout):
    """Les crédits tardifs ne changent pas l'étape. Une commande peut encore attendre sa réponse."""
    remaining = None
    while not runtime.STOP_REQUESTED:
        recent = await _current_messages(client, entity)
        if recent is None:
            continue
        if not recent or not getattr(recent[0], "out", False):
            return recent
        if remaining is None:
            sent = getattr(recent[0], "date", None)
            if isinstance(sent, datetime):
                age = (datetime.now(sent.tzinfo) - sent).total_seconds()
                remaining = timeout - max(0, age)
            else:
                remaining = min(timeout, runtime.POLL_INTERVAL)
        if remaining <= 0:
            break
        delay = min(remaining, max(1.0, runtime.POLL_INTERVAL))
        await runtime._sleep_poll(delay)
        remaining -= delay
    return []  # Ne pas réutiliser la tâche ou le clavier antérieur à une commande sans réponse.


def network_prompt(msg):
    text = comments.message_text(msg)
    if "choose social network" in text.casefold() or distributor_account_status(text) == "empty":
        return True
    buttons = {label.casefold() for label in _account_buttons(msg)}
    return {"instagram", "tiktok"} <= buttons and not extract_task_urls(msg) and not _is_account_prompt(msg)


def _command(text):
    return re.sub(r"^\W+|\W+$", "", text.casefold())


def _task_owner(older):
    """Remonter jusqu'au dernier pseudo ou à une tâche locale, sans franchir de changement de menu."""
    saved = last_task_profile()
    for msg in older:
        text = comments.message_text(msg).strip()
        if getattr(msg, "fwd_from", None):
            break
        if getattr(msg, "out", False):
            command = _command(text)
            if command in runtime.VALIDATE_WORDS + runtime.SKIP_WORDS + runtime.UPLOAD_WORDS:
                continue
            if not text and getattr(msg, "photo", None):
                continue
            if command in (*runtime.BACK_WORDS, "instagram", "tiktok", "tasks"):
                break
            if _ACCOUNT_LABEL_RE.fullmatch(text):
                return _account_label_key(text), None
            break
        if comments.standalone_text(msg) or runtime._PROOF_SAVED_RE.search(text) or _requests_proof(msg, text):
            continue
        urls = extract_task_urls(msg)
        if len(urls) != 1:
            break
        if saved and saved[0] == msg.id:
            if automation._task_url_key(saved[1]) == automation._task_url_key(urls[0]):
                return _account_label_key(saved[3]), saved[2]
            break
    else:
        return None  # Fin de page sans décision. La sélection peut se trouver plus haut.
    return "", None  # Changement de menu ou contexte ambigu.


async def resume_tasks(recent, profiles, menu):
    """None si aucune offre, liste vide si la reprise est impossible, sinon tâches à reprendre."""
    tasks = []
    for msg in recent:
        if getattr(msg, "out", False) or getattr(msg, "fwd_from", None):
            break
        if comments.standalone_text(msg):
            continue
        urls = extract_task_urls(msg)
        if len(urls) != 1 or _domain_for_url(urls[0]) != "instagram.com":
            break
        action = guess_action(comments.message_text(msg), urls[0])
        if action not in SMM_TASK_TYPES:
            break
        if not db_new_task(msg.id, urls[0], action, record=False):
            state = runtime.RUN_PROGRESS
            if not tasks and state and interrupted_task(msg.id, urls[0], action, state.account):
                owner = _task_owner(m for m in recent if m.id < msg.id)
                if owner is not None and owner[0] != state.label:
                    return [], ""
                while state.label not in profiles and menu.deferred and not runtime.STOP_REQUESTED:
                    await menu.find_more(profiles)
                if (profiles.get(state.label) == state.account and not account_blocked(state.account)
                        and state.label not in menu.reviewed and state.label not in runtime.FLAGGED_ACCOUNTS):
                    return [msg], state.label
                return [], ""
            break
        tasks.append(msg)
    if not tasks:
        # Une réservation interrompue empêche de rejouer la tâche, pas de voir son clavier.
        return ([], "") if recent and is_task_offer(recent[0]) else None
    label, saved_account = _task_owner(m for m in recent if m.id < tasks[-1].id) or ("", None)
    if not label or label in runtime.FLAGGED_ACCOUNTS or label in menu.reviewed:
        return [], label
    while label not in profiles and menu.deferred and not runtime.STOP_REQUESTED:
        await menu.find_more(profiles)
    account = profiles.get(label)
    if not account or (saved_account and account != saved_account) or account_blocked(account):
        return [], label
    return list(reversed(tasks)), label


async def back_to_menu(client, entity, timeout, interval):
    """Quitter une tâche sans profil confirmé, sans réutiliser le clavier antérieur."""
    from telethon.errors import RPCError

    if runtime.STOP_REQUESTED or runtime.GUARD.paused or not runtime.RUN_ACTIVE:
        return []
    runtime.SELECTED_ACCOUNT = None
    runtime.log.info("Reprise de la tâche impossible. Retour au choix du compte.")
    failure = "Retour au menu non confirmé par SMM. Vérifie la conversation avant de relancer."
    try:
        replies = await runtime.send_and_wait(client, entity, "🔙Back", timeout, interval)
    except (OSError, TimeoutError, RPCError, RuntimeError, ValueError) as error:
        raise ResumeUnavailable(failure) from error
    if runtime.STOP_REQUESTED or runtime.GUARD.paused or not runtime.RUN_ACTIVE:
        return []
    recent = [msg for msg in reversed(replies or ()) if not getattr(msg, "out", False) and not _receipt(msg)]
    if not recent or is_task_offer(recent[0]):
        raise ResumeUnavailable(failure)
    latest = recent[0]
    home = any(_command(button.text) == "tasks" for button in _flatten_buttons(latest)
               if getattr(button, "text", None) and not getattr(button, "url", None))
    if not (home or _command(comments.message_text(latest)) in ("menu", "main menu", "menu principal")
            or _is_account_prompt(latest) or network_prompt(latest)):
        raise ResumeUnavailable(failure)
    return recent


async def resume_keyboard(recent, profiles, menu):
    """Un rappel ou un compte en vérification peut conserver le clavier des pseudos."""
    if not recent:
        return []
    latest = recent[0]
    status = distributor_account_status(comments.message_text(latest))
    if status not in ("review", "flagged") and not _is_account_prompt(latest):
        return []
    reviews = []
    labels = []
    for msg in recent:
        text = comments.message_text(msg).strip()
        if getattr(msg, "out", False):
            command = _command(text)
            if command in (*runtime.BACK_WORDS, "tasks", "tiktok"):
                break
            if command in runtime.VALIDATE_WORDS or _ACCOUNT_LABEL_RE.fullmatch(text):
                continue
            break
        if "choose social network" in text.casefold():
            labels = labels or _detected_distributor_accounts([msg], "instagram.com")
            break
        status = distributor_account_status(text)
        if status == "review":
            reviews.append(text)
        if status not in ("review", "flagged") and not _is_account_prompt(msg):
            break
        if labels and _is_account_prompt(msg) and msg is not latest:
            break
        labels = labels or _account_buttons(msg)
    if not labels:
        return []
    menu.reviewed.update(_account_label_key(label) for label in labels
                         if any(distributor_account_status(text, label) == "review" for text in reviews))
    candidates = _matching_accounts(labels, profiles, "instagram.com", menu=menu)
    if not any(_account_label_key(label) not in menu.reviewed for label in candidates):
        if await menu.find_more(profiles):
            candidates = _matching_accounts(labels, profiles, "instagram.com", menu=menu)
    return candidates
