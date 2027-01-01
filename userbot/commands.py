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
    SMM_FIX_PREFIX,
    SMM_LIMIT_PREFIX,
    SMM_REMOVE_PREFIX,
    TASK_COUNT_HINT,
)
from .auth import _account_lines, _companion_state, start_auth
from .delivery import _require_access
from .relay import _shutdown_companion
from .removal import removal_notice
from .storage import db_action_counts


async def control_automation(command: str, controller: int) -> None:
    """Applique uniquement un ordre de démarrage ou d’arrêt validé par le bot."""
    _require_access()
    if runtime.SHUTDOWN_TASK is not None:
        return
    if command == "stop":
        if runtime.RUN_ACTIVE or (runtime.AUTOMATION_TASK is not None and not runtime.AUTOMATION_TASK.done()):
            runtime.STOP_REQUESTED = True
            return  # La boucle envoie le bilan avec le nombre définitif de tâches.
        await runtime._send_state_sync(controller)
        await runtime._send_controller_notice(runtime.CLIENT, controller, "Aucune automatisation en cours.")
        return
    if not command.startswith("start:"):
        return
    raw = command.removeprefix("start:")
    if not re.fullmatch(r"[0-9]{1,5}", raw) or (count := int(raw)) > 10000:
        await runtime._send_controller_notice(runtime.CLIENT, controller, TASK_COUNT_HINT)
        return
    if runtime.DRY_RUN:
        await runtime._send_controller_notice(
            runtime.CLIENT, controller,
            "🧪 Le compagnon SMM est en lecture seule (SMM_DRY_RUN=true dans smm/data/.env sur cet appareil). "
            "Aucune tâche n’a démarré.\n"
            "Pour lancer des tâches : règle SMM_DRY_RUN=false dans smm/data/.env, puis relance python -m smm.")
        return
    if runtime.AUTOMATION_TASK is not None and not runtime.AUTOMATION_TASK.done():
        reply = (f"⏳ Automatisation déjà en cours, sans limite. Tâches validées · {runtime.RUN_DONE}. Touche ⏹ Stop pour arrêter."
                 if not runtime.RUN_TARGET else
                 f"⏳ Automatisation déjà en cours. Tâches validées · {runtime.RUN_DONE}/{runtime.RUN_TARGET}.")
    elif runtime.AUTH_TASK is not None and not runtime.AUTH_TASK.done():
        reply = "⏳ Termine l’authentification en cours sur cet appareil, puis relance l’automatisation."
    elif runtime.TASK_LOCK.locked():
        reply = "⏳ Une tâche est en cours. Relance ▶ Commencer l'automatisation dès qu'elle est terminée."
    else:
        runtime.RUN_TARGET, runtime.RUN_DONE = count, 0
        runtime.RUN_COUNTS.clear()
        runtime.SELECTED_ACCOUNT = None
        runtime.RUN_ACTIVE = True
        runtime.STOP_REQUESTED = False
        runtime.AUTOMATION_TASK = asyncio.create_task(runtime._automation_loop(controller))
        reply = ("▶ Automatisation commencée sans objectif.\n"
                 "⏹ Stop pour l’arrêter."
                 if not count else
                 f"▶ Automatisation commencée. Arrêt après {count} tâche{'s' if count > 1 else ''} validée{'s' if count > 1 else ''}.")
    await runtime._send_state_sync(controller)
    await runtime._send_controller_notice(runtime.CLIENT, controller, reply)


async def control(text: str, controller: int) -> None:
    _require_access()
    if runtime.SHUTDOWN_TASK is not None:
        return
    text = (text or "").strip()
    if text.startswith(SMM_FIX_PREFIX):
        if controller == runtime.CONTROLLER_ID:
            reply = runtime.GUARD.confirm_fix(text.removeprefix(SMM_FIX_PREFIX))
            await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
        return
    if text.startswith(SMM_LIMIT_PREFIX):
        if controller != runtime.CONTROLLER_ID:
            return
        raw = text.removeprefix(SMM_LIMIT_PREFIX)
        if not re.fullmatch(r"[0-9]{1,5}", raw) or (limit := int(raw)) > 10000:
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
    if text.startswith(SMM_REMOVE_PREFIX):
        if controller != runtime.CONTROLLER_ID:
            return
        reference = text.removeprefix(SMM_REMOVE_PREFIX)
        refs = runtime.CFG.get("_removal_ids", {})
        key = next((k for k, ref in refs.items() if ref == reference), None)
        row = next((r for r in _companion_state()[0] if r[0] == key), None)
        if row:
            reply = await removal_notice(key, row[1], cfg=runtime.CFG, base=runtime.BASE)
        else:
            reply = "Choix expiré. Rouvre 🔐 Authentification."
        await runtime._send_state_sync(controller)
        await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
        return
    if text.startswith(SMM_AUTH_PREFIX):
        raw_label = text[len(SMM_AUTH_PREFIX):].strip()
        open_existing = raw_label.startswith("open:")
        if open_existing:
            raw_label = raw_label.removeprefix("open:").strip()
        match = re.fullmatch(r"(.+?)(?:\s+@([\w.\-]+))?", raw_label)
        base = match.group(1).strip() if match else raw_label
        account = match.group(2) if match else None
        domain = next((d for d, name in SMM_AUTH_NETWORKS.items()
                       if name.casefold() == base.casefold()), None)
        if domain:
            display = f"{SMM_AUTH_NETWORKS[domain]} @{account}" if account else base
            await start_auth(domain, display, controller, account=account, open_existing=open_existing)
        return
    # Compatibilité avec les versions du bot qui envoyaient les ordres dans le chat.
    start = "DemondraBot · " + SMM_ACTIONS["start"]
    if text == start or text.startswith(start + " : "):
        raw = text.removeprefix(start).removeprefix(" : ").strip()
        return await control_automation("start:" + raw.removeprefix("all:"), controller)
    action = next((key for key, label in SMM_ACTIONS.items()
                   if text == "DemondraBot · " + label), None)
    if not action:
        return
    if action in ("disconnect", "removeaccount"):
        runtime.STOP_REQUESTED = True
        # Telethon annule ce gestionnaire pendant disconnect().
        runtime.SHUTDOWN_TASK = asyncio.create_task(
            _shutdown_companion(controller, remove_session=action == "removeaccount"))
        await asyncio.shield(runtime.SHUTDOWN_TASK)
        return
    if action == "stop":
        return await control_automation("stop", controller)
    state = None
    if action == "status":
        state = _companion_state()
        rows, detail = state
        reply = "\n".join(_account_lines(rows) + detail)
    else:
        mode = "Lecture seule" if runtime.DRY_RUN else "Exécution réelle"
        reply = f"📱 Telegram connecté · Écoute active\n{runtime.NETWORK.title()} · {mode}"
    if action == "stats":
        counts = db_action_counts()
        total = sum(counts.values())
        reply += (f"\nTâches effectuées : {total}\n"
                  f"Like : {counts.get('like', 0)} · Follow : {counts.get('follow', 0)} · "
                  f"Commentaire : {counts.get('comment', 0)} · Story : {counts.get('story', 0)}")
    await runtime._send_state_sync(controller, state=state)
    await runtime._send_controller_notice(runtime.CLIENT, controller, reply)
