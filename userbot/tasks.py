"""Exécution et validation des tâches reçues."""
from __future__ import annotations

import asyncio

from .. import automation, comments
from .. import userbot as runtime
from ..messages import SMM_TASK_TYPES
from .delivery import _button_index, _require_access, _send_task_action
from .proofs import _send_proof
from .storage import _mark_validated


async def execute_task(task: dict) -> None:
    _require_access()
    task["check_access"] = _require_access
    await automation.execute_task(task, cfg=runtime.CFG, base=runtime.BASE, screenshots=runtime.BASE / "screenshots",
                                  comment_db=runtime.DB_PATH, browser=runtime.RUN_BROWSER)


def _comment_allowed() -> bool:
    _require_access()
    return runtime.RUN_ACTIVE and "comment" in runtime.TASK_TYPES and not (runtime.DRY_RUN or runtime.STOP_REQUESTED)


async def _comment_report(text: str, photo: str | None = None) -> None:
    if runtime.CONTROLLER_ID and runtime.CLIENT is not None and not (runtime.CFG.get("_report_token") and runtime.CFG.get("_report_chat_id")):
        try:
            await runtime._send_controller_notice(runtime.CLIENT, runtime.CONTROLLER_ID, text)
            return
        except Exception as error:
            runtime.log.warning("Rapport de commentaire non envoyé (%s)", type(error).__name__)
    await runtime.report_owner(text, photo=photo)


async def execute_and_validate(msg, url: str, action: str, *, single: bool, account=None,
                               comment_text: str | None = None, verify_follow: bool = False,
                               task_id: int | None = None) -> runtime.TaskResult:
    """Termine l’action dans le navigateur avant d’envoyer sa validation au distributeur."""
    _require_access()
    if runtime.DRY_RUN:
        raise RuntimeError("Exécution bloquée en lecture seule.")
    if action not in SMM_TASK_TYPES["all"]:
        return "skip"  # aucune tâche « visite » : seuls Like, Follow, Commentaire et Story existent
    follow = action == "follow"
    notify = _comment_report if action == "comment" else runtime.report_owner
    task = automation.make_task(url, action, cfg=runtime.CFG, account=account)
    try:
        if action == "comment":
            if not single or not comment_text or not _comment_allowed():
                return "failed"
            task.update(comment_text=comment_text, comment_allowed=_comment_allowed)
        task["verify_follow"] = verify_follow
        timeout = automation.task_timeout(runtime.CFG)
        await asyncio.wait_for(runtime.execute_task(task), timeout=timeout)
        _require_access()
        if task.get("skip_reason"):
            runtime.log.info("Action %s indisponible : %s", action, task["skip_reason"])
            return "skip"
        if action == "comment" and not task.get("comment_confirmed"):
            raise RuntimeError("Commentaire non confirmé. Vérifie la publication avant de continuer.")
    except Exception as error:
        reason = automation.failure_reason(error)
        challenge = isinstance(error, automation.InstagramSessionChallenge)
        profile = None
        if challenge and account:
            profile = automation.find_login_profile("instagram.com", runtime.CFG, account=account)
        if profile is not None:
            profile["session_verified"] = False
            try:
                automation._save_config(runtime.CFG, runtime.BASE)
            except OSError as save_error:
                runtime.log.warning("État de session non enregistré (%s)", type(save_error).__name__)
            key = automation.profile_key(profile)
            runtime.BLOCKED_ACCOUNTS[key] = str(error)
            runtime.log.warning("Instagram @%s mis en pause. %s", profile.get("account") or key, reason)
            if runtime.CONTROLLER_ID is not None:
                await runtime._send_state_sync(runtime.CONTROLLER_ID)
        runtime.log.warning("Tâche SMM en échec (%s)", type(error).__name__)
        title = "Tâche ignorée" if runtime.RUN_ACTIVE else "Échec"
        message = f"⚠️ [SMM] {title} · {automation.action_label(task)}\n{url}\n{reason}"
        if challenge and profile is not None:
            account_label = profile.get("account") or "compte"
            message += (
                f"\n🔐 Instagram @{account_label} est mis en pause; "
                "les autres profils continuent. "
                "Arrête l’automatisation, reconnecte ce compte depuis 🔐 Authentification, puis relance pour le remettre dans la rotation."
            )
        await notify(message, photo=task.get("screenshot"))
        return "failed"
    shot = task.get("screenshot")
    if task.get("requested"):
        await runtime.report_owner(f"⏳ [SMM] Demande envoyée, en attente d’accord.\n{url}\n"
                           "Aucune validation transmise au distributeur.", photo=shot)
        return "failed"
    if not single:
        await runtime.report_owner(f"ℹ️ [SMM] Plusieurs liens : validation manuelle nécessaire.\n{url}", photo=shot)
        return "failed"
    if follow:
        if not shot and (verify_follow or not runtime.RUN_ACTIVE or not runtime.RUN_BROWSER or not account):
            await runtime.report_owner(f"⚠️ [SMM] Capture manquante : abonnement non validé.\n{url}")
            return "failed"
        key = (runtime.DISTRIBUTOR_ID, msg.id, url)
        runtime.PENDING_PROOF[key] = (shot, runtime.time.monotonic() + 600, runtime.AUTOMATION_TASK)
        if runtime._FOLLOW_ACTION_RE.search(comments.message_text(msg)):
            sent = await _send_proof(msg, key=key)
            return "proof" if sent is True else "skip" if sent == "skip" else "failed"

    index = None if follow else _button_index(msg, runtime.COMPLETE_WORDS)
    if index is None:
        allowed = tuple(word for word in runtime.VALIDATE_WORDS if not follow or word not in runtime.COMPLETE_WORDS)
        index = _button_index(msg, allowed)
    if index is not None:
        try:
            await _send_task_action(msg.click, index)
        except Exception as error:
            runtime.log.warning("Validation SMM impossible (%s)", type(error).__name__)
            await notify(f"⚠️ [SMM] Impossible de confirmer la validation. Cette tâche ne compte pas.\n{url}", photo=shot)
            return "failed"
    if follow:
        await runtime.report_owner(f"⏳ [SMM] Abonnement effectué. J’attends que SMM Kingdom demande la capture.\n{url}", photo=shot)
        return "proof"
    if index is None:
        message = ("Commentaire publié, mais le bouton de validation est introuvable." if action == "comment"
                   else "Impossible de choisir le bouton de validation. Cette tâche ne compte pas.")
        await notify(f"⚠️ [SMM] {message}\n{url}", photo=shot)
        return "failed"
    # Le commentaire peut avoir son clavier dans un second message.
    _mark_validated((runtime.DISTRIBUTOR_ID, task_id if task_id is not None else msg.id, url), action)
    _count_executed_task(action)
    if action != "comment":
        await runtime.report_owner(f"✅ [SMM] {action} effectué\n{url}\nValidation envoyée au distributeur.", photo=shot)
    return "next"


def _count_executed_task(action: str) -> None:
    """Comptabilise une tâche de la boucle ; l'objectif atteint arrête la série."""
    if not runtime.RUN_ACTIVE:
        return
    runtime.RUN_COUNTS[action] += 1
    runtime.RUN_DONE = sum(runtime.RUN_COUNTS.values())
    if runtime.RUN_TARGET and runtime.RUN_DONE >= runtime.RUN_TARGET:
        runtime.RUN_ACTIVE = False
