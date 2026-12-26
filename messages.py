"""Libellés SMM et envoi des rapports Telegram."""
from __future__ import annotations

import logging
from pathlib import Path


SMM_ACTIONS = {"status": "📊 Mon statut", "start": "▶ Commencer l'automatisation",
               "stop": "⏹ Arrêter l'automatisation", "pause": "⏸ Pause SMM", "resume": "▶ Reprendre SMM",
               "stats": "📈 Mes statistiques", "settings": "⚙️ Mes paramètres",
               "disconnect": "🔌 Arrêter la connexion locale"}
SMM_AUTH_NETWORKS = {"facebook.com": "Facebook", "instagram.com": "Instagram", "tiktok.com": "TikTok"}
SMM_AUTH_PREFIX = "DemondraBot · 🔐 Connecter "
SMM_STATE_PREFIX = "DemondraBot · 🔐 Réseaux connectés : "  # ancien format, toujours reconnu
SMM_OFFLINE_PREFIX = "🔌 Arrêt du compagnon"
SMM_REPORT_PREFIX = "DemondraBot · 📣 Rapport compagnon : "
log = logging.getLogger("bot")


def account_status_lines(rows, *, telegram_connected: bool = True) -> list[str]:
    """Bloc « Comptes connectés » depuis des lignes (libellé, connecté), multi-comptes inclus."""
    lines = ["👤 Comptes connectés",
             f"{'✅' if telegram_connected else '❌'} Telegram : "
             f"{'connecté' if telegram_connected else 'non connecté'}"]
    for label, connected in rows:
        lines.append(f"✅ {label} : connecté (session présente)" if connected
                     else f"❌ {label} : non connecté")
    return lines


def auth_status_lines(connected, *, telegram_connected: bool = True) -> list[str]:
    """État des connexions par réseau, même style que « Comptes connectés » côté admin."""
    connected = set(connected)
    rows = [(label, domain in connected) for domain, label in SMM_AUTH_NETWORKS.items()]
    return account_status_lines(rows, telegram_connected=telegram_connected)


async def send_report(bot, chat_id: int, task: dict, text: str) -> None:
    if bot is None or not chat_id:
        return
    shot = task.get("screenshot")
    if shot and Path(shot).exists():
        try:
            with open(shot, "rb") as fh:
                await bot.send_photo(chat_id=chat_id, photo=fh, caption=text[:1024])
            return
        except Exception as error:
            log.warning("Envoi de la capture impossible (%s)", type(error).__name__)
            text = "⚠️ Envoi de la capture impossible.\n" + text
    try:
        await bot.send_message(chat_id=chat_id, text=text[:4096])
    except Exception as error:
        log.warning("Notification propriétaire impossible (%s)", type(error).__name__)
