"""Traitement des messages entrants du distributeur."""
from __future__ import annotations

import sqlite3

from .. import automation, comments
from .. import userbot as runtime
from ..messages import SMM_TASK_TYPES, distributor_account_status
from .accounts import (
    _account_buttons,
    _account_key_for,
    _account_label_key,
    _domain_for_url,
    _is_account_prompt,
    _matching_accounts,
    _network_domain,
)
from .delivery import _button_index, _require_access, _report_task_completed, _send_task_action, _skip_task
from .diagnostics import profile_name
from .guards import _process_flagged, account_blocked
from .parsing import extract_task_urls, guess_action, parse_reward
from .proofs import _back_after_proof, _requests_proof, _send_proof
from .storage import _discard_follow, _mark_validated, _pending_account, db_new_skip, db_new_task, interrupted_task
from .tasks import _comment_allowed, _count_executed_task, execute_and_validate


async def on_message(msg, account=None) -> runtime.TaskResult | None:
    before = runtime.RUN_DONE
    try:
        return await _handle_message(msg, account)
    except Exception as error:
        runtime.log.warning("Message ignoré (%s)", type(error).__name__)
        if runtime.RUN_DONE > before:
            return "next"  # Une notification peut échouer après la validation.
        if not runtime.RUN_ACTIVE or runtime.DRY_RUN or runtime.STOP_REQUESTED or getattr(msg, "out", False):
            return None
        if runtime.LAST_TASK and runtime.LAST_TASK[:2] == (runtime.DISTRIBUTOR_ID, getattr(msg, "id", None)):
            try:
                db_new_skip(msg.id, runtime.LAST_TASK[2], "")
            except sqlite3.Error as db_error:
                runtime.log.warning("Tâche ignorée non enregistrée (%s)", type(db_error).__name__)
            _discard_follow(msg.id)
            return await _skip_task(msg, "")
        return None


async def _handle_message(msg, account) -> runtime.TaskResult | None:
    _require_access()
    await _process_flagged([msg])
    if runtime.RESUME_TOKEN and not runtime.RUN_ACTIVE:
        return
    if (runtime.GUARD.paused or account_blocked(account or runtime.SELECTED_ACCOUNT)
            or (runtime.GUARD.resume_after and getattr(msg, "id", 0) <= runtime.GUARD.resume_after)):
        return
    text = comments.message_text(msg) or getattr(msg, "caption", None) or ""
    if getattr(msg, "out", False) or comments.standalone_text(msg) or runtime.flagged_account(text):
        return
    # Un reçu peut porter le clavier de la tâche précédente. Il ne confirme jamais une preuve.
    if runtime._COMPLETION_RECEIPT_RE.match(text):
        return
    # Une proposition peut arriver en direct dès le dernier « Completed ».
    if not runtime.RUN_ACTIVE and runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET:
        return
    if distributor_account_status(text) == "review":
        menu = runtime.RUN_MENU
        if menu and menu.last_chosen and distributor_account_status(text, menu.last_chosen) == "review":
            menu.report_status(runtime.SELECTED_ACCOUNT, "review", menu.last_chosen)
        return
    urls = extract_task_urls(msg)
    if runtime.DRY_RUN:
        for url in urls:
            action = guess_action(text, url)
            if action in SMM_TASK_TYPES and db_new_task(msg.id, url, action):
                await runtime.report_owner(
                    f"🧪 [dry-run] Tâche détectée (rien exécuté)\n{parse_reward(text)} {url}\n"
                    f"Action devinée : {action}")
        return
    for key, (_, expires, _, _) in list(runtime.PENDING_PROOF.items()):
        if runtime.time.monotonic() >= expires:
            del runtime.PENDING_PROOF[key]
    for key, pending in list(runtime.COMPLETE_PENDING.items()):
        if runtime.time.monotonic() >= pending.expires:
            del runtime.COMPLETE_PENDING[key]
    proof_saved = bool(runtime._PROOF_SAVED_RE.search(text))
    if not urls and not proof_saved and runtime._PROOF_WORDS.search(text):
        if runtime.PENDING_PROOF and _requests_proof(msg, text):
            sent = await _send_proof(msg)
            if sent is not True:
                return "failed"
            return
        if _requests_proof(msg, text) and not runtime.COMPLETE_PENDING:
            # Like déjà validé : le distributeur exige une capture qu'on n'a pas gardée.
            # Back le fait sortir de l'attente, sinon la tâche suivante reste bloquée.
            # COMPLETE_PENDING non vide = preuve Follow déjà envoyée, ce ❌ est un doublon.
            return await _back_after_proof(msg)
        return
    if not urls and runtime.COMPLETE_PENDING and runtime.CLIENT is not None and not _is_account_prompt(msg):
        index = _button_index(msg, runtime.COMPLETE_WORDS)
        if index is not None or proof_saved:
            reply = getattr(msg, "reply_to_msg_id", None)
            keys = [key for key in runtime.COMPLETE_PENDING if key[0] == runtime.DISTRIBUTOR_ID and key[1] < msg.id]
            if reply is None:
                key = runtime.LAST_TASK if keys == [runtime.LAST_TASK] else None
            else:
                key = next((k for k in keys if reply in (k[1], runtime.COMPLETE_PENDING[k].upload_id)), None)
            if key is not None:
                pending = runtime.COMPLETE_PENDING.pop(key)
                if runtime.RUN_MENU and _account_label_key(pending.username) in runtime.RUN_MENU.reviewed:
                    _discard_follow(key[1])
                    return
                try:
                    if index is not None:
                        await _send_task_action(msg.click, index)
                    else:
                        await _send_task_action(runtime.CLIENT.send_message, runtime.DISTRIBUTOR_ID, "✅Completed")
                except Exception as error:
                    runtime.log.warning("Confirmation Follow non envoyée (%s)", type(error).__name__)
                    await runtime.report_owner(f"⚠️ Capture envoyée. Impossible de confirmer la réception de la validation finale.\n{key[2]}")
                    return "failed"
                current_run = pending.run is not None and pending.run is runtime.AUTOMATION_TASK
                _mark_validated(key, "follow", pending.username if current_run else None)
                if current_run:
                    _count_executed_task("follow", pending.username)
                pending.confirmed = True
                pending.cleanup()
                await _report_task_completed("follow")
                return
    if runtime.STOP_REQUESTED:
        return  # preuve/Complet ci-dessus : fin d'une tâche déjà exécutée, toujours traités
    if not urls and runtime.AUTO_NAVIGATE and not runtime.RUN_ACTIVE and runtime.CLIENT is not None:
        if "choose social network" in text.casefold():
            await _send_task_action(runtime.CLIENT.send_message, runtime.DISTRIBUTOR_ID, runtime.NETWORK.title())
            runtime.log.info("Navigation auto : réseau %s choisi", runtime.NETWORK)
            return
        if _is_account_prompt(msg) and "from the list" not in text.casefold():
            labels = _account_buttons(msg)
            domain = _network_domain()
            if labels:
                async with runtime.TASK_LOCK:
                    profiles = await runtime._rotation_profiles(domain)
                accounts = _matching_accounts(labels, profiles, domain)
                if len(accounts) == 1 and not (runtime.RUN_ACTIVE or runtime.STOP_REQUESTED):
                    label = accounts[0]
                    runtime.SELECTED_ACCOUNT = profiles[_account_label_key(label)]
                    await _send_task_action(runtime.CLIENT.send_message, runtime.DISTRIBUTOR_ID, label)
                    runtime.log.info("Navigation auto : compte choisi")
                    return
    if urls:
        if runtime.RUN_ACTIVE and account is None and runtime.SELECTED_ACCOUNT is None:
            return  # le compte du nouvel enchaînement n’a pas encore été sélectionné
        # Telethon traite les messages en parallèle ; seules les tâches utilisent le navigateur.
        if runtime.LAST_TASK is None or msg.id > runtime.LAST_TASK[1]:
            runtime.LAST_TASK = (runtime.DISTRIBUTOR_ID, msg.id, urls[-1])
        async with runtime.TASK_LOCK:
            _require_access()
            if runtime.STOP_REQUESTED or (runtime.RUN_ACTIVE and runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET):
                return
            for url in urls:
                action = guess_action(text, url)
                if action == "comment" and not runtime.RUN_ACTIVE:
                    return
                if action not in SMM_TASK_TYPES or (runtime.RUN_ACTIVE and len(urls) != 1):
                    if not db_new_skip(msg.id, url, action):
                        return
                    if len(urls) != 1:
                        runtime.log.warning("Tâche ignorée car plusieurs liens sont possibles.")
                    return await _skip_task(msg, action)
                domain = _domain_for_url(url)
                selected = account or _account_key_for(domain)
                if domain == "instagram.com" and (not selected or account_blocked(selected)):
                    continue
                reserved = not db_new_task(msg.id, url, action, record=False)
                verify_only = reserved and interrupted_task(msg.id, url, action, selected)
                verify_follow = reserved and not verify_only
                if verify_follow:
                    key = (runtime.DISTRIBUTOR_ID, msg.id, url)
                    if (not runtime.RUN_ACTIVE or action != "follow" or not selected or key != runtime.LAST_TASK
                            or key in runtime.PENDING_PROOF or key in runtime.COMPLETE_PENDING or _pending_account(key) != selected):
                        continue
                elif runtime.RUN_ACTIVE and runtime.RUN_DIAGNOSTICS and runtime.RUN_DIAGNOSTICS.paused(profile_name(selected), action):
                    if db_new_skip(msg.id, "", action):
                        return await _skip_task(msg, action)
                    return
                await automation.wait_between_tasks(runtime.LAST_FINISHED, runtime.CFG)
                _require_access()
                if runtime.STOP_REQUESTED:
                    return
                if runtime.GUARD.paused or account_blocked(selected):
                    return
                comment_text, validation_message, text_message = None, msg, msg
                if action == "comment":
                    if comments.post_id(url) and not getattr(msg, "fwd_from", None):
                        comment_text, text_message = await comments.read_task_text(
                            runtime.CLIENT, runtime.DISTRIBUTOR_ENTITY or runtime.DISTRIBUTOR_ID, msg, allowed=_comment_allowed)
                    if not _comment_allowed():
                        return
                    if not comment_text:
                        runtime.log.warning("Commentaire ignoré car le texte ou la publication est ambigu.")
                        if verify_only:
                            runtime.RUN_PROGRESS.finish_attempt(msg.id)
                            return await _skip_task(msg, action)
                        if db_new_skip(msg.id, url, action):
                            return await _skip_task(msg, action)
                        return
                    if _button_index(msg, runtime.VALIDATE_WORDS) is None:
                        validation_message = text_message
                if reserved or db_new_task(msg.id, url, action, account=selected if runtime.RUN_ACTIVE else None):
                    result = await execute_and_validate(
                        validation_message, url, action, single=len(urls) == 1,
                        account=selected, comment_text=comment_text, verify_follow=verify_follow, task_id=msg.id,
                        verify_only=verify_only)
                    if runtime.RUN_PROGRESS:
                        runtime.RUN_PROGRESS.finish_attempt(msg.id)
                    runtime.LAST_FINISHED = runtime.time.monotonic()
                    if runtime.GUARD.paused or account_blocked(selected):
                        _discard_follow(msg.id)
                        return "failed"
                    if result == "skip" or (result == "failed" and runtime.RUN_ACTIVE):
                        return await _skip_task(msg, action, text_message)
                    if len(urls) == 1:
                        return result
