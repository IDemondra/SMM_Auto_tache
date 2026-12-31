"""Libellés SMM et envoi des rapports Telegram."""
from __future__ import annotations

import json
import logging
import re
from pathlib import Path


SMM_ACTIONS = {"status": "📊 Mon statut", "start": "▶ Commencer l'automatisation",
               "stop": "⏹ Arrêter l'automatisation",
               "stats": "📈 Mes statistiques",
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
TASK_TYPE_LABELS = {
    SMM_TASK_TYPES["follow"]: "Follow seulement",
    SMM_TASK_TYPES["like"]: "Like seulement",
    SMM_TASK_TYPES["both"]: "Follow et Like",
    SMM_TASK_TYPES["comment"]: "commentaires Instagram",
    SMM_TASK_TYPES["story"]: "stories Instagram",
    SMM_TASK_TYPES["all"]: "Follow, Like, commentaires et stories Instagram",
}
TASK_COUNT_HINT = ("Envoie un nombre entier de 1 à 10000, par exemple 3.\n"
                   "Seules les tâches validées comptent.\n"
                   "Pour continuer sans limite, envoie 0. Touche ⏹ Stop pour arrêter.")
SMM_AUTH_NETWORKS = {"instagram.com": "Instagram"}
SMM_AUTH_PREFIX = "DemondraBot · 🔐 Connecter "
SMM_FIX_COMMAND = re.compile(r"^/fix(?:_([a-z0-9_.-]{1,30})|id_([1-9][0-9]{0,18}))$", re.I | re.ASCII)
SMM_FIX_PREFIX = "DemondraBot · ✅ Reprise Instagram · "
SMM_LIMIT_PREFIX = "DemondraBot · 🔢 Tâches par compte · "
SMM_REMOVE_PREFIX = "DemondraBot · 🗑 Retrait Instagram · "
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
_STORY_REQUIRED = re.compile(r"new (?:story|post) is required|pending vip", re.I)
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


def _action_details(counts: dict[str, int]) -> str:
    labels = {"comment": "commentaire", "like": "like", "follow": "follow"}
    details = []
    for action, label in labels.items():
        count = counts.get(action, 0)
        details.append(f"{count} {label}{'s' if count > 1 else ''}")
    if stories := counts.get("story"):
        details.append(f"{stories} {'story' if stories == 1 else 'stories'}")
    return ", ".join(details)


def automation_summary(counts: dict[str, int], target: int, reason: str,
                       by_account: dict[str, dict[str, int]] | None = None) -> str:
    total = sum(counts.values())
    progress = f"{total}/{target}" if target else str(total)
    header = f"🏁 Automatisation terminée\nTotal des tâches effectuées · {progress}"
    if not by_account:
        return f"{header}\n{_action_details(counts)}\n{reason}"
    blocks = [header]
    for name, actions in by_account.items():
        label = f"@{name}" if name else "Compte non identifié"
        blocks.append(f"{label} · {sum(actions.values())}\n    {_action_details(actions)}")
    return "\n\n".join([*blocks, reason])


def summary_parts(summary: str):
    """Garder chaque pseudo avec ses compteurs et réserver la place du préfixe du compagnon."""
    part = ""
    for block in summary.split("\n\n"):
        if part and len(part) + len(block) + 2 > 4000:
            yield part
            part = ""
        part = f"{part}\n\n{block}" if part else block
    if part:
        yield part


def account_status_lines(rows, *, telegram_connected: bool = True) -> list[str]:
    """Bloc « Comptes connectés » depuis des lignes (libellé, connecté), multi-comptes inclus."""
    lines = ["👤 Comptes connectés",
             "✅ Telegram : connecté" if telegram_connected else "❌ Telegram : non connecté"]
    for label, connected in rows:
        if not connected and label == "Instagram":
            continue
        lines.append(f"✅ {label} : connecté (session présente)" if connected
                     else f"❌ {label} : non connecté")
    return lines


def auth_status_lines(connected, *, telegram_connected: bool = True) -> list[str]:
    """État des connexions par réseau, même style que « Comptes connectés » côté admin."""
    connected = set(connected)
    rows = [(label, domain in connected) for domain, label in SMM_AUTH_NETWORKS.items()]
    return account_status_lines(rows, telegram_connected=telegram_connected)


def companion_state_payload(accounts, detail_lines, *, telegram_connected: bool = True, running: bool = False,
                            removal_ids: dict | None = None, instagram_tasks_per_account: int | None = None) -> str:
    """Message de synchro silencieuse : comptes (clé, libellé, connecté) + lignes de détail."""
    data = {"telegram": bool(telegram_connected), "running": running,
            "accounts": [{"key": key, "label": label, "connected": bool(connected)}
                         for key, label, connected in accounts],
            "detail": list(detail_lines)}
    if instagram_tasks_per_account is not None:
        data["instagram_tasks_per_account"] = instagram_tasks_per_account
    if removal_ids:
        for account in data["accounts"]:
            if account["key"] in removal_ids:
                account["remove_id"] = removal_ids[account["key"]]
    return SMM_SYNC_PREFIX + json.dumps(data, ensure_ascii=False, separators=(",", ":"))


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
