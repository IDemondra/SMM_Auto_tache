"""Reconstituer l'étape en cours dans la conversation SMM au lancement d'une série."""
from __future__ import annotations

import re
from datetime import datetime

from .. import comments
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
from .parsing import extract_task_urls, guess_action
from .proofs import _requests_proof
from .storage import db_new_task, last_task_profile


async def initial_history(client, entity, timeout):
    """Les crédits tardifs ne changent pas l'étape. Une commande peut encore attendre sa réponse."""
    remaining = None
    while not runtime.STOP_REQUESTED:
        recent = await guarded_history(client, entity, 32)
        if runtime.STOP_REQUESTED or runtime.GUARD.paused:
            return []
        recent = [m for m in recent if getattr(m, "out", False)
                  or not runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(m))]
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
        if saved and saved[:2] == (msg.id, urls[0]):
            return _account_label_key(saved[3]), saved[2]
    return "", None


async def resume_tasks(recent, profiles, menu):
    """Ne réserver les propositions encore ouvertes qu'au moment de leur exécution normale."""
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
        if action not in SMM_TASK_TYPES or not db_new_task(msg.id, urls[0], action, record=False):
            break
        tasks.append(msg)
    if not tasks:
        return None
    label, saved_account = _task_owner(m for m in recent if m.id < tasks[-1].id)
    if not label or label in runtime.FLAGGED_ACCOUNTS or label in menu.reviewed:
        return None
    while label not in profiles and menu.deferred and not runtime.STOP_REQUESTED:
        await menu.find_more(profiles)
    account = profiles.get(label)
    if not account or (saved_account and account != saved_account) or account_blocked(account):
        return None
    return list(reversed(tasks)), label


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
