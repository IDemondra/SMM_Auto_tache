"""Libellés SMM et envoi des rapports Telegram."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path


SMM_ACTIONS = {"status": "📊 Mon statut", "start": "▶ Commencer l'automatisation",
               "stop": "⏹ Arrêter l'automatisation", "pause": "⏸ Pause SMM", "resume": "▶ Reprendre SMM",
               "stats": "📈 Mes statistiques", "settings": "⚙️ Mes paramètres",
               "disconnect": "🔌 Arrêter la connexion locale",
               "removeaccount": "🗑 Retirer mon compte local"}
SMM_TASK_TYPES = {
    "follow": frozenset({"follow"}),
    "like": frozenset({"like"}),
    "both": frozenset({"follow", "like"}),
    "comment": frozenset({"comment"}),
    "story": frozenset({"story"}),
    "all": frozenset({"follow", "like", "comment", "story"}),
}
SMM_AUTH_NETWORKS = {"instagram.com": "Instagram"}
SMM_AUTH_PREFIX = "DemondraBot · 🔐 Connecter "
SMM_STATE_PREFIX = "DemondraBot · 🔐 Réseaux connectés : "  # ancien format, toujours reconnu
SMM_OFFLINE_PREFIX = "🔌 Arrêt du compagnon"
SMM_REPORT_PREFIX = "DemondraBot · 📣 Rapport compagnon : "
SMM_SYNC_PREFIX = "DemondraBot · 📊 État compagnon : "  # synchro silencieuse, rien à afficher
SMM_ACCESS_PREFIX = "smm1:"
SMM_ACCESS_TTL = 90
SMM_REVOKED = ("🔒 L’administrateur a retiré ton accès SMM. Ton compagnon ne peut plus exécuter de tâches.\n"
               "Pour demander un nouvel accès, envoie /code.")
log = logging.getLogger("bot")

_ACCOUNT_REVIEW = re.compile(r"^\W*account\s+@?([a-z0-9_.-]+)\s+is\s+(?:on|under|in)\s+review\b", re.I)
_NO_TASKS = re.compile(r"\bno (?:active |available )?tasks\b", re.I)
_FIX_ACCOUNT = re.compile(r"/fix_([a-z0-9_.-]+)\b", re.I)
_STORY_REQUIRED = re.compile(r"new story is required|pending vip", re.I)
_ACCOUNT_HEADER = re.compile(r"\baccount\s+@?([a-z0-9_.-]+)", re.I)


def flagged_account(text: str) -> str:
    """Compte signalé par le distributeur (story requise / Pending VIP), sinon vide."""
    match = _FIX_ACCOUNT.search(text or "")
    if match:
        return match.group(1).casefold()
    if _STORY_REQUIRED.search(text or ""):
        match = _ACCOUNT_HEADER.search(text or "")
        if match:
            return match.group(1).casefold()
    return ""


def distributor_account_status(text: str, account: str = "") -> str | None:
    """Reconnaît les réponses qui invitent à passer à un autre compte."""
    review = _ACCOUNT_REVIEW.match(text)
    if review and (not account or review[1].casefold() == account.strip().lstrip("@").casefold()):
        return "review"
    if _NO_TASKS.search(text):
        return "empty"
    flagged = flagged_account(text)
    if flagged and (not account or flagged == account.strip().lstrip("@").casefold()):
        return "flagged"
    return None


def automation_summary(counts: dict[str, int], target: int, reason: str) -> str:
    total = sum(counts.values())
    progress = f"{total}/{target}" if target else str(total)
    labels = {"comment": "commentaire", "like": "like", "follow": "follow"}
    if counts.get("visit"):
        labels["visit"] = "visite"
    if counts.get("story"):
        labels["story"] = "stories"
    details = []
    for action, label in labels.items():
        count = counts.get(action, 0)
        details.append(f"{count} {label}{'s' if count > 1 else ''}")
    return (f"🏁 Automatisation terminée\nTotal des tâches effectuées · {progress}\n"
            f"{', '.join(details)}\n{reason}")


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


def validate_companion_state(data) -> dict | None:
    """Valide un état structuré du compagnon ; None si la forme est suspecte."""
    if not isinstance(data, dict) or not isinstance(data.get("telegram"), bool):
        return None
    raw_accounts, raw_detail = data.get("accounts"), data.get("detail")
    if not isinstance(raw_accounts, list) or not isinstance(raw_detail, list):
        return None
    accounts = []
    for item in raw_accounts:
        if not isinstance(item, dict):
            return None
        key, label, connected = item.get("key"), item.get("label"), item.get("connected")
        if (not isinstance(key, str) or not key.strip() or len(key) > 120
                or not isinstance(label, str) or not label.strip() or len(label) > 80
                or not isinstance(connected, bool)):
            return None
        accounts.append({"key": key.strip(), "label": label.strip(), "connected": connected})
    detail = []
    for line in raw_detail:
        if not isinstance(line, str) or len(line) > 300:
            return None
        detail.append(line.strip())
    running = data.get("running", False)
    if not isinstance(running, bool):
        return None
    return {"telegram": data["telegram"], "accounts": accounts, "detail": detail, "running": running}


def companion_state_payload(accounts, detail_lines, *, telegram_connected: bool = True, running: bool = False) -> str:
    """Message de synchro silencieuse : comptes (clé, libellé, connecté) + lignes de détail."""
    data = {"telegram": bool(telegram_connected), "running": running,
            "accounts": [{"key": key, "label": label, "connected": bool(connected)}
                         for key, label, connected in accounts],
            "detail": list(detail_lines)}
    return SMM_SYNC_PREFIX + json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def parse_companion_state_payload(text: str) -> dict | None:
    """Extrait et valide l'état structuré d'un message du compagnon, sinon None."""
    if not (text or "").startswith(SMM_SYNC_PREFIX):
        return None
    try:
        data = json.loads(text[len(SMM_SYNC_PREFIX):])
    except ValueError:
        return None
    return validate_companion_state(data)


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
