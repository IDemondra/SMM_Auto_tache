"""Envoi des preuves et suivi de leur confirmation."""
from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path

from .. import automation
from .. import userbot as runtime
from .accounts import pause_instagram
from .delivery import _button_index, _require_access, _send_task_action
from .storage import _close_pending_follow, _pending_account


def _requests_proof(msg, text):
    # « If it’s not valid » peut suivre la demande dans une autre phrase.
    for phrase in re.split(r"[.!?]\s", text):
        if runtime._PROOF_WORDS.search(phrase):
            if re.search(r"\b(no|not|never|pas|aucune|inutile|accepted|acceptée|не)\b", phrase, re.I):
                return False
            return bool(re.search(r"\b(send|upload|provide|attach|submit|envoie|envoyez|envoyer|joindre|"
                                  r"fournir|отправить|отправьте)\b", phrase, re.I)
                        or _button_index(msg, runtime.UPLOAD_WORDS) is not None)
    return False


async def _back_after_proof(msg) -> str | None:
    """Preuve exigée alors qu'aucune capture n'attend (Like déjà validé) : Back débloque la tâche suivante."""
    key = (runtime.DISTRIBUTOR_ID, getattr(msg, "id", None))
    if key in runtime.PROOF_BACK_SENT:
        return None
    if len(runtime.PROOF_BACK_SENT) >= 100:
        runtime.PROOF_BACK_SENT.clear()
    runtime.PROOF_BACK_SENT.add(key)
    try:
        index = _button_index(msg, runtime.BACK_WORDS)
        if index is not None:
            await _send_task_action(msg.click, index)
        elif runtime.CLIENT is not None:
            await _send_task_action(runtime.CLIENT.send_message, runtime.DISTRIBUTOR_ID, "🔙Back")
        else:
            runtime.PROOF_BACK_SENT.discard(key)
            return None
    except Exception as error:
        runtime.PROOF_BACK_SENT.discard(key)
        runtime.log.warning("Back non envoyé après une demande de preuve (%s)", type(error).__name__)
        return "failed"
    runtime.log.info("Preuve exigée sans capture en attente : Back envoyé, reprise à la tâche suivante.")
    return "next"


async def _recapture_follow(key, run) -> str:
    account = _pending_account(key)
    if (not runtime.RUN_ACTIVE or run is not runtime.AUTOMATION_TASK or runtime.STOP_REQUESTED
            or key != runtime.LAST_TASK or not account or account != runtime.SELECTED_ACCOUNT):
        raise RuntimeError("Impossible de retrouver le compte du Follow en cours.")
    task = automation.make_task(key[2], "follow", cfg=runtime.CFG, account=account)
    task["verify_follow"] = True
    runtime.log.info("Capture du Follow manquante : nouvelle vérification sans clic.")
    timeout = automation.task_timeout(runtime.CFG)
    try:
        await asyncio.wait_for(runtime.execute_task(task), timeout=timeout)
    except automation.InstagramSessionChallenge as error:
        profile = automation.find_login_profile("instagram.com", runtime.CFG, account=account)
        if profile is not None:
            await pause_instagram(profile, error)
        raise
    if (task.get("skip_reason") or task.get("requested") or not task.get("screenshot")
            or not Path(task["screenshot"]).is_file()):
        raise automation.UnconfirmedClick("Abonnement non confirmé sur le profil demandé.")
    if (not runtime.RUN_ACTIVE or run is not runtime.AUTOMATION_TASK or key != runtime.LAST_TASK
            or account != runtime.SELECTED_ACCOUNT or runtime.STOP_REQUESTED):
        raise RuntimeError("Impossible de confirmer l’abonnement et de reprendre la capture.")
    return task["screenshot"]


@dataclass
class _PendingConfirmation:
    shot: str
    expires: float
    run: asyncio.Task | None
    username: str
    upload_id: int | None = None
    sent: bool = False
    confirmed: bool = False

    def cleanup(self) -> None:
        # L’accusé peut arriver avant le retour de send_file.
        if not (self.sent and self.confirmed):
            return
        path = Path(self.shot)
        if path.parent != runtime.BASE / "screenshots" or path.suffix != ".jpg":
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            runtime.log.warning("Capture confirmée mais non supprimée (%s)", type(error).__name__)


async def _send_proof(msg, *, key=None) -> bool | str:
    _require_access()
    if runtime.DRY_RUN or runtime.CLIENT is None:
        return False
    direct = key is not None
    if not direct:
        reply = getattr(msg, "reply_to_msg_id", None)
        keys = [key for key in runtime.PENDING_PROOF if key[0] == runtime.DISTRIBUTOR_ID and
                (reply is None or key[1] == reply)]
        if len(keys) != 1 or (reply is None and keys[0] != runtime.LAST_TASK) or msg.id <= keys[0][1]:
            await runtime.report_owner("⚠️ Capture non envoyée. Je ne sais pas à quel abonnement elle correspond.")
            return False
        key = keys[0]
    proof = runtime.PENDING_PROOF.pop(key)  # une seule prise en charge, même si deux demandes arrivent
    shot, _, run, username = proof
    try:
        if not shot or (Path(shot).is_absolute() and not Path(shot).is_file()):
            if direct:  # on_message détient déjà TASK_LOCK
                shot = await _recapture_follow(key, run)
            else:
                async with runtime.TASK_LOCK:
                    shot = await _recapture_follow(key, run)
            _require_access()
        index = _button_index(msg, runtime.UPLOAD_WORDS)
        if index is not None:
            await _send_task_action(msg.click, index)
        _require_access()
        _close_pending_follow(key[1])  # après un envoi incertain, ne pas renvoyer au redémarrage
        pending = _PendingConfirmation(shot, runtime.time.monotonic() + 120, run, username)
        runtime.COMPLETE_PENDING[key] = pending
        uploaded = await _send_task_action(runtime.CLIENT.send_file, runtime.DISTRIBUTOR_ID, shot)
        pending.upload_id = getattr(uploaded, "id", None)
        pending.sent = True
        pending.cleanup()
    except automation.InstagramSessionChallenge:
        runtime.COMPLETE_PENDING.pop(key, None)
        return False
    except automation.UnconfirmedClick:
        runtime.COMPLETE_PENDING.pop(key, None)
        runtime.log.info("Abonnement non confirmé. Capture abandonnée.")
        return "skip"
    except Exception as error:
        runtime.COMPLETE_PENDING.pop(key, None)
        runtime.log.warning("Preuve non transmise (%s)", type(error).__name__)
        await runtime.report_owner(f"⚠️ Échec de l’envoi de la capture au distributeur.\n{key[2]}")
        return False
    await runtime.report_owner(f"📸 Capture envoyée au distributeur pour validation.\n{key[2]}")
    return True
