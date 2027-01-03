"""Exécution et validation des tâches reçues."""
from __future__ import annotations

import asyncio
import random

from .. import automation, comments
from .. import userbot as runtime
from ..messages import SMM_TASK_TYPES
from .accounts import pause_instagram
from .checkpoint import prepare_like_streak
from .diagnostics import error_kind, profile_name
from .guards import account_blocked, check_task_allowed, notify_owner
from .delivery import _button_index, _report_task_completed, _require_access, _send_task_action
from .proofs import _send_proof
from .storage import _mark_validated


def _check_access() -> None:
    _require_access()
    check_task_allowed()
    if runtime.STOP_REQUESTED:
        raise RuntimeError("Arrêt demandé avant l’action Instagram.")


async def execute_task(task: dict) -> None:
    _require_access()
    task["check_access"] = _check_access
    browser = runtime.RUN_BROWSER
    for attempt in range(3):
        try:
            await automation.execute_task(task, cfg=runtime.CFG, base=runtime.BASE, screenshots=runtime.BASE / "screenshots",
                                          comment_db=runtime.DB_PATH, browser=browser)
            if (task["instruction"] == "comment" and task.get("failure_kind") == "uncertain"
                    and task.get("action_started") and not task.get("verify_only")
                    and not task.get("target_unavailable") and browser and attempt < 2 and _comment_allowed()):
                # La publication a pu aboutir malgré le délai. Relire une seule fois, sans renvoyer le texte.
                task["verify_only"] = True
                task["visit_warning"] = "Le commentaire a été confirmé à la deuxième lecture, sans nouvel envoi."
                task.pop("skip_reason", None)
                task.pop("failure_kind", None)
                continue
            return
        except automation.InstagramSessionChallenge:
            raise
        except Exception as error:
            if (task.get("action_confirmed") or task.get("target_unavailable")
                    or attempt == 2 or not browser or not runtime.RUN_ACTIVE or runtime.DRY_RUN
                    or not _browser_lost(error, browser) or (task.get("scenario") or {}).get("steps")):
                raise
            # Un crash pendant un clic peut survenir après sa prise en compte.
            if task.get("action_started"):
                if task["instruction"] == "follow":
                    task["verify_follow"] = True
                elif task["instruction"] == "comment" or (
                        task["instruction"] == "like" and not task.get("visit_only_like")):
                    task["verify_only"] = True
                else:
                    raise
            _check_access()
            await browser.close()
            await runtime._wait_while_running(attempt + 1)
            _check_access()
            if not runtime.RUN_ACTIVE or account_blocked(task.get("account")) or browser is not runtime.RUN_BROWSER:
                raise
            task["reopened"] = True
            for key in ("screenshot", "skip_reason", "failure_kind", "comment_confirmed", "verified", "requested"):
                task.pop(key, None)
            runtime.log.info("Chromium interrompu. Réouverture %d/2 avec vérification du profil.", attempt + 1)


def _browser_lost(error: Exception, browser) -> bool:
    if getattr(browser, "crashed", False) is True:
        return True
    for cause in (error, error.__cause__, error.__context__):
        if cause is None:
            continue
        detail = str(cause).casefold()
        if type(cause).__name__ == "TargetClosedError" or any(
                msg in detail for msg in ("page crashed", "target page, context or browser has been closed",
                                          "browser has been closed", "browser disconnected")):
            return True
    return False


def _comment_allowed() -> bool:
    _require_access()
    return (runtime.RUN_ACTIVE and not (runtime.DRY_RUN or runtime.STOP_REQUESTED or runtime.GUARD.paused)
            and not account_blocked(runtime.SELECTED_ACCOUNT))


async def execute_and_validate(msg, url: str, action: str, *, single: bool, account=None,
                               comment_text: str | None = None, verify_follow: bool = False,
                               task_id: int | None = None, verify_only: bool = False) -> runtime.TaskResult:
    """Termine l’action dans le navigateur avant d’envoyer sa validation au distributeur."""
    _require_access()
    if runtime.DRY_RUN:
        raise RuntimeError("Exécution bloquée en lecture seule.")
    if runtime.GUARD.paused or account_blocked(account):
        return "failed"
    if action not in SMM_TASK_TYPES:
        return "skip"  # aucune tâche « visite » : seuls Like, Follow, Commentaire et Story existent
    follow = action == "follow"
    task = automation.make_task(url, action, cfg=runtime.CFG, account=account)
    username = profile_name(account)
    diagnostics = runtime.RUN_DIAGNOSTICS if runtime.RUN_ACTIVE and username else None

    async def notify(text: str, photo: str | None = None) -> None:
        if not follow and not (runtime.CFG.get("_report_token") and runtime.CFG.get("_report_chat_id")):
            await notify_owner(text)
        else:
            await runtime.report_owner(text, photo=photo)

    async def diagnose(kind: str | None) -> bool:
        if not diagnostics or not kind or runtime.STOP_REQUESTED:
            return False
        await diagnostics.report(username, action, kind, automation.action_label(task))
        return True

    if action == "comment":
        if not single or not comment_text or not _comment_allowed():
            return "failed"
        task.update(comment_text=comment_text, comment_allowed=_comment_allowed)
    if runtime.RUN_PROGRESS:
        streak = runtime.RUN_PROGRESS.like_streak
    else:
        streak = runtime.LIKE_STREAK
        prepare_like_streak(streak, action, account)
    if action == "like":
        # Une vérification réussie à la reprise confirme un Like réel, sans le rejouer.
        like_candidate = 1 if verify_only else streak["count"] + 1
        # Aléatoire : environ une visite seule sur deux, sans alternance fixe.
        task["visit_only_like"] = not verify_only and random.random() < 0.5
    task["verify_follow"] = verify_follow
    if verify_follow and runtime.RUN_PROGRESS:
        task["check_identity"] = True
    if verify_only:
        task["verify_only"] = True
    timeout = automation.task_timeout(runtime.CFG)
    try:
        await asyncio.wait_for(runtime.execute_task(task), timeout=timeout)
    except automation.InstagramSessionChallenge as error:
        profile = automation.login_profile_for(url, runtime.CFG, account=account)
        if profile is not None:
            await pause_instagram(profile, error)
        else:
            await runtime.report_owner("🔐 Vérification Instagram requise. Aucun profil identifié.")
        return "failed"
    except Exception as error:
        runtime.log.warning("Visite interrompue (%s)", type(error).__name__)
        if task.get("action_confirmed"):
            task["visit_warning"] = "Le navigateur a été interrompu après confirmation de l’action."
        elif not task.get("skip_reason"):
            task["skip_reason"] = automation.failure_reason(error)
            task["failure_kind"] = error_kind(error)

    _require_access()
    if (runtime.STOP_REQUESTED or runtime.GUARD.paused or account_blocked(account)
            or (runtime.GUARD.resume_after and msg.id <= runtime.GUARD.resume_after)):
        return "failed"
    shot = task.get("screenshot")
    reason = task.get("skip_reason")
    kind = task.get("failure_kind")
    if not reason:
        if task.get("verify_only") and not task.get("verified"):
            reason, kind = "Résultat non confirmé après l’interruption.", "uncertain"
        elif action == "comment" and not task.get("comment_confirmed"):
            reason, kind = "Commentaire non confirmé sur la publication.", "uncertain"
    if reason:
        if not await diagnose(kind):
            await notify(f"⚠️ Tâche ignorée · {automation.action_label(task)}\n{url}\n{reason}", photo=shot)
        return "skip"
    if task.get("visit_warning"):
        await notify(f"⚠️ {automation.action_label(task)}\n{url}\n{task['visit_warning']}")
        _require_access()
        if (runtime.STOP_REQUESTED or runtime.GUARD.paused or account_blocked(account)
                or (runtime.GUARD.resume_after and msg.id <= runtime.GUARD.resume_after)):
            return "failed"
    if task.get("requested"):
        await runtime.report_owner(f"⏳ Demande envoyée, en attente d’accord.\n{url}\n"
                           "Aucune validation transmise au distributeur.", photo=shot)
        return "failed"
    if not single:
        await runtime.report_owner(f"ℹ️ Plusieurs liens : validation manuelle nécessaire.\n{url}", photo=shot)
        return "failed"
    # La confirmation d’un Follow peut arriver après un changement de compte.
    if follow:
        if not shot and (verify_follow or not runtime.RUN_ACTIVE or not runtime.RUN_BROWSER or not account):
            if not await diagnose("proof"):
                await runtime.report_owner(f"⚠️ Capture manquante : abonnement non validé.\n{url}")
            return "failed"
        key = (runtime.DISTRIBUTOR_ID, msg.id, url)
        runtime.PENDING_PROOF[key] = (shot, runtime.time.monotonic() + 600, runtime.AUTOMATION_TASK, username)
        if runtime._FOLLOW_ACTION_RE.search(comments.message_text(msg)):
            sent = await _send_proof(msg, key=key)
            return "proof" if sent is True else "skip" if sent == "skip" else "failed"

    index = None if follow else _button_index(msg, runtime.COMPLETE_WORDS)
    if index is None:
        allowed = tuple(word for word in runtime.VALIDATE_WORDS if not follow or word not in runtime.COMPLETE_WORDS)
        index = _button_index(msg, allowed)
    if index is not None:
        try:
            # Ne jamais répéter une validation dont Telegram n’a pas confirmé la réception.
            if runtime.RUN_PROGRESS and not follow:
                runtime.RUN_PROGRESS.finish_attempt(task_id if task_id is not None else msg.id)
            await _send_task_action(msg.click, index)
        except Exception as error:
            runtime.log.warning("Validation impossible (%s)", type(error).__name__)
            if not await diagnose("validation"):
                await notify(f"⚠️ Impossible de confirmer la validation. Cette tâche ne compte pas.\n{url}", photo=shot)
            return "failed"
    if follow:
        return "proof"
    if index is None:
        if await diagnose("validation"):
            return "failed"
        message = ("Commentaire publié, mais le bouton de validation est introuvable." if action == "comment"
                   else "Impossible de choisir le bouton de validation. Cette tâche ne compte pas.")
        await notify(f"⚠️ {message}\n{url}", photo=shot)
        return "failed"
    if action == "like":
        streak.update(account=account, count=like_candidate)
    # Le commentaire peut avoir son clavier dans un second message.
    _mark_validated((runtime.DISTRIBUTOR_ID, task_id if task_id is not None else msg.id, url), action, username)
    _count_executed_task(action, username)
    await _report_task_completed("like_visit" if task.get("visit_only_like") else action)
    return "next"


def _count_executed_task(action: str, username: str = "") -> None:
    """Comptabilise une tâche de la boucle ; l'objectif atteint arrête la série."""
    if not runtime.RUN_ACTIVE:
        return
    if runtime.RUN_DIAGNOSTICS:
        runtime.RUN_DIAGNOSTICS.success(username, action)
    runtime.RUN_BY_ACCOUNT[username][action] += 1
    runtime.RUN_COUNTS[action] += 1
    runtime.RUN_DONE = sum(runtime.RUN_COUNTS.values())
    if runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET:
        runtime.RUN_ACTIVE = False
