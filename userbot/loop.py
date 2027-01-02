"""Boucle d’automatisation et reprise après une erreur de tâche."""
from __future__ import annotations

import asyncio
import random

from .. import automation, comments
from .. import userbot as runtime
from ..messages import automation_summary, distributor_account_status, summary_parts
from . import checkpoint
from .accounts import (
    _NO_AVAILABLE_ACCOUNT,
    AccountMenu,
    _account_label_key,
    _is_account_prompt,
    _network_domain,
    _retry_profiles,
)
from .delivery import AccessPaused, _note_flood_wait, _require_access, _skip_task
from .diagnostics import RunDiagnostics
from .guards import _process_flagged, account_blocked
from .history import guarded_history, live_replies
from .parsing import extract_task_urls
from .resume import ResumeUnavailable
from .storage import _discard_follow


async def _task_replies(entity, after: int, before_proof: int | None,
                        account_menu: AccountMenu | None = None, pending=()) -> list | None:
    """Attendre les propositions du compte. Seule la navigation peut relancer Tasks."""
    deadline = runtime.time.monotonic() + (120 if before_proof is not None else 20)
    tasks = []
    no_tasks = False
    chosen = account_menu.last_chosen if account_menu else ""
    live = live_replies(runtime.CLIENT)
    while not runtime.STOP_REQUESTED and (not runtime.RUN_TARGET or runtime.RUN_DONE < runtime.RUN_TARGET) \
            and runtime.time.monotonic() < deadline:
        # Le reste du lot est déjà en ordre chronologique et peut sortir de l’historique.
        if pending:
            messages, pending = pending, ()
        else:
            wait = min(runtime.POLL_INTERVAL, deadline - runtime.time.monotonic())
            messages = reversed(await guarded_history(runtime.CLIENT, entity, 12, live_after=after, wait=wait))
        if runtime.GUARD.paused or account_blocked(runtime.SELECTED_ACCOUNT):
            return []
        proof_failed = False
        # Une proposition peut suivre immédiatement l’avis « aucune tâche ».
        empty_before_poll = no_tasks
        for msg in messages:
            if getattr(msg, "out", False) or msg.id <= after:
                continue
            after = msg.id
            if extract_task_urls(msg):
                tasks.append(msg)
            else:
                status = distributor_account_status(comments.message_text(msg), chosen)
                if status == "review" and account_menu and chosen:
                    account_menu.report_status(runtime.SELECTED_ACCOUNT, status, chosen)
                    return []
                no_tasks = no_tasks or bool(status)
                if await runtime.on_message(msg) == "failed":
                    proof_failed = True
        if before_proof is not None and proof_failed:
            return tasks
        if (tasks or empty_before_poll or (before_proof is not None and no_tasks)) and \
                (before_proof is None or runtime.RUN_DONE > before_proof):
            return tasks
        if not live and (not runtime.RUN_TARGET or runtime.RUN_DONE < runtime.RUN_TARGET):
            await runtime._sleep_poll(runtime.POLL_INTERVAL)
    return tasks or None


async def _next_replies(entity, message_id: int, before_proof: int | None, account_menu: AccountMenu,
                        pending=()) -> list:
    try:
        return await runtime._task_replies(entity, message_id, before_proof, account_menu, pending) or []
    except Exception as error:
        runtime.log.warning("Réponse du service de tâches indisponible (%s). Reprise au menu.", type(error).__name__)
        return []


async def _back_at_limit(entity) -> None:
    """Quitter la tâche proposée sans la réserver ni envoyer Skip."""
    from telethon.errors import FloodWaitError, RPCError

    try:
        await runtime.send_and_wait(runtime.CLIENT, entity, "🔙Back", 20, 1)
    except FloodWaitError as error:
        _note_flood_wait(error.seconds)
        await runtime._wait_while_running(max(1, error.seconds))
    except (OSError, asyncio.TimeoutError, RPCError, RuntimeError, ValueError) as error:
        runtime.log.warning("Retour au menu après la limite non confirmé (%s).", type(error).__name__)


async def _run_steps(steps, entity, account_target: int, account_menu: AccountMenu) -> list:
    """Conserver le compte pour les réponses directes, sinon reprendre au menu."""
    for index, step in enumerate(steps or ()):
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            break
        before = runtime.RUN_DONE
        if extract_task_urls(step):
            # Une coupure a pu interrompre Back juste après la dernière validation du profil.
            if 0 < account_target <= before:
                await _back_at_limit(entity)
                return []
            account_menu.announce()
        result = await runtime.on_message(step, account=runtime.SELECTED_ACCOUNT)
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            break
        if runtime.GUARD.paused or account_blocked(runtime.SELECTED_ACCOUNT):
            return []
        if result is None:
            continue
        if result == "failed":
            _discard_follow(step.id)
            continue
        replies = await _next_replies(entity, step.id, before if result == "proof" else None,
                                      account_menu, steps[index + 1:])
        if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
            return []
        if account_menu.awaiting_choice:
            if result == "proof":
                _discard_follow(step.id)
            return []
        if (runtime.GUARD.paused or step.id <= runtime.GUARD.resume_after
                or account_blocked(runtime.SELECTED_ACCOUNT)):
            return []
        if 0 < account_target <= runtime.RUN_DONE:
            if replies:
                await _back_at_limit(entity)
            return []
        if result == "proof" and runtime.RUN_DONE == before:
            runtime.log.warning("Abonnement non confirmé. Tâche ignorée.")
            if not replies and await _skip_task(step, "follow") == "skip":
                return await _next_replies(entity, step.id, None, account_menu)
            _discard_follow(step.id)
        return replies
    return []


async def _next_round(reason: str, tried: set[str], profiles: dict[str, str],
                      retry: list[tuple[int, dict]]) -> None:
    delay = random.randint(20, 60)
    runtime.log.info("%s Pause de %d s avant le prochain passage.", reason, delay)
    await runtime._wait_while_running(delay)
    tried.clear()
    if runtime.RUN_PROGRESS:
        runtime.RUN_PROGRESS.select("", "", 0, tried)
    if retry and runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED and runtime.CLIENT is not None:
        async with runtime.TASK_LOCK:
            _require_access()
            await _retry_profiles(profiles, retry)
            runtime.RUN_BROWSER.set_profiles(profiles)


async def _wait_for_reconnection() -> bool:
    """Le moniteur renouvelle l'accès. La série et ses compteurs restent en mémoire."""
    access = runtime.ACCESS
    runtime.log.warning("Connexion interrompue. Automatisation en pause.")
    while runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED:
        if access is None or runtime.ACCESS is not access or access.revoked.is_set() or runtime.SHUTDOWN_TASK is not None:
            raise asyncio.CancelledError
        if access.active and not access.waiting_control:
            runtime.log.info("Connexion rétablie. Reprise de l’automatisation.")
            return True
        await runtime._sleep_poll(0.25)
    return False


async def _automation_loop(controller: int, start_sent: asyncio.Event | None = None) -> None:
    """Boucle précise : RUN_TARGET tâches exactement, ou sans limite si RUN_TARGET vaut 0."""
    from telethon.errors import FloodWaitError

    progress = runtime.RUN_PROGRESS
    if not progress:
        runtime.RUN_BY_ACCOUNT.clear()
        runtime.LIKE_STREAK.update(account=None, count=0)
    tried = set(progress.tried) if progress else set()
    started = runtime.time.monotonic()
    navigating = False
    continuation = []
    last_candidates = []
    reason = "Aucune nouvelle tâche reçue chez le distributeur."
    cancelled = False
    try:
        entity = runtime.DISTRIBUTOR_ENTITY or runtime.DISTRIBUTOR_ID
        if runtime.CLIENT is None or entity is None:
            return
        account_menu = AccountMenu()
        if runtime.LIVE_REPLIES:
            runtime.LIVE_REPLIES.clear()
        runtime.RUN_MENU = account_menu
        runtime.RUN_DIAGNOSTICS = RunDiagnostics()
        retry = account_menu.retry
        domain = _network_domain()
        limit = runtime.CFG.get("instagram_tasks_per_account", 0) if domain == "instagram.com" else 0
        account_target = 0
        if progress:
            limit = progress.limit
            account_target = progress.through
            if progress.label and (not limit or runtime.RUN_DONE < account_target):
                account_menu.preferred = progress.label
        async with runtime.TASK_LOCK:
            profiles = await runtime._rotation_profiles(domain, retry=retry, menu=account_menu)
        runtime.RUN_BROWSER = automation.TaskBrowser(profiles)
        runtime.BLOCKED_ACCOUNTS.clear()
        while account_menu.preferred and account_menu.preferred not in profiles and account_menu.deferred:
            if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
                break
            await account_menu.find_more(profiles)
        while runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED and (not runtime.RUN_TARGET or runtime.RUN_DONE < runtime.RUN_TARGET):
            try:
                _require_access()
                if runtime.BLOCKED_ACCOUNTS:
                    for label, key in list(profiles.items()):
                        if key in runtime.BLOCKED_ACCOUNTS:
                            del profiles[label]
                    runtime.RUN_BROWSER.set_profiles(profiles)
                    runtime.BLOCKED_ACCOUNTS.clear()
                if not runtime.GUARD.paused and profiles.keys() <= runtime.FLAGGED_ACCOUNTS:
                    await account_menu.find_more(profiles)
                    if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
                        break
                if domain == "instagram.com" and not profiles and not account_menu.deferred:
                    if not retry:
                        reason = _NO_AVAILABLE_ACCOUNT
                        break
                    await _next_round("Détection des comptes en attente.", tried, profiles, retry)
                    continue
                if runtime.GUARD.paused or (profiles and profiles.keys() <= runtime.FLAGGED_ACCOUNTS):
                    continuation = []
                    runtime.SELECTED_ACCOUNT = None
                    tried.clear()
                    await runtime._sleep_poll(max(3.0, runtime.POLL_INTERVAL))
                    if runtime.STOP_REQUESTED or not runtime.RUN_ACTIVE:
                        break
                    try:
                        await guarded_history(runtime.CLIENT, runtime.DISTRIBUTOR_ENTITY or runtime.DISTRIBUTOR_ID, 12)
                    except Exception as error:
                        runtime.log.warning("Vérification différée (%s)", type(error).__name__)
                    continue
                if not navigating:
                    runtime.log.info("Navigation SMM après %.1f s.", runtime.time.monotonic() - started)
                    navigating = True
                if continuation:
                    prompts, steps, chosen, candidates = [], continuation, "", []
                    continuation = []
                else:
                    try:
                        (_, prompts, steps), chosen, candidates = await runtime._navigate(
                            runtime.CLIENT, entity, runtime.NETWORK, 20, 1, tried, profiles=profiles,
                            previous_candidates=last_candidates, account_menu=account_menu)
                    except ResumeUnavailable as error:
                        _require_access()
                        reason = str(error)
                        break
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
                    if runtime.RUN_DONE or last_candidates or retry or profiles.keys() & runtime.FLAGGED_ACCOUNTS:
                        await _next_round("Aucun compte disponible pour le moment.", tried, profiles, retry)
                        continue
                    reason = _NO_AVAILABLE_ACCOUNT
                    break
                if started is not None and any(extract_task_urls(msg) for msg in steps):
                    runtime.log.info("Première tâche SMM reçue après %.1f s.", runtime.time.monotonic() - started)
                    started = None
                if chosen:
                    account_menu.preferred = ""
                    if not tried:
                        account_menu.announced = ""
                    deja = _account_label_key(chosen) in tried
                    account_menu.last_chosen, last_candidates = chosen, candidates
                    tried.add(_account_label_key(chosen))
                    # Un passage par compte et par tour, y compris les tâches reçues sans repasser par le menu.
                    if limit and not deja:
                        account_target = runtime.RUN_DONE + limit
                    elif not limit:
                        account_target = 0
                    if runtime.RUN_PROGRESS:
                        label = _account_label_key(chosen)
                        key = profiles.get(label)
                        if not key or (deja and (label, key) != (progress.label, progress.account)):
                            runtime.SELECTED_ACCOUNT = None
                            await _back_at_limit(entity)
                            continue
                        progress.select(label, key, account_target, tried)
                    unavailable = next((status for msg in steps
                                        if (status := distributor_account_status(comments.message_text(msg), chosen))), None)
                    if unavailable:
                        key = profiles.get(_account_label_key(chosen))
                        account_menu.report_status(key, unavailable, chosen)
                        if unavailable == "flagged":
                            await _process_flagged(steps)
                        steps = []
                continuation = await _run_steps(steps, entity, account_target, account_menu)
                if not chosen and steps and not continuation:
                    chosen = account_menu.last_chosen
                if runtime.GUARD.paused or (account_blocked(runtime.SELECTED_ACCOUNT) and not account_menu.awaiting_choice):
                    continuation = []
                    runtime.SELECTED_ACCOUNT = None
                    continue
                if runtime.STOP_REQUESTED or (runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET):
                    break
                if continuation:
                    continue
                if 0 < account_target <= runtime.RUN_DONE:
                    # Une proposition laissée par Back reste visible dans l’historique.
                    account_menu.last_chosen = ""
                runtime.SELECTED_ACCOUNT = None
                candidates = candidates or last_candidates
                labels = {_account_label_key(label) for label in candidates}
                if labels and labels <= tried | account_menu.reviewed:
                    if await account_menu.find_more(profiles):
                        continue
                    if labels <= account_menu.reviewed and not retry and not (profiles.keys() & runtime.FLAGGED_ACCOUNTS):
                        reason = _NO_AVAILABLE_ACCOUNT
                        break
                    await _next_round("Tour terminé.", tried, profiles, retry)
                elif not chosen:
                    await runtime._sleep_poll(max(1.0, runtime.POLL_INTERVAL))
            except AccessPaused:
                if not await _wait_for_reconnection():
                    break
                # Repartir de la conversation, jamais d'un clic ou d'une offre gardée avant la coupure.
                continuation = []
                if runtime.LIVE_REPLIES:
                    runtime.LIVE_REPLIES.clear()
                runtime.SELECTED_ACCOUNT = None
                account_menu.last_chosen = ""
                account_menu.starting = True
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        stopped = runtime.STOP_REQUESTED
        runtime.RUN_MENU = None
        runtime.RUN_DIAGNOSTICS = None
        if runtime.RUN_PROGRESS:
            if not cancelled and (stopped or runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET):
                checkpoint.clear()
            runtime.RUN_PROGRESS = None
        if runtime.LIVE_REPLIES:
            runtime.LIVE_REPLIES.clear()
        if runtime.RUN_BROWSER is not None:
            await runtime.RUN_BROWSER.close()
            runtime.RUN_BROWSER = None
        runtime.RUN_ACTIVE = False
        runtime.SELECTED_ACCOUNT = None
        if runtime.CLIENT is not None and not cancelled:
            # La navigation peut démarrer immédiatement. Seul le bilan doit attendre l’annonce de départ.
            if start_sent is not None:
                await start_sent.wait()
            await runtime._send_state_sync(controller)
        if not cancelled:
            if runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET:
                reason = "Objectif atteint."
            elif stopped or runtime.STOP_REQUESTED:
                reason = "Arrêt demandé."
            runtime.log.info("Automatisation terminée : %s", reason)
            final = automation_summary(runtime.RUN_COUNTS, runtime.RUN_TARGET, reason, runtime.RUN_BY_ACCOUNT)
            if runtime.CLIENT is not None:
                try:
                    for part in summary_parts(final):
                        await runtime._send_controller_notice(runtime.CLIENT, controller, part)
                except Exception as error:
                    runtime.log.warning("Bilan d'automatisation non envoyé (%s)", type(error).__name__)
        # Libérer seulement après les await : sinon un « start » pendant le bilan
        # lancerait une seconde boucle alors que celle-ci n’est pas terminée.
        runtime.AUTOMATION_TASK = None
