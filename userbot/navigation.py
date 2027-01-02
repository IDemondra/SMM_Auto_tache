"""Sélection d’un réseau et d’un compte dans les menus du distributeur."""
from __future__ import annotations

import random

from .. import comments
from .. import userbot as runtime
from ..messages import distributor_account_status
from .accounts import (
    _account_buttons,
    _account_label_key,
    _detected_distributor_accounts,
    _is_account_prompt,
    _matching_accounts,
    _network_domain,
)
from .delivery import _skip_task
from .guards import _process_flagged, account_blocked
from .history import guarded_history, tasks_after
from .parsing import extract_task_urls, is_task_offer
from .proofs import _requests_proof
from .resume import ResumeUnavailable, back_to_menu, initial_history, network_prompt, resume_keyboard, resume_tasks
from .storage import _discard_follow, _pending_account, db_new_skip, db_new_task


def _resume_follow(recent, profiles, reviewed=(), *, defer_skip=False):
    """Une relance du menu ou une image sans légende peut masquer le Follow encore ouvert."""
    reminder = False
    for i, msg in enumerate(recent):  # du plus récent au plus ancien
        text = comments.message_text(msg).strip()
        if getattr(msg, "out", False):
            if text in ("📝Tasks📝", "Instagram"):
                continue
            break
        urls = extract_task_urls(msg)
        if not urls and ((not text and getattr(msg, "photo", None)) or _requests_proof(msg, text)):
            reminder = True
            continue
        if len(urls) == 1 and runtime._FOLLOW_ACTION_RE.search(text):
            key = (runtime.DISTRIBUTOR_ID, msg.id, urls[0])
            if key in runtime.PENDING_PROOF or key in runtime.COMPLETE_PENDING:
                return None
            account = _pending_account(key)
            if account:
                if account_blocked(account):
                    return (msg, None) if defer_skip else None
                for label, profile in profiles.items():
                    if profile == account:
                        if label in reviewed or label in runtime.FLAGGED_ACCOUNTS:
                            return (msg, None) if defer_skip else None
                        return msg, label
                return msg, None  # Le profil enregistré n’est plus connecté.
            if reminder and not db_new_task(msg.id, urls[0], "follow", record=False):
                return None  # Rappel tardif d’une tâche déjà validée ou ignorée.
            # Tâche arrivée entre deux lectures : le pseudo envoyé juste avant doit être identifiable.
            if reminder and i + 1 < len(recent) and getattr(recent[i + 1], "out", False):
                label = _account_label_key(comments.message_text(recent[i + 1]))
                if label in reviewed or label in runtime.FLAGGED_ACCOUNTS:
                    return (msg, None) if defer_skip else None
                if label in profiles and db_new_task(msg.id, urls[0], "follow", account=profiles[label]):
                    return msg, label
            if reminder and (defer_skip or db_new_skip(msg.id, urls[0], "follow")):
                return msg, None
        break
    return None


def _harvested_tasks(messages, profiles, account_menu):
    """Tâches déjà poussées par le distributeur pendant la navigation, avec leur compte."""
    label = account_menu.last_chosen if account_menu else ""
    key = _account_label_key(label)
    if (not label or key not in profiles or key in account_menu.reviewed
            or key in runtime.FLAGGED_ACCOUNTS or account_blocked(profiles[key])):
        return None
    tasks = [msg for msg in messages or [] if extract_task_urls(msg)]
    return (tasks, label) if tasks else None


async def _navigate(client, entity, network: str, timeout: float, interval: float, exclude_labels,
                    profiles=None, previous_candidates=(), account_menu=None):
    if runtime.DRY_RUN:
        raise RuntimeError("Envoi bloqué en lecture seule.")
    domain = _network_domain(network)
    if profiles is None:
        profiles = await runtime._rotation_profiles(domain)
    starting = bool(runtime.RUN_ACTIVE and not runtime.DRY_RUN and domain == "instagram.com"
                    and account_menu and account_menu.starting and not account_menu.last_chosen)
    recent = await initial_history(client, entity, timeout) if starting else await guarded_history(client, entity, 12)
    if runtime.GUARD.paused or runtime.STOP_REQUESTED:
        return ([], [], []), "", []
    reviewed = account_menu.reviewed if account_menu else set()
    missing_follow = None
    if account_blocked(runtime.SELECTED_ACCOUNT):
        runtime.SELECTED_ACCOUNT = None
    if runtime.RUN_ACTIVE and domain == "instagram.com":
        deferred = bool(account_menu and account_menu.deferred)
        pending = _resume_follow(recent, profiles, reviewed, defer_skip=starting or deferred)
        if pending and pending[1] is None and deferred:
            # Récupérer aussi les anciens profils avant d'abandonner un rappel en cours.
            await account_menu.find_more(profiles, all_profiles=True)
            if runtime.STOP_REQUESTED:
                return ([], [], []), "", []
            pending = _resume_follow(recent, profiles, reviewed, defer_skip=starting)
        if pending:
            msg, label = pending
            if label is not None:
                if account_menu:
                    account_menu.starting = False
                runtime.SELECTED_ACCOUNT = profiles[label]
                return ([], [], [msg]), label, list(previous_candidates)
            if not starting:
                runtime.SELECTED_ACCOUNT = None
                runtime.log.warning("Abonnement ignoré. Aucun compte connecté ne correspond au rappel.")
                if await _skip_task(msg, "follow") != "skip":
                    _discard_follow(msg.id)
                return ([], [], []), "", list(previous_candidates)
            missing_follow = msg
    restored = []
    backed = False
    if starting:
        offer = ([], "") if missing_follow is not None else await resume_tasks(recent, profiles, account_menu)
        if runtime.STOP_REQUESTED or runtime.GUARD.paused:
            return ([], [], []), "", []
        if offer:
            tasks, label = offer
            account_menu.starting = False
            if tasks:
                runtime.SELECTED_ACCOUNT = profiles[label]
                runtime.log.info("Reprise de la tâche en attente dans SMM.")
                return ([], [], tasks), label, list(previous_candidates)
            recent = await back_to_menu(client, entity, timeout, interval)
            backed = True
            if not recent:
                return ([], [], []), "", []
            if missing_follow is not None:
                _discard_follow(missing_follow.id)
            if label:
                exclude_labels = (*exclude_labels, label)
        restored = await resume_keyboard(recent, profiles, account_menu)
        if runtime.STOP_REQUESTED or runtime.GUARD.paused:
            return ([], [], []), "", []
        account_menu.starting = False
    # Un reçu tardif ne change pas le clavier actif du distributeur.
    incoming = [msg for msg in recent if not getattr(msg, "out", False)
                and not runtime._COMPLETION_RECEIPT_RE.match(comments.message_text(msg))]
    after_task = None
    if runtime.RUN_ACTIVE and runtime.LAST_TASK:
        queued_account = runtime.SELECTED_ACCOUNT
        if not queued_account and account_menu is not None:
            queued_account = profiles.get(_account_label_key(account_menu.last_chosen))
        if queued_account and not account_blocked(queued_account):
            after_task = runtime.LAST_TASK[1]
            queued = tasks_after(incoming, after_task)
            if queued:
                runtime.SELECTED_ACCOUNT = queued_account
                return ([], [], queued), "", []
    runtime.SELECTED_ACCOUNT = None
    while True:
        step1, step2 = [], []
        current_network = None
        latest_status = (distributor_account_status(comments.message_text(incoming[0]))
                         if runtime.RUN_ACTIVE and previous_candidates and incoming else None)
        if not incoming and account_menu and account_menu.awaiting_choice:
            latest_status = "review"
        if restored:
            step1, step2 = [], []
        elif starting and incoming and network_prompt(incoming[0]):
            step1 = [incoming[0]]
            step2 = await runtime.send_and_wait(client, entity, network.title(), timeout, interval)
            current_network = domain
        elif latest_status == "review":
            current_network = domain
        elif incoming and _is_account_prompt(incoming[0]):
            for msg in incoming:
                if not _is_account_prompt(msg):
                    if "choose social network" in comments.message_text(msg).casefold():
                        step1 = [msg]
                    break
                step2.append(msg)
            step2.reverse()
            current_network = next((d for msg in recent if getattr(msg, "out", False)
                                    and (d := _network_domain(comments.message_text(msg).strip()))), None)
            if current_network and current_network != domain:
                return (step1, step2, []), "", []
        else:
            if latest_status != "empty":
                step1 = await runtime.test_click(client, entity, timeout, interval, after_task)
                harvested = _harvested_tasks(step1, profiles, account_menu)
                if harvested:
                    tasks, label = harvested
                    runtime.SELECTED_ACCOUNT = profiles[_account_label_key(label)]
                    return (([], [], tasks), label, list(previous_candidates))
            if step1 and (_is_account_prompt(step1[-1]) or any(is_task_offer(msg) for msg in step1)):
                step1, step2 = [], step1
            elif step1 or latest_status == "empty":
                step2 = await runtime.send_and_wait(client, entity, network.title(), timeout, interval, after_task)
                current_network = domain

        harvested = _harvested_tasks(step2, profiles, account_menu)
        if harvested:
            tasks, label = harvested
            runtime.SELECTED_ACCOUNT = profiles[_account_label_key(label)]
            return ((step1, step2, tasks), label, list(previous_candidates))
        if not (runtime.RUN_ACTIVE and account_menu and any(is_task_offer(msg) for msg in step2)):
            break
        # SMM a envoyé une offre au lieu du menu. Ne jamais lui attribuer le prochain profil.
        if backed:
            raise ResumeUnavailable("SMM propose toujours une tâche sans profil confirmé après le retour au menu.")
        recent = await back_to_menu(client, entity, timeout, interval)
        if not recent:
            return ([], [], []), "", []
        backed = True
        starting = True
        after_task = None
        incoming = recent
        restored = await resume_keyboard(recent, profiles, account_menu)
        if runtime.STOP_REQUESTED or runtime.GUARD.paused:
            return ([], [], []), "", []
    await _process_flagged(step1 + step2)
    if runtime.GUARD.paused:
        return ([], [], []), "", []
    detected = _detected_distributor_accounts(step1, domain)
    buttons = next((labels for msg in reversed(step2) if (labels := _account_buttons(msg))), [])
    available = buttons or detected
    # Le clavier peut rester actif sans être joint au nouveau message.
    reuse = (latest_status == "review" or (latest_status == "empty" and not step2)
             or (not step1 and domain == current_network == "instagram.com"
                 and step2 and _is_account_prompt(step2[-1])))
    candidates = restored or _matching_accounts(available, profiles, domain, menu=account_menu,
                                                previous=previous_candidates if reuse else None)
    if available and not candidates and account_menu and await account_menu.find_more(profiles):
        candidates = _matching_accounts(available, profiles, domain, menu=account_menu)
    excluded = {_account_label_key(label) for label in exclude_labels}
    if runtime.RUN_ACTIVE and len(candidates) > 1:
        if not excluded:
            random.shuffle(candidates)
        else:
            # Le distributeur peut renvoyer son ordre initial à chaque sélection.
            order = {_account_label_key(label): i for i, label in enumerate(previous_candidates)}
            candidates.sort(key=lambda label: order.get(_account_label_key(label), len(order)))
    if latest_status == "review" and incoming:
        text = comments.message_text(incoming[0])
        reviewed.update(_account_label_key(label) for label in candidates
                        if distributor_account_status(text, label) == "review")
    candidates = [label for label in candidates if _account_label_key(label) not in reviewed]
    preferred = getattr(account_menu, "preferred", "")
    if preferred and runtime.RUN_PROGRESS and profiles.get(preferred) == runtime.RUN_PROGRESS.account:
        candidates.sort(key=lambda label: _account_label_key(label) != preferred)
        excluded.discard(preferred)
    account = next((label for label in candidates if _account_label_key(label) not in excluded), "")
    step3 = []
    if account and not runtime.STOP_REQUESTED:
        runtime.SELECTED_ACCOUNT = profiles[_account_label_key(account)]
        step3 = await runtime.send_and_wait(client, entity, account, timeout, interval)
    return (step1, step2, step3), account, candidates


async def test_navigation(client, entity, network: str, timeout: float = 20, interval: float = 2,
                          exclude_labels=()):
    """Navigation complète : Tasks -> réseau -> choix du compte -> étape suivante."""
    steps, _, _ = await runtime._navigate(client, entity, network, timeout, interval, exclude_labels)
    return steps
