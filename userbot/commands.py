"""État de l’automatisation et commandes de contrôle."""
from __future__ import annotations

import asyncio
import re

from .. import automation
from .. import userbot as runtime
from ..messages import (
    SMM_ACTIONS,
    SMM_AUTH_NETWORKS,
    SMM_AUTH_PREFIX,
    SMM_FIX_COMMAND,
    SMM_FIX_PREFIX,
    SMM_LIMIT_PREFIX,
    SMM_REMOVE_PREFIX,
    TASK_COUNT_HINT,
)
from . import checkpoint
from .auth import _account_lines, _companion_state, start_auth
from .delivery import _require_access
from .relay import _shutdown_companion
from .removal import removal_notice
from .storage import HISTORY_LIMIT, db_action_counts


def _statistics_text() -> str:
    counts = db_action_counts()
    mode = "Lecture seule" if runtime.DRY_RUN else "Exécution réelle"
    if not runtime.DRY_RUN:
        mode += f"\n📈 {HISTORY_LIMIT} dernières validations"
    return (f"📱 Telegram connecté · Écoute active\n{runtime.NETWORK.title()} · {mode}"
            f"\nTâches effectuées : {sum(counts.values())}\n"
            f"Like : {counts.get('like', 0)} · Follow : {counts.get('follow', 0)} · "
            f"Commentaire : {counts.get('comment', 0)} · Story : {counts.get('story', 0)}")


async def control_automation(command: str, controller: int) -> None:
    """Applique une commande reçue du bot après vérification de la session."""
    _require_access()
    if runtime.SHUTDOWN_TASK is not None:
        return
    if command == "stats":
        await runtime._send_controller_notice(runtime.CLIENT, controller, _statistics_text())
        return
    if command == "stop":
        checkpoint.clear()
        if runtime.RUN_ACTIVE or (runtime.AUTOMATION_TASK is not None and not runtime.AUTOMATION_TASK.done()):
            runtime.STOP_REQUESTED = True
            return  # La boucle envoie le bilan avec le nombre définitif de tâches.
        await runtime._send_state_sync(controller)
        await runtime._send_controller_notice(runtime.CLIENT, controller, "Aucune automatisation en cours.")
        return
    action, _, raw = command.partition(":")
    saved = None
    if action in ("resume", "discard"):
        if not raw or raw != runtime.RESUME_TOKEN or runtime.RUN_ACTIVE:
            return await runtime._send_controller_notice(runtime.CLIENT, controller, "Choix de reprise expiré.")
        saved = checkpoint.load()
        if saved is None or action == "discard":
            checkpoint.clear()
            text = "Série abandonnée." if saved else "La sauvegarde a expiré."
            return await runtime._send_controller_notice(runtime.CLIENT, controller, text)
        count = saved.target
    elif action == "start":
        if not re.fullmatch(r"[0-9]{1,5}", raw) or (count := int(raw)) > 10000:
            return await runtime._send_controller_notice(runtime.CLIENT, controller, TASK_COUNT_HINT)
    else:
        return
    if runtime.DRY_RUN:
        await runtime._send_controller_notice(
            runtime.CLIENT, controller,
            "🧪 Le compagnon SMM est en lecture seule (SMM_DRY_RUN=true dans smm/data/.env sur cet appareil). "
            "Aucune tâche n’a démarré.\n"
            "Pour lancer des tâches : règle SMM_DRY_RUN=false dans smm/data/.env, puis relance python -m smm.")
        return
    start_sent = None
    if runtime.AUTOMATION_TASK is not None and not runtime.AUTOMATION_TASK.done():
        reply = (f"⏳ Automatisation déjà en cours, sans limite. Tâches validées · {runtime.RUN_DONE}. Touche ⏹ Stop pour arrêter."
                 if not runtime.RUN_TARGET else
                 f"⏳ Automatisation déjà en cours. Tâches validées · {runtime.RUN_DONE}/{runtime.RUN_TARGET}.")
    elif runtime.AUTH_TASK is not None and not runtime.AUTH_TASK.done():
        reply = "⏳ Termine l’authentification en cours sur cet appareil, puis relance l’automatisation."
    elif runtime.TASK_LOCK.locked():
        reply = "⏳ Une tâche est en cours. Relance ▶ Commencer l'automatisation dès qu'elle est terminée."
    else:
        runtime.RUN_PROGRESS = saved or checkpoint.begin(count)
        runtime.RESUME_TOKEN = None
        runtime.RUN_TARGET, runtime.RUN_DONE = count, saved.done if saved else 0
        runtime.RUN_COUNTS.clear()
        runtime.RUN_BY_ACCOUNT.clear()
        if saved:
            for name, counts in saved.by_account.items():
                runtime.RUN_BY_ACCOUNT[name].update(counts)
                runtime.RUN_COUNTS.update(counts)
        runtime.SELECTED_ACCOUNT = None
        runtime.RUN_ACTIVE = True
        runtime.STOP_REQUESTED = False
        start_sent = asyncio.Event()
        runtime.AUTOMATION_TASK = asyncio.create_task(runtime._automation_loop(controller, start_sent))
        reply = ("▶ Automatisation commencée sans objectif.\n"
                 "⏹ Stop pour l’arrêter."
                 if not count else
                 f"▶ Automatisation commencée. Arrêt après {count} tâche{'s' if count > 1 else ''} validée{'s' if count > 1 else ''}.")
        if saved:
            remaining = f"{count - saved.done} restantes." if count else "Sans limite."
            reply = f"▶ Série reprise. {saved.done} tâche(s) validée(s). {remaining}"
    try:
        await runtime._send_state_sync(controller)
        await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
    finally:
        if start_sent is not None:
            start_sent.set()


def _legacy_command(text: str) -> str:
    """Décoder les anciens messages d'un serveur qui n'a pas encore été mis à jour."""
    for prefix, action in ((SMM_FIX_PREFIX, "fix"), (SMM_LIMIT_PREFIX, "limit"), (SMM_REMOVE_PREFIX, "remove")):
        if text.startswith(prefix):
            return action + ":" + text.removeprefix(prefix)
    if text.startswith(SMM_AUTH_PREFIX):
        label = text.removeprefix(SMM_AUTH_PREFIX)
        action = "open" if label.startswith("open:") else "auth"
        network, _, account = label.removeprefix("open:").partition(" @")
        for domain, name in SMM_AUTH_NETWORKS.items():
            if name.casefold() == network.strip().casefold():
                return f"{action}:{domain}" + (":" + account if account else "")
        return ""
    label = text.removeprefix("DemondraBot · ")
    start = SMM_ACTIONS["start"]
    if label == start or label.startswith(start + " : "):
        return "start:" + label.removeprefix(start).removeprefix(" : ").strip().removeprefix("all:")
    return next((key for key, value in SMM_ACTIONS.items() if value == label), "")


async def control(text: str, controller: int) -> None:
    _require_access()
    if runtime.SHUTDOWN_TASK is not None or controller != runtime.CONTROLLER_ID:
        return
    text = (text or "").strip()
    if text.startswith("DemondraBot · "):
        text = _legacy_command(text)
    action, separator, argument = text.partition(":")
    if text in ("stop", "stats") or action in ("start", "resume", "discard"):
        return await control_automation(text, controller)
    if action == "fix":
        if SMM_FIX_COMMAND.fullmatch(argument):
            reply = runtime.GUARD.confirm_fix(argument)
            await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
        return
    if action == "limit":
        if not re.fullmatch(r"[0-9]{1,5}", argument) or (limit := int(argument)) > 10000:
            return
        if runtime.RUN_ACTIVE:
            reply = "Arrête la série avec ⏹ Stop avant de modifier la limite."
        else:
            try:
                automation._save_config({**runtime.CFG, "instagram_tasks_per_account": limit}, runtime.BASE)
            except OSError:
                reply = "Impossible d’enregistrer la limite. Vérifie les droits d’écriture du dossier data."
            else:
                runtime.CFG["instagram_tasks_per_account"] = limit
                reply = (f"✅ Limite enregistrée · {limit} tâche{'s' if limit > 1 else ''} par compte et par tour."
                         if limit else "✅ Limite retirée. Chaque compte peut effectuer toutes ses tâches disponibles.")
        await runtime._send_state_sync(controller)
        await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
        return
    if action == "remove":
        if not re.fullmatch(r"[0-9a-f]{24}", argument):
            return
        refs = runtime.CFG.get("_removal_ids", {})
        key = next((k for k, ref in refs.items() if ref == argument), None)
        row = next((r for r in _companion_state()[0] if r[0] == key), None)
        if row:
            reply = await removal_notice(key, row[1], cfg=runtime.CFG, base=runtime.BASE)
        else:
            reply = "Choix expiré. Rouvre 🔐 Authentification."
        await runtime._send_state_sync(controller)
        await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
        return
    if action in ("auth", "open"):
        domain, named, account = argument.partition(":")
        if domain not in SMM_AUTH_NETWORKS or (named and not automation.valid_profile_name(account)):
            return
        label = SMM_AUTH_NETWORKS[domain] + (f" @{account}" if named else "")
        await start_auth(domain, label, controller, account=account or None, open_existing=action == "open")
        return
    if separator:
        return
    if action in ("disconnect", "removeaccount"):
        checkpoint.clear()
        runtime.STOP_REQUESTED = True
        # Telethon annule ce gestionnaire pendant disconnect().
        runtime.SHUTDOWN_TASK = asyncio.create_task(
            _shutdown_companion(controller, remove_session=action == "removeaccount"))
        await asyncio.shield(runtime.SHUTDOWN_TASK)
        return
    if action == "status":
        state = _companion_state()
        rows, detail = state
        reply = "\n".join(_account_lines(rows) + detail)
        await runtime._send_state_sync(controller, state=state)
        await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
