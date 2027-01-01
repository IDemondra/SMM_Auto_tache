"""Échanges avec le bot de commande."""
from __future__ import annotations

import asyncio
import base64
import secrets

from .. import userbot as runtime
from ..messages import SMM_ACCESS_PREFIX, SMM_OFFLINE_PREFIX, SMM_REPORT_PREFIX


async def _send_companion_payload(client, controller: int, text: str) -> None:
    """Protocole compagnon -> bot en arrière-plan (requêtes inline, aucun message dans le chat).

    Repli visible uniquement si le bot ne confirme pas la réception : les anciens bots
    continuent ainsi de recevoir la synchro et les rapports.
    """
    session = secrets.token_hex(6)
    encoded = base64.urlsafe_b64encode(str(text).encode()).decode().rstrip("=")
    pieces = [encoded[start:start + 180] for start in range(0, len(encoded), 180)] or [""]
    try:
        for index, piece in enumerate(pieces):
            query = f"{SMM_ACCESS_PREFIX}x:{session}:{index}:{len(pieces)}:{piece}"
            if len(query) > 256:
                raise ValueError("Requête inline trop longue")
            results = await asyncio.wait_for(
                client.inline_query(controller, query, entity=controller), timeout=10)
            answer = getattr(getattr(results[0], "result", None), "id", "") if results else ""
            if answer != f"{session}:{index}:ok":
                raise RuntimeError("Accusé de réception du bot absent")
    except Exception:
        # Le Markdown de Telethon supprimerait les doubles tirets bas des pseudos dans le JSON.
        try:
            await client.send_message(controller, text, parse_mode=None)
        except TypeError:
            await client.send_message(controller, text)


async def _send_controller_notice(client, controller: int, text: str) -> None:
    """Enveloppe les réponses pour que DemondraBot les affiche comme ses messages."""
    if runtime.SHUTDOWN_TASK is None:
        await _send_companion_payload(client, controller, SMM_REPORT_PREFIX + text)


async def _shutdown_companion(controller: int, *, remove_session: bool) -> bool:
    reply = ("🔌 Compagnon arrêté. Session Telegram conservée sur cet appareil.\n"
             "Pour reprendre, relance python -m smm dans le terminal.")
    if remove_session:
        reply = ("🗑 Le compagnon s’arrête pour supprimer la session Telegram de cet appareil.\n"
                 "Attends la confirmation dans le terminal, puis relance python -m smm pour te connecter.")
    try:
        await _send_companion_payload(runtime.CLIENT, controller, SMM_OFFLINE_PREFIX)
        await _send_companion_payload(runtime.CLIENT, controller, SMM_REPORT_PREFIX + reply)
    except Exception as error:
        runtime.log.warning("Arrêt du compagnon non signalé (%s)", type(error).__name__)
    finally:
        await runtime.CLIENT.disconnect()
    return remove_session


async def _report_distributor_missing(client, target: str | int) -> None:
    """Fait relayer par DemondraBot le résultat de la recherche du distributeur."""
    if isinstance(target, int):
        message = ("❌ Je n’ai pas retrouvé le bot de tâches SMM avec l’identifiant configuré.\n"
                   "Ouvre sa conversation sur ce compte Telegram, puis relance le compagnon.")
    else:
        label = "le bot de tâches SMM configuré"
        if target.casefold() == runtime.DEFAULT_DISTRIBUTOR_USERNAME.casefold():
            label = f"@{runtime.DEFAULT_DISTRIBUTOR_USERNAME}"
        message = (f"❌ Je n’ai pas trouvé {label} sur Telegram.\n"
                   "Vérifie son nom d’utilisateur, puis relance le compagnon.")
    try:
        controller = await runtime.resolve_controller(client, -1)
        await runtime._send_controller_notice(client, controller.id, message)
    except Exception as error:
        runtime.log.warning("Signalement du distributeur introuvable impossible (%s)", type(error).__name__)
