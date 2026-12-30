"""Boucle d’automatisation et reprise après une erreur de tâche."""
from __future__ import annotations

import asyncio
import random

from .. import automation, comments
from .. import userbot as runtime
from ..messages import automation_summary, distributor_account_status
from .accounts import (
    _NO_AVAILABLE_ACCOUNT,
    _account_label_key,
    _is_account_prompt,
    _network_domain,
    _process_flagged,
)
from .delivery import _note_flood_wait, _require_access, _skip_task
from .parsing import extract_task_urls
from .storage import _discard_follow


async def _task_replies(entity, after: int, before_proof: int | None) -> list | None:
    """Attend la tâche suivante ou l’annonce de fin, sans renvoyer le menu Tasks."""
    deadline = runtime.time.monotonic() + (120 if before_proof is not None else 20)
    tasks = []
    no_tasks = False
    while not runtime.STOP_REQUESTED and (not runtime.RUN_TARGET or runtime.RUN_DONE < runtime.RUN_TARGET) \
            and runtime.time.monotonic() < deadline:
        recent = await runtime._history_messages(runtime.CLIENT, entity, 12)
        proof_failed = False
        for msg in reversed(recent):
            if getattr(msg, "out", False) or msg.id <= after:
                continue
            after = msg.id
            if extract_task_urls(msg):
                tasks.append(msg)
            else:
                no_tasks = no_tasks or bool(distributor_account_status(comments.message_text(msg)))
                if await runtime.on_message(msg) == "failed":
                    proof_failed = True
        if before_proof is not None and proof_failed:
            return tasks
        if (tasks or no_tasks) and (before_proof is None or runtime.RUN_DONE > before_proof):
            return tasks
        if not runtime.RUN_TARGET or runtime.RUN_DONE < runtime.RUN_TARGET:
            await runtime._sleep_poll(runtime.POLL_INTERVAL)
    return tasks or None


async def _next_replies(entity, message_id: int, before_proof: int | None) -> list:
    try:
        return await runtime._task_replies(entity, message_id, before_proof) or []
    except Exception as error:
        runtime.log.warning("Réponse de SMM Kingdom indisponible (%s). Reprise au menu.", type(error).__name__)
        return []


async def _run_steps(steps, entity) -> list:
    """Conserver le compte pour les réponses directes, sinon reprendre au menu."""
    for step in steps or ():
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            break
        before = runtime.RUN_DONE
        result = await runtime.on_message(step, account=runtime.SELECTED_ACCOUNT)
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            break
        if result is None:
            continue
        if result == "failed":
            _discard_follow(step.id)
            continue
        replies = await _next_replies(entity, step.id, before if result == "proof" else None)
        if result == "proof" and runtime.RUN_DONE == before and runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED:
            runtime.log.warning("Abonnement non confirmé. Tâche ignorée.")
            if not replies and await _skip_task(step, "follow") == "skip":
                return await _next_replies(entity, step.id, None)
            _discard_follow(step.id)
        return replies
    return []


async def _automation_loop(controller: int) -> None:
    """Boucle précise : RUN_TARGET tâches exactement, ou sans limite si RUN_TARGET vaut 0."""
    from telethon.errors import FloodWaitError

    tried: set[str] = set()
    continuation = []
    last_account, last_candidates = "", []
    reason = "Aucune nouvelle tâche reçue chez le distributeur."
    cancelled = False
    try:
        entity = runtime.DISTRIBUTOR_ENTITY or runtime.DISTRIBUTOR_ID
        if runtime.CLIENT is None or entity is None:
            return
        domain = _network_domain()
        async with runtime.TASK_LOCK:
            profiles = await runtime._rotation_profiles(domain)
        if domain == "instagram.com" and not profiles:
            reason = _NO_AVAILABLE_ACCOUNT
            return
        runtime.RUN_BROWSER = automation.TaskBrowser(profiles)
        runtime.FLAGGED_ACCOUNTS.clear()
        runtime.AUTO_FIX_SENT.clear()
        while runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED and (not runtime.RUN_TARGET or runtime.RUN_DONE < runtime.RUN_TARGET):
            _require_access()
            if continuation:
                prompts, steps, chosen, candidates = [], continuation, "", []
                continuation = []
            else:
                try:
                    (_, prompts, steps), chosen, candidates = await runtime._navigate(
                        runtime.CLIENT, entity, runtime.NETWORK, 20, 1, tried, profiles=profiles, previous_candidates=last_candidates)
                except FloodWaitError as error:
                    runtime.SELECTED_ACCOUNT = None
                    _note_flood_wait(error.seconds)
                    runtime.log.info("Telegram demande une attente de %s s.", error.seconds)
                    await runtime._wait_while_running(max(1, error.seconds))
                    continue
                except Exception as error:
                    runtime.SELECTED_ACCOUNT = None
                    runtime.log.warning("Demande de tâche suivante impossible (%s)", type(error).__name__)
                    await runtime._wait_while_running(2)
                    continue
            if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
                break
            if domain == "instagram.com" and not candidates and any(_is_account_prompt(msg) for msg in prompts):
                if runtime.RUN_DONE or last_candidates:
                    delay = random.randint(20, 60)
                    runtime.log.info("Aucun compte disponible pour le moment. Pause de %d s avant le prochain passage.", delay)
                    await runtime._wait_while_running(delay)
                    tried.clear()
                    runtime.FLAGGED_ACCOUNTS.clear()
                    continue
                reason = _NO_AVAILABLE_ACCOUNT
                break
            if chosen:
                last_account, last_candidates = chosen, candidates
                tried.add(_account_label_key(chosen))
                unavailable = next((status for msg in steps
                                    if (status := distributor_account_status(comments.message_text(msg), chosen))), None)
                if unavailable:
                    if unavailable == "review":
                        runtime.log.info("Compte en vérification chez SMM Kingdom. Passage au compte suivant.")
                    elif unavailable == "flagged":
                        await _process_flagged(steps)
                    steps = []
            continuation = await _run_steps(steps, entity)
            if not chosen and steps and not continuation:
                chosen = last_account
            if runtime.STOP_REQUESTED or (runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET):
                break
            if continuation:
                continue
            runtime.SELECTED_ACCOUNT = None
            candidates = candidates or last_candidates
            if candidates and all(_account_label_key(label) in tried for label in candidates):
                delay = random.randint(20, 60)
                runtime.log.info("Tour terminé. Pause de %d s avant le prochain passage.", delay)
                await runtime._wait_while_running(delay)
                tried.clear()
            elif not chosen:
                await runtime._sleep_poll(max(1.0, runtime.POLL_INTERVAL))
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        stopped = runtime.STOP_REQUESTED
        if runtime.RUN_BROWSER is not None:
            await runtime.RUN_BROWSER.close()
            runtime.RUN_BROWSER = None
        runtime.RUN_ACTIVE = False
        runtime.SELECTED_ACCOUNT = None
        if runtime.CLIENT is not None and not cancelled:
            # Le bot construit le clavier du bilan avec le dernier état reçu.
            await runtime._send_state_sync(controller)
        if not cancelled:
            if runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET:
                reason = "Objectif atteint."
            elif stopped or runtime.STOP_REQUESTED:
                reason = "Arrêt demandé."
            runtime.log.info("Automatisation terminée : %s", reason)
            final = automation_summary(runtime.RUN_COUNTS, runtime.RUN_TARGET, reason)
            if runtime.CLIENT is not None:
                try:
                    await runtime._send_controller_notice(runtime.CLIENT, controller, final)
                except Exception as error:
                    runtime.log.warning("Bilan d'automatisation non envoyé (%s)", type(error).__name__)
        # Libérer seulement après les await : sinon un « start » pendant le bilan
        # lancerait une seconde boucle alors que celle-ci n’est pas terminée.
        runtime.AUTOMATION_TASK = None
