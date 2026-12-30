# -*- coding: utf-8 -*-
"""
Programme « compte personnel » (userbot) — Smm Kingdom Tasks.

CHAQUE personne lance SA copie sur SON appareil, avec SA session Telegram
locale. Ne jamais partager le fichier de session ni les codes de connexion.

Mode par défaut : réel — détecte les tâches du distributeur et les exécute
via le moteur Playwright. SMM_DRY_RUN=true : lecture seule, détection et
rapport uniquement, sans rien exécuter ni valider.
SMM_DRY_RUN=false : exécute via le moteur Playwright puis clique un éventuel
bouton de validation dans le message du distributeur.

Lancement : python -m smm   (connexion interactive la 1re fois, en local)
"""
from __future__ import annotations

import asyncio
import base64
import logging
import os
import random
import re
import secrets
import sqlite3
import sys
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from itertools import chain
from pathlib import Path
from typing import Literal
from urllib.parse import urlparse

from . import automation, comments
from .access import REVOKED, CompanionAccess
from .config import configure_console, load_config, load_env
from .messages import (
    SMM_ACCESS_PREFIX,
    SMM_ACTIONS,
    SMM_TASK_TYPES,
    SMM_AUTH_NETWORKS,
    SMM_AUTH_PREFIX,
    SMM_OFFLINE_PREFIX,
    SMM_REPORT_PREFIX,
    SMM_REVOKED,
    TASK_COUNT_HINT,
    TASK_TYPE_LABELS,
    account_status_lines,
    automation_summary,
    companion_state_payload,
    distributor_account_status,
    flagged_account,
    send_report,
)

BASE = Path(__file__).resolve().parent
CONFIG_EXAMPLE = BASE / "config.example.json"
DB_PATH = BASE / "smm_tasks.db"
CFG: dict = {}
log = logging.getLogger("smm")

CLIENT = None
ACCESS: CompanionAccess | None = None
DISTRIBUTOR_ID = None
CONTROLLER_ID = None
DEFAULT_CONTROLLER_ID = 9052862031  # Identifiant public du DemondraBot de cette installation.
DEFAULT_DISTRIBUTOR_USERNAME = "SmmKingdomTasksBot"
# Identifiants d'application Telegram intégrés : le client n'a rien à remplir.
# Un .env local peut encore les remplacer pour un poste de développement.
DEFAULT_TELEGRAM_API_ID = '39843208'
DEFAULT_TELEGRAM_API_HASH = '8f641771f940507a828d34a087d92a9d'
PENDING_PROOF: dict = {}  # (distributeur, message, URL) -> (capture, expiration, automatisation)
COMPLETE_PENDING: dict[tuple, _PendingConfirmation] = {}
TASK_LOCK = asyncio.Lock()
AUTH_TASK = None
LAST_FINISHED = None
LAST_TASK = None
NETWORK = "instagram"
DRY_RUN = False
TASK_TYPES = SMM_TASK_TYPES["both"]
AUTO_NAVIGATE = False
RUN_TARGET = 0  # nombre de tâches demandé avec ▶ Commencer l'automatisation
RUN_DONE = 0  # tâches prises en charge pendant la boucle en cours
RUN_COUNTS: Counter[str] = Counter()
RUN_ACTIVE = False
STOP_REQUESTED = False
AUTOMATION_TASK = None
RUN_BROWSER: automation.TaskBrowser | None = None
POLL_INTERVAL = 2.0  # Espacement minimal entre deux lectures d'historique ; relevé après un ralentissement Telegram.
LAST_HISTORY_CALL = 0.0
SHUTDOWN_TASK: asyncio.Task[bool] | None = None
DISTRIBUTOR_ENTITY = None
SELECTED_ACCOUNT = None  # profil choisi chez le distributeur pour les tâches suivantes
FLAGGED_ACCOUNTS: set[str] = set()  # comptes signalés (story/Pending VIP) à ignorer dans la boucle
AUTO_FIX_SENT: set[tuple[str, int]] = set()
FLAGGED_REPORTED: set[tuple[str, int]] = set()  # warnings déjà rapportés au bot (anti-doublon d'historique)
VALIDATE_WORDS = ("done", "check", "complete", "completed", "verify", "submit", "finish",
                  "terminé", "valider", "fait")
UPLOAD_WORDS = ("upload", "send", "screenshot", "capture", "envoyer", "upload screenshot",
                "send screenshot", "envoyer une capture")
COMPLETE_WORDS = ("complet", "complete", "completed")  # bouton vert du distributeur après la preuve
SKIP_WORDS = ("skip", "passer", "ignorer")
_FOLLOW_ACTION_RE = re.compile(r"\bAction\s*:\s*Follow the profile\b", re.I)
_PROOF_SAVED_RE = re.compile(r"\bscreenshots? saved successfully\b", re.I)
_PROOF_WORDS = re.compile(r"\b(screenshots?|captures?|proofs?|preuves?|скриншот[а-я]*)\b", re.I)
_COMPLETION_RECEIPT_RE = re.compile(r"^\W*thank you for completing the task\s*:", re.I)
TaskResult = Literal["next", "proof", "skip", "failed"]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_init_seen() -> None:
    with closing(sqlite3.connect(DB_PATH)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, url TEXT,"
            " action TEXT, created_at TEXT)"
        )
        db.execute("CREATE TABLE IF NOT EXISTS pending_follow (distributor INTEGER PRIMARY KEY,"
                   " message_id INTEGER NOT NULL, url TEXT NOT NULL, account TEXT NOT NULL)")
        db.commit()


def db_new_task(message_id: int, url: str, action: str, *, record: bool = True, account=None) -> bool:
    """Vérifie le doublon ; ne réserve une tâche réelle qu'au moment de la lancer."""
    prefix = f"{'dry' if DRY_RUN else 'live'}:{DISTRIBUTOR_ID}:{message_id}:"
    key = prefix + url
    blocked_by = (key, key) if DRY_RUN else (f"{message_id}:{url}", prefix + "skip")
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        if not record:
            return db.execute("SELECT 1 FROM seen WHERE key IN (?, ?, ?)", (key, *blocked_by)).fetchone() is None
        cur = db.execute(
            "INSERT OR IGNORE INTO seen SELECT ?, ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM seen WHERE key IN (?, ?))",
            (key, url, action if DRY_RUN else "pending", _now(), *blocked_by),
        )
        if cur.rowcount and not DRY_RUN and action == "follow" and account:
            db.execute("INSERT OR REPLACE INTO pending_follow VALUES (?, ?, ?, ?)",
                       (DISTRIBUTOR_ID, message_id, url, account))
        return cur.rowcount == 1


def _mark_validated(key, action: str) -> None:
    """La réservation protège des doublons. Seule la validation alimente les statistiques."""
    distributor, message_id, url = key
    try:
        with closing(sqlite3.connect(DB_PATH)) as db, db:
            db.execute("UPDATE seen SET action=? WHERE key=?",
                       (action, f"live:{distributor}:{message_id}:{url}"))
    except sqlite3.Error as error:
        log.warning("Statistiques non enregistrées (%s)", type(error).__name__)


def _pending_account(key):
    with closing(sqlite3.connect(DB_PATH)) as db:
        row = db.execute("SELECT account FROM pending_follow WHERE distributor=? AND message_id=? AND url=?",
                         key).fetchone()
    return row[0] if row else None


def _close_pending_follow(message_id):
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        db.execute("DELETE FROM pending_follow WHERE distributor=? AND message_id=?", (DISTRIBUTOR_ID, message_id))


def _discard_follow(message_id: int) -> None:
    """Une preuve tardive ne doit jamais valider une tâche abandonnée."""
    for pending in (PENDING_PROOF, COMPLETE_PENDING):
        for key in list(pending):
            if key[:2] == (DISTRIBUTOR_ID, message_id):
                del pending[key]
    try:
        _close_pending_follow(message_id)
    except sqlite3.Error as error:
        log.warning("Suivi de l’abonnement non effacé (%s)", type(error).__name__)


def db_new_skip(message_id: int, url: str, action: str) -> bool:
    """Réserve un seul Skip par message et respecte aussi l'ancien historique par lien."""
    prefix = f"live:{DISTRIBUTOR_ID}:{message_id}:"
    with closing(sqlite3.connect(DB_PATH)) as db, db:
        result = db.execute(
            "INSERT OR IGNORE INTO seen SELECT ?, ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM seen WHERE key GLOB ? OR key GLOB ?)",
            (prefix + "skip", url, action, _now(), prefix + "*", f"{message_id}:*"),
        )
        return result.rowcount == 1


def _flatten_buttons(msg) -> list:
    out = []
    for item in getattr(msg, "buttons", None) or []:
        if isinstance(item, (list, tuple)):
            out.extend(item)
        else:
            out.append(item)
    return out


def _telegram_urls(msg, text: str):
    """Repérer le libellé d'un lien sans masquer les autres URL du message."""
    spans = []
    entities = getattr(msg, "entities", None) or ()
    for item in chain(entities, _flatten_buttons(msg), automation.URL_RE.finditer(text)):
        visible = isinstance(item, re.Match)
        raw = item.group() if visible else getattr(item, "url", None)
        if not isinstance(raw, str) or not raw:
            continue
        url = automation._clean_url(raw)
        if not automation.login_profile_for(url, CFG):
            continue
        key = automation._task_url_key(url)
        # Une barre finale, une requête ou un fragment délimite déjà le pseudo.
        open_path = not url.endswith("/") and "?" not in url and "#" not in url
        if not visible:
            offset, length = getattr(item, "offset", None), getattr(item, "length", None)
            if isinstance(offset, int) and isinstance(length, int) and offset >= 0 and length > 0:
                spans.append((offset, offset + length, key))
        elif open_path and spans:
            # Telegram compte les positions en unités UTF-16, notamment après un emoji.
            start = len(text[:item.start()].encode("utf-16-le")) // 2
            end = start + len(url.encode("utf-16-le")) // 2
            if any(left <= start and end <= right and target != key and target.startswith(key)
                   for left, right, target in spans):
                continue
        suffix = raw[len(url):]
        preview = open_path and key.startswith("instagram.com/profile/") and ("…" in suffix or "..." in suffix)
        yield key, url, preview


def extract_task_urls(msg) -> list:
    text = comments.message_text(msg) or getattr(msg, "caption", None) or ""
    if _COMPLETION_RECEIPT_RE.match(text) or distributor_account_status(text) or comments.standalone_text(msg):
        return []
    by_key: dict[str, str] = {}
    previews = set()
    for key, url, preview in _telegram_urls(msg, text):
        if preview:
            previews.add(key)
        elif key not in by_key or len(url) < len(by_key[key]):
            by_key[key] = url
    # Un aperçu seul ne permet pas de reconstituer le pseudo manquant.
    for prefix in previews:
        if not any(key.startswith(prefix) for key in by_key):
            return []
    return _single_task_url(by_key, text)


def _single_task_url(by_key: dict[str, str], text: str) -> list[str]:
    """Un seul lien à retenir quand le message mélange un post et un profil."""
    urls = list(by_key.values())
    if len(urls) <= 1:
        return urls
    if re.search(r"\bstor(?:y|ies)\b", text, re.I):
        stories = [key for key in by_key if key.startswith("instagram.com/stories/")]
        if len({key.split("/")[2].casefold() for key in stories}) == 1:
            return [min((by_key[key] for key in stories), key=len)]
    if _FOLLOW_ACTION_RE.search(text):
        prefix = "instagram.com/profile/"
    elif comments.is_task(text) or re.search(r"\b(like|j['’]aime)\b", automation.URL_RE.sub("", text), re.I):
        prefix = "instagram.com/post/"
    else:
        return urls
    wanted = [url for key, url in by_key.items() if key.startswith(prefix)]
    return wanted if len(wanted) == 1 else urls


def guess_action(text: str, url: str) -> str:
    if comments.is_task(text or ""):
        return "comment"
    low = automation.URL_RE.sub("", text or "").lower()
    if re.search(r"\b(follow|suivre)\b", low):
        return "follow"
    if re.search(r"\b(like|j['’]aime)\b", low):
        return "like"
    if automation._instagram_story_username(url):
        return "story"
    path = urlparse(url).path.strip("/")
    if automation._matches_domain(automation.web_host(url, secure=True), "instagram.com") and path and "/" not in path:
        return "follow"  # profil instagram.com/<compte>
    return ""  # type inconnu : aucune tâche « visite » chez le distributeur, elle sera ignorée


def parse_reward(text: str) -> str:
    m = re.search(r"([\d.,]+\s*cashcoins?)", text or "", re.I)
    return m.group(1) if m else ""


async def report_owner(text: str, photo: str | None = None) -> None:
    """Rapport via le bot choisi pour SMM ou résumé dans le terminal."""
    token, chat_id = CFG.get("_report_token"), CFG.get("_report_chat_id")
    if not token or not chat_id:
        log.info("[rapport console] %s", text.splitlines()[0] if text else "")
        return
    from telegram import Bot

    try:
        async with Bot(token) as b:
            await send_report(b, chat_id, {"screenshot": photo}, text)
    except Exception as e:
        log.warning("Rapport Telegram indisponible (%s)", type(e).__name__)


def _button_index(msg, allowed) -> int | None:
    matches = []
    for i, btn in enumerate(_flatten_buttons(msg)):
        label = re.sub(r"^\W+|\W+$", "", str(getattr(btn, "text", "") or "").lower())
        if label in allowed and not getattr(btn, "url", None):
            matches.append(i)
    return matches[0] if len(matches) == 1 else None


async def _send_task_action(send, *args):
    """Borner l’envoi sans rejouer une action dont la réception est incertaine."""
    from telethon.errors import FloodWaitError

    timeout = automation.task_timeout(CFG)
    try:
        return await asyncio.wait_for(send(*args), timeout=timeout)
    except FloodWaitError as error:
        _note_flood_wait(error.seconds)
        await _wait_while_running(max(1, error.seconds))
        raise


async def _skip_task(msg, action: str, alternate=None) -> TaskResult | None:
    """La tâche est déjà réservée en base. Le clavier peut accompagner le texte du commentaire."""
    _require_access()
    if STOP_REQUESTED or DRY_RUN:
        return None
    try:
        message_id = msg.id
        index = _button_index(msg, SKIP_WORDS)
        if index is None and alternate is not None and alternate is not msg:
            msg = alternate
            index = _button_index(msg, SKIP_WORDS)
        if index is None:
            if RUN_ACTIVE and action == "follow" and action in TASK_TYPES:
                await report_owner("⚠️ Abonnement non confirmé. Impossible de choisir le bouton Skip. Cette tâche ne compte pas.")
                return "failed"
            log.info("Tâche %s ignorée : aucun bouton Skip unique, reprise au menu.", action)
            return None
        if action == "follow":
            _discard_follow(message_id)
        await _send_task_action(msg.click, index)
    except Exception as error:
        log.warning("Skip non cliqué (%s)", type(error).__name__)
        return "failed"
    log.info("Tâche %s ignorée : Skip envoyé.", action)
    return "skip"


def _require_access() -> None:
    # Au réveil de Termux, les travaux en cours peuvent reprendre avant le minuteur.
    if ACCESS is None or not ACCESS.active:
        raise asyncio.CancelledError


def _requests_proof(msg, text):
    # « If it’s not valid » peut suivre la demande dans une autre phrase.
    for phrase in re.split(r"[.!?]\s", text):
        if _PROOF_WORDS.search(phrase):
            if re.search(r"\b(no|not|never|pas|aucune|inutile|accepted|acceptée|не)\b", phrase, re.I):
                return False
            return bool(re.search(r"\b(send|upload|provide|attach|submit|envoie|envoyez|envoyer|joindre|"
                                  r"fournir|отправить|отправьте)\b", phrase, re.I)
                        or _button_index(msg, UPLOAD_WORDS) is not None)
    return False


async def _recapture_follow(key, run) -> str:
    account = _pending_account(key)
    if (not RUN_ACTIVE or run is not AUTOMATION_TASK or STOP_REQUESTED
            or key != LAST_TASK or not account or account != SELECTED_ACCOUNT):
        raise RuntimeError("Impossible de retrouver le compte du Follow en cours.")
    task = automation.make_task(key[2], "follow", cfg=CFG, account=account)
    task["verify_follow"] = True
    log.info("Capture du Follow manquante : nouvelle vérification sans clic.")
    timeout = automation.task_timeout(CFG)
    await asyncio.wait_for(execute_task(task), timeout=timeout)
    if (task.get("skip_reason") or task.get("requested") or not task.get("screenshot")
            or not Path(task["screenshot"]).is_file()):
        raise automation.UnconfirmedClick("Abonnement non confirmé sur le profil demandé.")
    if (not RUN_ACTIVE or run is not AUTOMATION_TASK or key != LAST_TASK
            or account != SELECTED_ACCOUNT or STOP_REQUESTED):
        raise RuntimeError("Impossible de confirmer l’abonnement et de reprendre la capture.")
    return task["screenshot"]


@dataclass
class _PendingConfirmation:
    shot: str
    expires: float
    run: asyncio.Task | None
    upload_id: int | None = None
    sent: bool = False
    confirmed: bool = False

    def cleanup(self) -> None:
        # L’accusé peut arriver avant le retour de send_file.
        if not (self.sent and self.confirmed):
            return
        path = Path(self.shot)
        if path.parent != BASE / "screenshots" or path.suffix != ".jpg":
            return
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            log.warning("Capture confirmée mais non supprimée (%s)", type(error).__name__)


async def _send_proof(msg, *, key=None) -> bool | str:
    _require_access()
    if DRY_RUN or CLIENT is None:
        return False
    direct = key is not None
    if not direct:
        reply = getattr(msg, "reply_to_msg_id", None)
        keys = [key for key in PENDING_PROOF if key[0] == DISTRIBUTOR_ID and
                (reply is None or key[1] == reply)]
        if len(keys) != 1 or (reply is None and keys[0] != LAST_TASK) or msg.id <= keys[0][1]:
            await report_owner("⚠️ Capture non envoyée. Je ne sais pas à quel abonnement elle correspond.")
            return False
        key = keys[0]
    proof = PENDING_PROOF.pop(key)  # une seule prise en charge, même si deux demandes arrivent
    shot, _, run = proof
    try:
        if not shot or (Path(shot).is_absolute() and not Path(shot).is_file()):
            if direct:  # on_message détient déjà TASK_LOCK
                shot = await _recapture_follow(key, run)
            else:
                async with TASK_LOCK:
                    shot = await _recapture_follow(key, run)
            _require_access()
        index = _button_index(msg, UPLOAD_WORDS)
        if index is not None:
            await _send_task_action(msg.click, index)
        _require_access()
        _close_pending_follow(key[1])  # après un envoi incertain, ne pas renvoyer au redémarrage
        pending = _PendingConfirmation(shot, time.monotonic() + 120, run)
        COMPLETE_PENDING[key] = pending
        uploaded = await _send_task_action(CLIENT.send_file, DISTRIBUTOR_ID, shot)
        pending.upload_id = getattr(uploaded, "id", None)
        pending.sent = True
        pending.cleanup()
    except automation.UnconfirmedClick:
        COMPLETE_PENDING.pop(key, None)
        log.info("Abonnement non confirmé. Capture abandonnée.")
        return "skip"
    except Exception as error:
        COMPLETE_PENDING.pop(key, None)
        log.warning("Preuve non transmise (%s)", type(error).__name__)
        await report_owner(f"⚠️ Échec de l’envoi de la capture au distributeur.\n{key[2]}")
        return False
    await report_owner(f"📸 Capture envoyée au distributeur pour validation.\n{key[2]}")
    return True


async def execute_task(task: dict) -> None:
    _require_access()
    task["check_access"] = _require_access
    await automation.execute_task(task, cfg=CFG, base=BASE, screenshots=BASE / "screenshots",
                                  comment_db=DB_PATH, browser=RUN_BROWSER)


def _comment_allowed() -> bool:
    _require_access()
    return RUN_ACTIVE and "comment" in TASK_TYPES and not (DRY_RUN or STOP_REQUESTED)


async def _comment_report(text: str, photo: str | None = None) -> None:
    if CONTROLLER_ID and CLIENT is not None and not (CFG.get("_report_token") and CFG.get("_report_chat_id")):
        try:
            await _send_controller_notice(CLIENT, CONTROLLER_ID, text)
            return
        except Exception as error:
            log.warning("Rapport de commentaire non envoyé (%s)", type(error).__name__)
    await report_owner(text, photo=photo)


async def execute_and_validate(msg, url: str, action: str, *, single: bool, account=None,
                               comment_text: str | None = None, verify_follow: bool = False,
                               task_id: int | None = None) -> TaskResult:
    """Termine l’action dans le navigateur avant d’envoyer sa validation au distributeur."""
    _require_access()
    if DRY_RUN:
        raise RuntimeError("Exécution bloquée en lecture seule.")
    if action not in SMM_TASK_TYPES["all"]:
        return "skip"  # aucune tâche « visite » : seuls Like, Follow, Commentaire et Story existent
    follow = action == "follow"
    notify = _comment_report if action == "comment" else report_owner
    task = automation.make_task(url, action, cfg=CFG, account=account)
    try:
        if action == "comment":
            if not single or not comment_text or not _comment_allowed():
                return "failed"
            task.update(comment_text=comment_text, comment_allowed=_comment_allowed)
        task["verify_follow"] = verify_follow
        timeout = automation.task_timeout(CFG)
        await asyncio.wait_for(execute_task(task), timeout=timeout)
        _require_access()
        if task.get("skip_reason"):
            log.info("Action %s indisponible : %s", action, task["skip_reason"])
            return "skip"
        if action == "comment" and not task.get("comment_confirmed"):
            raise RuntimeError("Commentaire non confirmé. Vérifie la publication avant de continuer.")
    except Exception as error:
        reason = automation.failure_reason(error)
        log.warning("Tâche SMM en échec (%s)", type(error).__name__)
        title = "Tâche ignorée" if RUN_ACTIVE else "Échec"
        await notify(f"⚠️ [SMM] {title} · {automation.action_label(task)}\n{url}\n{reason}",
                     photo=task.get("screenshot"))
        return "failed"
    shot = task.get("screenshot")
    if task.get("requested"):
        await report_owner(f"⏳ [SMM] Demande envoyée, en attente d’accord.\n{url}\n"
                           "Aucune validation transmise au distributeur.", photo=shot)
        return "failed"
    if not single:
        await report_owner(f"ℹ️ [SMM] Plusieurs liens : validation manuelle nécessaire.\n{url}", photo=shot)
        return "failed"
    if follow:
        if not shot and (verify_follow or not RUN_ACTIVE or not RUN_BROWSER or not account):
            await report_owner(f"⚠️ [SMM] Capture manquante : abonnement non validé.\n{url}")
            return "failed"
        key = (DISTRIBUTOR_ID, msg.id, url)
        PENDING_PROOF[key] = (shot, time.monotonic() + 600, AUTOMATION_TASK)
        if _FOLLOW_ACTION_RE.search(comments.message_text(msg)):
            sent = await _send_proof(msg, key=key)
            return "proof" if sent is True else "skip" if sent == "skip" else "failed"

    index = None if follow else _button_index(msg, COMPLETE_WORDS)
    if index is None:
        allowed = tuple(word for word in VALIDATE_WORDS if not follow or word not in COMPLETE_WORDS)
        index = _button_index(msg, allowed)
    if index is not None:
        try:
            await _send_task_action(msg.click, index)
        except Exception as error:
            log.warning("Validation SMM impossible (%s)", type(error).__name__)
            await notify(f"⚠️ [SMM] Impossible de confirmer la validation. Cette tâche ne compte pas.\n{url}", photo=shot)
            return "failed"
    if follow:
        await report_owner(f"⏳ [SMM] Abonnement effectué. J’attends que SMM Kingdom demande la capture.\n{url}", photo=shot)
        return "proof"
    if index is None:
        message = ("Commentaire publié, mais le bouton de validation est introuvable." if action == "comment"
                   else "Impossible de choisir le bouton de validation. Cette tâche ne compte pas.")
        await notify(f"⚠️ [SMM] {message}\n{url}", photo=shot)
        return "failed"
    # Le commentaire peut avoir son clavier dans un second message.
    _mark_validated((DISTRIBUTOR_ID, task_id if task_id is not None else msg.id, url), action)
    _count_executed_task(action)
    if action != "comment":
        await report_owner(f"✅ [SMM] {action} effectué\n{url}\nValidation envoyée au distributeur.", photo=shot)
    return "next"


def _count_executed_task(action: str) -> None:
    """Comptabilise une tâche de la boucle ; l'objectif atteint arrête la série."""
    global RUN_DONE, RUN_ACTIVE
    if not RUN_ACTIVE:
        return
    RUN_COUNTS[action] += 1
    RUN_DONE = sum(RUN_COUNTS.values())
    if RUN_TARGET and RUN_DONE >= RUN_TARGET:
        RUN_ACTIVE = False


def _network_domain(network: str | None = None) -> str | None:
    name = NETWORK if network is None else network
    return next((d for d, label in SMM_AUTH_NETWORKS.items() if label.casefold() == name.casefold()), None)


def _domain_for_url(url: str) -> str | None:
    host = automation.web_host(url, secure=True)
    return next((d for d in SMM_AUTH_NETWORKS if automation._matches_domain(host, d)), None)


def _account_key_for(domain: str | None, candidate: str | None = None) -> str | None:
    """Un pseudo explicite ne doit jamais se rabattre sur un autre profil."""
    if not domain:
        return None
    profs = automation.profiles_for_domain(domain, CFG)
    wanted = _account_label_key(candidate) if candidate is not None else \
        _account_label_key(os.getenv("SMM_ACCOUNT_USERNAME", ""))
    if candidate is not None or wanted:
        for prof in profs:
            labels = {_account_label_key(str(prof.get(k) or ""))
                      for k in ("distributor_label", "label", "account", "username")}
            if wanted and wanted in labels:
                return automation.profile_key(prof)
        return None
    if not profs:
        return domain
    keys = [automation.profile_key(prof) for prof in profs]
    if SELECTED_ACCOUNT in keys:
        return SELECTED_ACCOUNT
    return keys[0] if len(keys) == 1 else None


async def on_message(msg, account=None) -> TaskResult | None:
    before = RUN_DONE
    try:
        return await _handle_message(msg, account)
    except Exception as error:
        log.warning("Message SMM ignoré (%s)", type(error).__name__)
        if RUN_DONE > before:
            return "next"  # Une notification peut échouer après la validation.
        if not RUN_ACTIVE or DRY_RUN or STOP_REQUESTED or getattr(msg, "out", False):
            return None
        if LAST_TASK and LAST_TASK[:2] == (DISTRIBUTOR_ID, getattr(msg, "id", None)):
            try:
                db_new_skip(msg.id, LAST_TASK[2], "")
            except sqlite3.Error as db_error:
                log.warning("Tâche ignorée non enregistrée (%s)", type(db_error).__name__)
            _discard_follow(msg.id)
            return await _skip_task(msg, "")
        return None


async def _handle_message(msg, account) -> TaskResult | None:
    global LAST_FINISHED, LAST_TASK, SELECTED_ACCOUNT
    _require_access()
    await _process_flagged([msg])
    if getattr(msg, "out", False) or comments.standalone_text(msg):
        return  # nos propres envois (navigation) : pas une tâche
    text = comments.message_text(msg) or getattr(msg, "caption", None) or ""
    urls = extract_task_urls(msg)
    if DRY_RUN:
        for url in urls:
            action = guess_action(text, url)
            if action in SMM_TASK_TYPES["all"] and db_new_task(msg.id, url, action):
                await report_owner(
                    f"🧪 [SMM dry-run] Tâche détectée (rien exécuté)\n{parse_reward(text)} {url}\n"
                    f"Action devinée : {action}")
        return
    for key, (_, expires, _) in list(PENDING_PROOF.items()):
        if time.monotonic() >= expires:
            del PENDING_PROOF[key]
    for key, pending in list(COMPLETE_PENDING.items()):
        if time.monotonic() >= pending.expires:
            del COMPLETE_PENDING[key]
    proof_saved = bool(_PROOF_SAVED_RE.search(text))
    if not urls and not proof_saved and _PROOF_WORDS.search(text):
        if PENDING_PROOF and _requests_proof(msg, text):
            sent = await _send_proof(msg)
            if sent is not True:
                return "failed"
        return
    if not urls and COMPLETE_PENDING and CLIENT is not None:
        index = _button_index(msg, COMPLETE_WORDS)
        if index is not None or proof_saved:
            reply = getattr(msg, "reply_to_msg_id", None)
            keys = [key for key in COMPLETE_PENDING if key[0] == DISTRIBUTOR_ID and key[1] < msg.id]
            if reply is None:
                key = LAST_TASK if keys == [LAST_TASK] else None
            else:
                key = next((k for k in keys if reply in (k[1], COMPLETE_PENDING[k].upload_id)), None)
            if key is not None:
                pending = COMPLETE_PENDING.pop(key)
                try:
                    if index is not None:
                        await _send_task_action(msg.click, index)
                    else:
                        await _send_task_action(CLIENT.send_message, DISTRIBUTOR_ID, "✅Completed")
                except Exception as error:
                    log.warning("Confirmation Follow non envoyée (%s)", type(error).__name__)
                    await report_owner(f"⚠️ Capture envoyée. Impossible de confirmer la réception de la validation finale.\n{key[2]}")
                    return "failed"
                _mark_validated(key, "follow")
                if pending.run is not None and pending.run is AUTOMATION_TASK:
                    _count_executed_task("follow")
                pending.confirmed = True
                pending.cleanup()
                await report_owner(f"✅ Abonnement confirmé auprès de SMM Kingdom.\n{key[2]}")
                return
    if STOP_REQUESTED:
        return  # preuve/Complet ci-dessus : fin d'une tâche déjà exécutée, toujours traités
    if not urls and AUTO_NAVIGATE and not RUN_ACTIVE and CLIENT is not None:
        if "choose social network" in text.casefold():
            await CLIENT.send_message(DISTRIBUTOR_ID, NETWORK.title())
            log.info("Navigation auto : réseau %s choisi", NETWORK)
            return
        if _is_account_prompt(msg) and "from the list" not in text.casefold():
            labels = _account_buttons(msg)
            domain = _network_domain()
            if labels:
                async with TASK_LOCK:
                    profiles = await _rotation_profiles(domain)
                accounts = _matching_accounts(labels, profiles, domain)
                if len(accounts) == 1 and not (RUN_ACTIVE or STOP_REQUESTED):
                    label = accounts[0]
                    SELECTED_ACCOUNT = profiles[_account_label_key(label)]
                    await CLIENT.send_message(DISTRIBUTOR_ID, label)
                    log.info("Navigation auto : compte choisi")
                    return
    if urls:
        if RUN_ACTIVE and account is None and SELECTED_ACCOUNT is None:
            return  # le compte du nouvel enchaînement n’a pas encore été sélectionné
        # Telethon traite les messages en parallèle ; seules les tâches utilisent le navigateur.
        if LAST_TASK is None or msg.id > LAST_TASK[1]:
            LAST_TASK = (DISTRIBUTOR_ID, msg.id, urls[-1])
        async with TASK_LOCK:
            _require_access()
            if STOP_REQUESTED or (RUN_ACTIVE and RUN_TARGET and RUN_DONE >= RUN_TARGET):
                return
            for url in urls:
                action = guess_action(text, url)
                if action == "comment" and not RUN_ACTIVE:
                    return
                if action not in TASK_TYPES or (RUN_ACTIVE and len(urls) != 1):
                    if not db_new_skip(msg.id, url, action):
                        return
                    if len(urls) != 1:
                        log.warning("Tâche ignorée car plusieurs liens sont possibles.")
                    return await _skip_task(msg, action)
                domain = _domain_for_url(url)
                selected = account or _account_key_for(domain)
                if domain == "instagram.com" and not selected:
                    continue
                verify_follow = not db_new_task(msg.id, url, action, record=False)
                if verify_follow:
                    key = (DISTRIBUTOR_ID, msg.id, url)
                    if (not RUN_ACTIVE or action != "follow" or not selected or key != LAST_TASK
                            or key in PENDING_PROOF or key in COMPLETE_PENDING or _pending_account(key) != selected):
                        continue
                await automation.wait_between_tasks(LAST_FINISHED, CFG)
                _require_access()
                if STOP_REQUESTED:
                    return
                comment_text, validation_message, text_message = None, msg, msg
                if action == "comment":
                    if comments.post_id(url) and not getattr(msg, "fwd_from", None):
                        comment_text, text_message = await comments.read_task_text(
                            CLIENT, DISTRIBUTOR_ENTITY or DISTRIBUTOR_ID, msg, allowed=_comment_allowed)
                    if not _comment_allowed():
                        return
                    if not comment_text:
                        log.warning("Commentaire ignoré car le texte ou la publication est ambigu.")
                        if db_new_skip(msg.id, url, action):
                            return await _skip_task(msg, action)
                        return
                    if _button_index(msg, VALIDATE_WORDS) is None:
                        validation_message = text_message
                if verify_follow or db_new_task(msg.id, url, action, account=selected if RUN_ACTIVE else None):
                    result = await execute_and_validate(
                        validation_message, url, action, single=len(urls) == 1,
                        account=selected, comment_text=comment_text, verify_follow=verify_follow, task_id=msg.id)
                    LAST_FINISHED = time.monotonic()
                    if result == "skip" or (result == "failed" and RUN_ACTIVE):
                        return await _skip_task(msg, action, text_message)
                    if len(urls) == 1:
                        return result


def _note_flood_wait(seconds) -> None:
    global POLL_INTERVAL
    POLL_INTERVAL = min(5.0, max(POLL_INTERVAL * 1.5, float(seconds or 0) / 2))


def _note_poll_duration(elapsed: float) -> None:
    global POLL_INTERVAL
    if elapsed >= 2.5:
        _note_flood_wait(elapsed)
    else:
        POLL_INTERVAL = max(1.0, POLL_INTERVAL * 0.9)


async def _sleep_poll(seconds: float) -> None:
    remaining = max(0.0, float(seconds))
    while remaining > 0 and not STOP_REQUESTED:
        step = min(0.5, remaining)
        await asyncio.sleep(step)
        remaining -= step


async def _history_messages(client, entity, limit):
    """Lecture d'historique espacée et adaptée si Telegram impose une attente."""
    global LAST_HISTORY_CALL
    from telethon.errors import FloodWaitError

    while True:
        if LAST_HISTORY_CALL and POLL_INTERVAL > 1.0:
            wait = POLL_INTERVAL - (time.monotonic() - LAST_HISTORY_CALL)
            if wait > 0:
                await _sleep_poll(wait)
        started = time.monotonic()
        LAST_HISTORY_CALL = started
        try:
            timeout = min(20.0, automation.task_timeout(CFG))
            messages = await asyncio.wait_for(client.get_messages(entity, limit=limit), timeout=timeout)
        except FloodWaitError as error:
            LAST_HISTORY_CALL = time.monotonic()
            _note_flood_wait(error.seconds)
            await _sleep_poll(max(1.0, float(error.seconds)))
            if STOP_REQUESTED:
                raise
            continue
        finished = time.monotonic()
        _note_poll_duration(finished - started)
        LAST_HISTORY_CALL = finished
        return messages


async def send_and_wait(client, entity, text: str, timeout: float = 20, interval: float = 2) -> list:
    """Envoie un texte (= clic sur un bouton de réponse) et attend la réponse."""
    _require_access()
    if DRY_RUN:
        raise RuntimeError("Envoi bloqué en lecture seule.")
    if RUN_ACTIVE and STOP_REQUESTED:
        return []
    msgs = await _history_messages(client, entity, 1)
    _require_access()
    if RUN_ACTIVE and STOP_REQUESTED:
        return []
    before = msgs[0].id if msgs else 0
    await asyncio.wait_for(client.send_message(entity, text), timeout=automation.task_timeout(CFG))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if RUN_ACTIVE and STOP_REQUESTED:
            return []
        msgs = await _history_messages(client, entity, 5)
        new = [m for m in msgs if getattr(m, "id", 0) > before and not getattr(m, "out", False)
               and not _COMPLETION_RECEIPT_RE.match(comments.message_text(m))]
        if new:
            if RUN_ACTIVE and all(getattr(m, "photo", None) and not comments.message_text(m).strip()
                                  and not getattr(m, "buttons", None) for m in new):
                raise RuntimeError("SMM Kingdom a répondu par une image seule. Nouvelle lecture nécessaire.")
            return list(reversed(new))
        await _sleep_poll(POLL_INTERVAL if POLL_INTERVAL > 1.0 else float(interval))
    return []


async def test_click(client, entity, timeout: float = 20, interval: float = 2) -> list:
    """Test réel du clic SMM : envoyer « 📝Tasks📝 » (= toucher le bouton du bas)."""
    return await send_and_wait(client, entity, "📝Tasks📝", timeout, interval)


_NO_AVAILABLE_ACCOUNT = "Aucun compte Instagram disponible."
_ACCOUNT_PROMPT_RE = re.compile(
    r"\b(?:give us your profile(?:['’]s)? username|"
    r"(?:choose|select|choisi\w*|sélection\w*) [^\n]*(?:account|compte))\b", re.I)
_ACCOUNT_LABEL_RE = re.compile(r"@?[A-Za-z0-9_.-]+")
_ACCOUNT_LINE_RE = re.compile(r"[✅💎]\s*@?([\w.\-]+)|@?([\w.\-]+)\s*\(?/remove_\d+\)?")


def _is_account_prompt(msg) -> bool:
    return bool(_ACCOUNT_PROMPT_RE.search(comments.message_text(msg)))


def _account_label_key(label: str) -> str:
    return label.strip().lstrip("@").casefold()


def _account_buttons(msg) -> list[str]:
    """Libellés exacts du clavier de comptes, hors boutons de navigation."""
    labels = [(getattr(button, "text", "") or "").strip()
              for button in _flatten_buttons(msg) if not getattr(button, "url", None)]
    return [label for label in labels if _ACCOUNT_LABEL_RE.fullmatch(label)
            and label.casefold() not in ("back", "retour", "vip", "transfer")]


async def _rotation_profiles(domain: str | None) -> dict[str, str]:
    """Associe les pseudos du distributeur aux profils navigateur locaux."""
    if not domain:
        return {}
    forced = _account_label_key(os.getenv("SMM_ACCOUNT_USERNAME", ""))
    labels: dict[str, str] = {}
    for prof in automation.profiles_for_domain(domain, CFG):
        label = str(prof.get("distributor_label") or "").strip()
        if domain == "instagram.com" and (prof.get("user_data_dir") or prof.get("cookies_file")):
            if label:
                if not automation.profile_session_cookie_names(prof, BASE):
                    continue
            else:
                try:
                    label = await automation.instagram_username(prof, cfg=CFG, base=BASE)
                except Exception as error:
                    log.warning("Pseudo Instagram indisponible (%s)", type(error).__name__)
                if not label:
                    continue
        if not label:
            label = next((str(prof[key]).strip() for key in ("label", "account", "username")
                          if str(prof.get(key) or "").strip()), "")
        key = _account_label_key(label)
        if key and (not forced or key == forced):
            labels.setdefault(key, automation.profile_key(prof))
            if forced:
                break
    return labels


def _remember_flagged(messages) -> dict[str, tuple[int, str]]:
    """Traiter les alertes et les commandes de résolution dans l’ordre chronologique."""
    active = {}
    for msg in sorted(messages or (), key=lambda item: getattr(item, "id", 0)):
        text = comments.message_text(msg)
        if getattr(msg, "out", False):
            for pseudo in re.findall(r"/fix_([\w.\-]+)", text, re.I):
                key = pseudo.casefold()
                FLAGGED_ACCOUNTS.discard(key)
                active.pop(key, None)
        elif (pseudo := flagged_account(text)):
            FLAGGED_ACCOUNTS.add(pseudo)
            active[pseudo] = (getattr(msg, "id", 0), text)
    return active


async def _process_flagged(messages) -> None:
    active = _remember_flagged(messages)
    for pseudo, (message_id, text) in active.items():
        key = pseudo, message_id
        if key not in FLAGGED_REPORTED:
            FLAGGED_REPORTED.add(key)
            await report_owner(f"⚠️ [SMM] Compte signalé par SMM Kingdom : @{pseudo}\n{text.strip()}")
    if not RUN_ACTIVE or DRY_RUN or CLIENT is None or not (DISTRIBUTOR_ENTITY or DISTRIBUTOR_ID):
        return
    for pseudo, (message_id, _text) in active.items():
        key = pseudo, message_id
        if key in AUTO_FIX_SENT:
            FLAGGED_ACCOUNTS.discard(pseudo)
            continue
        _require_access()
        AUTO_FIX_SENT.add(key)
        try:
            await CLIENT.send_message(DISTRIBUTOR_ENTITY or DISTRIBUTOR_ID, f"/fix_{pseudo}")
        except Exception as error:
            AUTO_FIX_SENT.discard(key)
            log.warning("Commande de résolution non envoyée (%s)", type(error).__name__)
            continue
        FLAGGED_ACCOUNTS.discard(pseudo)
        log.info("Commande de résolution envoyée.")


def _detected_distributor_accounts(messages, domain: str) -> list[str]:
    """Comptes déjà enregistrés chez le distributeur pour ce réseau.

    Lus dans le menu Tasks (étape 1) : section du réseau, lignes
    « 💎 pseudo /remove_… » ou « ✅ pseudo (/remove_…) ».
    """
    headings = {label.casefold(): dom for dom, label in SMM_AUTH_NETWORKS.items()}
    found: dict[str, str] = {}
    current = None
    for msg in messages or []:
        for raw in comments.message_text(msg).splitlines():
            line = raw.strip()
            heading = headings.get(line.rstrip(":").strip().casefold())
            if heading:
                current = heading
                continue
            if "choose social network" in line.casefold():
                current = None
                continue
            if current == domain:
                match = _ACCOUNT_LINE_RE.search(line)
                if match:
                    pseudo = (match.group(1) or match.group(2) or "").strip().lstrip("@")
                    if pseudo:
                        found.setdefault(pseudo.casefold(), pseudo)
    return list(found.values())


def _matching_accounts(labels, profiles, domain) -> list[str]:
    if domain != "instagram.com":
        return []
    matches = {}
    for label in labels:
        key = _account_label_key(label)
        if profiles.get(key) and key not in FLAGGED_ACCOUNTS:
            matches.setdefault(key, label)
    return list(matches.values())


def _resume_follow(recent, profiles):
    """Une relance du menu ou une image sans légende peut masquer le Follow encore ouvert."""
    reminder = False
    for i, msg in enumerate(recent):  # du plus récent au plus ancien
        text = comments.message_text(msg).strip()
        if getattr(msg, "out", False):
            if text in ("📝Tasks📝", "Instagram"):
                continue
            break
        urls = extract_task_urls(msg)
        if not urls and ((not text and getattr(msg, "photo", None)) or _requests_proof(msg, text)):
            reminder = True
            continue
        if len(urls) == 1 and _FOLLOW_ACTION_RE.search(text):
            key = (DISTRIBUTOR_ID, msg.id, urls[0])
            if key in PENDING_PROOF or key in COMPLETE_PENDING:
                return None
            account = _pending_account(key)
            if account:
                for label, profile in profiles.items():
                    if profile == account:
                        return msg, label
                return msg, None  # Le profil enregistré n’est plus connecté.
            if reminder and not db_new_task(msg.id, urls[0], "follow", record=False):
                return None  # Rappel tardif d’une tâche déjà validée ou ignorée.
            # Tâche arrivée entre deux lectures : le pseudo envoyé juste avant doit être identifiable.
            if reminder and i + 1 < len(recent) and getattr(recent[i + 1], "out", False):
                label = _account_label_key(comments.message_text(recent[i + 1]))
                if label in profiles and db_new_task(msg.id, urls[0], "follow", account=profiles[label]):
                    return msg, label
            if reminder and db_new_skip(msg.id, urls[0], "follow"):
                return msg, None
        break
    return None


async def _navigate(client, entity, network: str, timeout: float, interval: float, exclude_labels,
                    profiles=None, previous_candidates=()):
    global SELECTED_ACCOUNT
    if DRY_RUN:
        raise RuntimeError("Envoi bloqué en lecture seule.")
    domain = _network_domain(network)
    if profiles is None:
        profiles = await _rotation_profiles(domain)
    recent = await _history_messages(client, entity, 12)
    await _process_flagged(recent)
    if RUN_ACTIVE and domain == "instagram.com" and "follow" in TASK_TYPES:
        pending = _resume_follow(recent, profiles)
        if pending:
            msg, label = pending
            if label is None:
                SELECTED_ACCOUNT = None
                log.warning("Abonnement ignoré. Aucun compte connecté ne correspond au rappel.")
                if await _skip_task(msg, "follow") != "skip":
                    _discard_follow(msg.id)
                return ([], [], []), "", list(previous_candidates)
            SELECTED_ACCOUNT = profiles[label]
            return ([], [], [msg]), label, list(previous_candidates)
    incoming = [msg for msg in recent if not getattr(msg, "out", False)]
    if RUN_ACTIVE and SELECTED_ACCOUNT and LAST_TASK:
        queued = [msg for msg in reversed(incoming) if msg.id > LAST_TASK[1] and extract_task_urls(msg)]
        if queued:
            return ([], [], queued), "", []
    SELECTED_ACCOUNT = None
    step1, step2 = [], []
    current_network = None
    latest_status = (distributor_account_status(comments.message_text(incoming[0]))
                     if RUN_ACTIVE and previous_candidates and incoming else None)
    if latest_status == "review":
        current_network = domain
    elif incoming and _is_account_prompt(incoming[0]):
        for msg in incoming:
            if not _is_account_prompt(msg):
                if "choose social network" in comments.message_text(msg).casefold():
                    step1 = [msg]
                break
            step2.append(msg)
        step2.reverse()
        current_network = next((d for msg in recent if getattr(msg, "out", False)
                                and (d := _network_domain(comments.message_text(msg).strip()))), None)
        if current_network and current_network != domain:
            return (step1, step2, []), "", []
    else:
        if latest_status != "empty":
            step1 = await test_click(client, entity, timeout, interval)
        if step1 and _is_account_prompt(step1[-1]):
            step1, step2 = [], step1
        elif step1 or latest_status == "empty":
            step2 = await send_and_wait(client, entity, network.title(), timeout, interval)
            current_network = domain

    await _process_flagged(step1 + step2)
    detected = _detected_distributor_accounts(step1, domain)
    buttons = next((labels for msg in reversed(step2) if (labels := _account_buttons(msg))), [])
    available = buttons or detected
    if latest_status == "review" or (latest_status == "empty" and not step2):
        available = list(previous_candidates)
    if (not step1 and not available and domain == current_network == "instagram.com"
            and step2 and _is_account_prompt(step2[-1])):
        # Le clavier de réponse peut rester actif sans être joint au nouveau message.
        available = list(previous_candidates)
    candidates = _matching_accounts(available, profiles, domain)
    excluded = {_account_label_key(label) for label in exclude_labels}
    if RUN_ACTIVE and len(candidates) > 1:
        if not excluded:
            random.shuffle(candidates)
        else:
            # Le distributeur peut renvoyer son ordre initial à chaque sélection.
            order = {_account_label_key(label): i for i, label in enumerate(previous_candidates)}
            candidates.sort(key=lambda label: order.get(_account_label_key(label), len(order)))
    remaining = [label for label in candidates if _account_label_key(label) not in excluded]
    if latest_status == "review" and len(remaining) > 1:
        latest_text = comments.message_text(incoming[0])
        remaining = [label for label in remaining if not distributor_account_status(latest_text, label)]
    account = remaining[0] if remaining else ""
    step3 = []
    if account and not STOP_REQUESTED:
        SELECTED_ACCOUNT = profiles[_account_label_key(account)]
        step3 = await send_and_wait(client, entity, account, timeout, interval)
    return (step1, step2, step3), account, candidates


async def test_navigation(client, entity, network: str, timeout: float = 20, interval: float = 2,
                          exclude_labels=()):
    """Navigation complète : Tasks -> réseau -> choix du compte -> étape suivante."""
    steps, _, _ = await _navigate(client, entity, network, timeout, interval, exclude_labels)
    return steps


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    if value in ("1", "true", "yes", "oui"):
        return True
    if value in ("0", "false", "no", "non"):
        return False
    return default


def _distributor_target():
    """Distributeur figé en dur pour cette installation : pas de réglage .env."""
    return DEFAULT_DISTRIBUTOR_USERNAME


async def resolve_distributor(client, target, *, hint: str = ""):
    """Résout le distributeur : direct si possible, sinon via les dialogues
    existants (un ID numérique seul n'a pas l'access hash requis)."""
    direct_error = None
    try:
        return await client.get_entity(target)
    except Exception as error:
        direct_error = error
    dialogs = await client.get_dialogs(limit=300)
    for d in dialogs:
        ent = d.entity
        if isinstance(target, int) and getattr(ent, "id", None) == target:
            return ent
        if isinstance(target, str) and (getattr(ent, "username", "") or "").lower() == target.lower():
            return ent
    label = f"ID {target}" if isinstance(target, int) else f"@{target}"
    if not hint:
        hint = "Ouvre sa conversation dans Telegram puis relance le compagnon."
    raise RuntimeError(f"Distributeur {label} introuvable ({direct_error}). {hint}")


async def resolve_controller(client, distributor_id: int):
    """DemondraBot figé en dur pour cette installation : pas de réglage .env."""
    peer = await resolve_distributor(
        client, "DemondraBot",
        hint="Ouvre la conversation avec @DemondraBot dans Telegram puis relance le compagnon.")
    if (not getattr(peer, "bot", False) or peer.id == distributor_id or
            peer.id != DEFAULT_CONTROLLER_ID):
        raise RuntimeError("Le bot de commande ne correspond pas à l’identifiant attendu.")
    return peer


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
    if SHUTDOWN_TASK is None:
        await _send_companion_payload(client, controller, SMM_REPORT_PREFIX + text)


async def _shutdown_companion(controller: int, *, remove_session: bool) -> bool:
    reply = "🔌 Compagnon arrêté. Session Telegram conservée sur cet appareil."
    if remove_session:
        reply = ("🗑 Le compagnon s’arrête pour retirer le compte local.\n"
                 "Attends la confirmation dans le terminal, puis relance python -m smm pour te connecter.")
    try:
        await _send_companion_payload(CLIENT, controller, SMM_OFFLINE_PREFIX)
        await _send_companion_payload(CLIENT, controller, SMM_REPORT_PREFIX + reply)
    except Exception as error:
        log.warning("Arrêt du compagnon non signalé (%s)", type(error).__name__)
    finally:
        await CLIENT.disconnect()
    return remove_session


async def _report_distributor_missing(client, target: str | int) -> None:
    """Fait relayer par DemondraBot le résultat de la recherche du distributeur."""
    if isinstance(target, int):
        message = ("❌ Je n’ai pas retrouvé le bot de tâches SMM avec l’identifiant configuré.\n"
                   "Ouvre sa conversation sur ce compte Telegram, puis relance le compagnon.")
    else:
        label = "le bot de tâches SMM configuré"
        if target.casefold() == DEFAULT_DISTRIBUTOR_USERNAME.casefold():
            label = f"@{DEFAULT_DISTRIBUTOR_USERNAME}"
        message = (f"❌ Je n’ai pas trouvé {label} sur Telegram.\n"
                   "Vérifie son nom d’utilisateur, puis relance le compagnon.")
    try:
        controller = await resolve_controller(client, -1)
        await _send_controller_notice(client, controller.id, message)
    except Exception as error:
        log.warning("Signalement du distributeur introuvable impossible (%s)", type(error).__name__)


def load_settings(base: Path, *, legacy: bool = False) -> dict:
    load_env(base)
    cfg = load_config(base, fallback=None if legacy else CONFIG_EXAMPLE)
    token = os.getenv("SMM_REPORT_BOT_TOKEN", "").strip()
    chat_id = os.getenv("SMM_REPORT_CHAT_ID", "").strip()
    if legacy:
        token = token or os.getenv("BOT_TOKEN", "")
        chat_id = chat_id or os.getenv("OWNER_ID", "")
    try:
        cfg["_report_chat_id"] = int(chat_id or 0)
    except ValueError:
        raise SystemExit("SMM_REPORT_CHAT_ID doit être un identifiant numérique.") from None
    cfg["_report_token"] = token
    return cfg


async def main(base: Path | None = None, *, legacy: bool = False) -> None:
    global BASE, DB_PATH, CFG, CLIENT, CONTROLLER_ID, DRY_RUN, AUTO_NAVIGATE
    global SHUTDOWN_TASK
    BASE = base if base is not None else CONFIG_EXAMPLE.parent
    CONTROLLER_ID = None
    SHUTDOWN_TASK = None
    DB_PATH = BASE / "smm_tasks.db"
    configure_console()
    console = logging.StreamHandler()
    console.addFilter(lambda record: not (
        record.name == "telethon.client.users" and record.levelno == logging.INFO
        and re.fullmatch(r"Sleeping (?:early )?for .+ flood wait", record.getMessage())
    ))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[console])
    logging.getLogger("httpx").setLevel(logging.WARNING)
    CFG = load_settings(BASE, legacy=legacy)
    if "--login" in sys.argv:
        arg = sys.argv.index("--login") + 1
        if arg >= len(sys.argv):
            raise SystemExit("Usage : python -m smm --login <domaine>")
        await automation.manual_login(sys.argv[arg], cfg=CFG, base=BASE)
        return
    api_id = os.getenv("TELEGRAM_API_ID", "") or DEFAULT_TELEGRAM_API_ID
    api_hash = os.getenv("TELEGRAM_API_HASH", "") or DEFAULT_TELEGRAM_API_HASH
    target = _distributor_target()
    if not api_id or not api_hash:
        raise SystemExit("Identifiants Telegram intégrés absents du code du compagnon.")
    DRY_RUN = _env_bool("SMM_DRY_RUN", False)  # réel par défaut : la commande seule suffit, SMM_DRY_RUN=true réactive la lecture seule
    AUTO_NAVIGATE = not DRY_RUN and _env_bool("SMM_AUTO_NAVIGATE", False)
    if DRY_RUN and ("--test-nav" in sys.argv or "--test-click" in sys.argv):
        raise SystemExit("Ces options utilisent Telegram en direct. Le compagnon est en mode test.")
    db_init_seen()
    try:
        from telethon import TelegramClient
    except ImportError as e:
        raise SystemExit("Telethon introuvable : pip install telethon") from e
    session_file = BASE / "smm_session.session"
    CLIENT = TelegramClient(str(session_file), int(api_id), api_hash)
    print("📱 Connexion à TON compte Telegram : entre ton numéro international,")
    print("   puis saisis dans ce terminal le code reçu dans ton application Telegram.")
    print("   Une session existante sera réutilisée. N’envoie jamais ton code à un bot.")
    print("   La session sera sauvegardée localement (smm_session) et révocable dans Telegram.")
    try:
        await CLIENT.start()  # Téléphone, code et éventuel mot de passe saisis localement.
        try:
            entity = await resolve_distributor(CLIENT, target)
        except RuntimeError as error:
            await _report_distributor_missing(CLIENT, target)
            raise SystemExit(f"❌ {error}") from None
        if not getattr(entity, "bot", False):
            raise SystemExit("L'identifiant configuré ne correspond pas à un bot Telegram.")
        await listen(entity)
    finally:
        if SHUTDOWN_TASK is not None:
            if await SHUTDOWN_TASK:
                try:
                    for suffix in ("", "-journal", "-wal", "-shm"):
                        session_file.with_suffix(".session" + suffix).unlink(missing_ok=True)
                except OSError:
                    raise SystemExit("Impossible de supprimer la session Telegram locale. "
                                     "Vérifie qu’aucun autre compagnon ne l’utilise.") from None
                print("🗑 Session Telegram supprimée. Relance python -m smm pour te connecter.")
        else:
            await CLIENT.disconnect()


async def _wait_for_session(page, prof: dict, timeout: float, interval: float = 2.0) -> str:
    """Attend la connexion manuelle dans la fenêtre locale : 'ok', 'closed' ou 'timeout'."""
    deadline = time.monotonic() + timeout
    while True:
        if await automation._session_cookie_names(page, prof):
            return "ok"
        if getattr(page, "is_closed", lambda: False)():
            return "closed"
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return "timeout"
        await asyncio.sleep(min(interval, remaining))


async def _open_auth_window(prof: dict) -> str:
    """Ouvre une fenêtre visible sur l'appareil de l'utilisateur et attend sa connexion."""
    launch_kw = automation._launch_kw(CFG, headless=False)
    from playwright.async_api import async_playwright

    data_dir = prof.get("user_data_dir") or f"sessions/{prof['domain'].split('.')[0]}"
    async with async_playwright() as pw:
        ctx = await pw.chromium.launch_persistent_context(
            str(BASE / data_dir), **launch_kw, **automation._context_kw(CFG)
        )
        try:
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            await page.goto(prof.get("url") or f"https://{prof['domain']}",
                            wait_until="domcontentloaded", timeout=60000)
            return await _wait_for_session(page, prof, float(CFG.get("auth_timeout_seconds", 300)))
        finally:
            try:
                await ctx.close()  # enregistre les cookies de session dans le profil local
            except Exception:
                pass


def connected_accounts() -> list[str]:
    """Clés des profils locaux avec session (cookies jamais lus), multi-comptes inclus."""
    return [automation.profile_key(prof) for prof in CFG.get("logins", [])
            if automation.profile_session_cookie_names(prof, BASE)]


def connected_networks() -> list[str]:
    """Réseaux dont au moins un profil local contient une session."""
    connected = set(connected_accounts())
    return [domain for domain in SMM_AUTH_NETWORKS
            if domain in connected or any(k.startswith(domain + ":") for k in connected)]


def _account_rows(domains=None) -> list[tuple[str, str, bool]]:
    """Comptes locaux, sans le profil modèle tant qu'il n'a pas de session."""
    connected = set(connected_accounts() if domains is None else domains)
    rows = []
    for domain, label in SMM_AUTH_NETWORKS.items():
        profs = automation.profiles_for_domain(domain, CFG)
        if not profs and domain in connected:
            rows.append((domain, label, True))
        for prof in profs:
            key = automation.profile_key(prof)
            display = automation.profile_display(prof, label)
            if display != label or key in connected:
                rows.append((key, display, key in connected))
    return rows


def _account_lines(rows) -> list[str]:
    return account_status_lines((label, connected) for _key, label, connected in rows)


def networks_state(domains=None) -> str:
    """État des authentifications par compte : Telegram puis chaque profil configuré."""
    return "\n".join(_account_lines(_account_rows(domains)))


def _companion_state(connected=None):
    """Même liste de profils pour la synchronisation et le statut affiché."""
    rows = _account_rows(connected)
    mode = "Lecture seule" if DRY_RUN else "Exécution réelle"
    lines = [f"Écoute active · {mode}"]
    if (RUN_ACTIVE or TASK_TYPES != SMM_TASK_TYPES["both"]) and (label := TASK_TYPE_LABELS.get(TASK_TYPES)):
        lines.append(f"Tâches : {label}")
    if RUN_TARGET:
        etat = "en cours" if RUN_ACTIVE else "terminée" if RUN_DONE >= RUN_TARGET else "arrêtée"
        lines.append(f"Automatisation : {etat} · {RUN_DONE}/{RUN_TARGET}")
    elif RUN_ACTIVE or RUN_DONE:
        etat = "en cours" if RUN_ACTIVE else "arrêtée"
        lines.append(f"Automatisation sans limite : {etat} · {RUN_DONE} tâche{'s' if RUN_DONE > 1 else ''}")
    if rows and all(online for _, _, online in rows):
        lines.append("Tous tes réseaux sont connectés sur cet appareil.")
    elif rows:
        lines.append("Pour reconnecter un compte, touche 🔐 Authentification puis son pseudo.")
    else:
        lines.append("Pour connecter Instagram, touche 🔐 Authentification puis ➕ Ajouter un compte Instagram.")
    return rows, lines


async def _send_state_sync(controller: int, *, state=None) -> None:
    """Synchronise silencieusement l'état complet : DemondraBot le stocke et répond seul ensuite."""
    if SHUTDOWN_TASK is not None:
        return
    try:
        rows, detail = state if state is not None else _companion_state()
        payload = companion_state_payload(rows, detail, running=RUN_ACTIVE and not STOP_REQUESTED)
        await _send_companion_payload(CLIENT, controller, payload)
    except Exception as error:
        log.warning("Synchro d'état du compagnon impossible (%s)", type(error).__name__)


AUTH_MESSAGES = {
    "ok": "✅ {label} connecté sur cet appareil. Session enregistrée localement.",
    "timeout": "⌛ Connexion {label} non terminée dans le délai. Relance 🔐 Authentification "
               "ou utilise : python -m smm --login {domain}",
    "closed": "⚠️ Fenêtre {label} fermée avant la confirmation de connexion. Relance 🔐 Authentification.",
    "error": "⚠️ Impossible d’ouvrir la fenêtre {label} sur cet appareil. Dans le terminal du compagnon : "
             "python -m smm --login {domain}",
    "save_error": "⚠️ Impossible d’enregistrer {label} dans config.json. "
                  "Vérifie l’espace libre et les droits d’écriture du dossier, puis relance 🔐 Authentification.",
}


async def _run_auth(prof: dict, label: str, controller: int, created: bool = False) -> None:
    domain = prof["domain"]
    key = automation.profile_key(prof)
    try:
        outcome = await _open_auth_window(prof)
    except Exception as error:
        log.warning("Connexion %s impossible (%s)", domain, type(error).__name__)
        outcome = "error"
    if outcome not in AUTH_MESSAGES:
        outcome = "error"
    if outcome == "ok":
        try:
            detected = await automation.rename_generic_instagram_profile(prof, cfg=CFG, base=BASE)
            if created:
                automation.save_instagram_profile(prof, cfg=CFG, base=BASE)
            if detected:
                key = automation.profile_key(prof)
                label = f"Instagram @{detected}"
        except OSError as error:
            log.warning("Enregistrement du profil impossible (%s)", type(error).__name__)
            outcome = "save_error"
    message = AUTH_MESSAGES[outcome].format(label=label, domain=key)
    state = None
    if outcome == "ok":
        state = _companion_state([*connected_accounts(), key])
        message += "\n" + "\n".join(_account_lines(state[0]))
    try:
        if state is not None:
            await _send_state_sync(controller, state=state)
        await _send_controller_notice(CLIENT, controller, message)
    except Exception as error:
        log.warning("Réponse d’authentification non envoyée (%s)", type(error).__name__)


async def start_auth(domain: str, label: str, controller: int, account=None) -> None:
    """Connexion manuelle sur CET appareil, déclenchée uniquement par le bot vérifié."""
    global AUTH_TASK
    prof = automation.find_login_profile(domain, CFG, account=account)
    created = False
    if not prof and domain == "instagram.com" and account:
        try:
            prof = automation.ensure_instagram_profile(account, cfg=CFG, base=BASE, persist=False)
            created = True
            if automation.profile_session_cookie_names(prof, BASE):
                automation.save_instagram_profile(prof, cfg=CFG, base=BASE)
                created = False
        except OSError as error:
            log.warning("Enregistrement du profil impossible (%s)", type(error).__name__)
            return await _send_controller_notice(CLIENT, controller, AUTH_MESSAGES["save_error"].format(label=label))
        except (RuntimeError, ValueError) as error:
            log.warning("Création du profil Instagram impossible (%s)", type(error).__name__)
    if not prof:
        await _send_controller_notice(
            CLIENT, controller, f"❌ Profil {label} introuvable dans la config de cet appareil.")
        return
    connected = connected_accounts()
    key = automation.profile_key(prof)
    if key in connected:
        # Même logique que côté admin : déjà connecté, pas de fenêtre inutile.
        await _send_controller_notice(
            CLIENT, controller,
            f"✅ {label} est déjà connecté sur cet appareil.\n"
            f"Aucune connexion nécessaire. Pour changer de compte, lance dans le terminal du compagnon : "
            f"python -m smm --login {key}\n" + networks_state(connected))
        return
    if AUTH_TASK is not None and not AUTH_TASK.done():
        await _send_controller_notice(
            CLIENT, controller, "⏳ Une connexion est déjà en cours sur cet appareil. Termine-la d’abord.")
        return
    if RUN_ACTIVE or TASK_LOCK.locked():
        await _send_controller_notice(
            CLIENT, controller,
            "⏳ Une tâche SMM ou une automatisation est en cours. Attends la fin ou touche Stop avant de te connecter.")
        return
    # Réserver la connexion avant le premier envoi : Telethon traite les commandes en parallèle.
    AUTH_TASK = asyncio.current_task()
    try:
        await _send_controller_notice(
            CLIENT, controller,
            f"🌐 Ouverture de la fenêtre {label} sur ton appareil…\n"
            "Connecte-toi dans la fenêtre. Ne saisis jamais ton mot de passe dans Telegram.")
    finally:
        AUTH_TASK = None
    _require_access()
    if SHUTDOWN_TASK is None:
        AUTH_TASK = asyncio.create_task(_run_auth(prof, label, controller, created=created))


async def _task_replies(entity, after: int, before_proof: int | None) -> list | None:
    """Attend la tâche suivante ou l’annonce de fin, sans renvoyer le menu Tasks."""
    deadline = time.monotonic() + (120 if before_proof is not None else 20)
    tasks = []
    no_tasks = False
    while not STOP_REQUESTED and (not RUN_TARGET or RUN_DONE < RUN_TARGET) \
            and time.monotonic() < deadline:
        recent = await _history_messages(CLIENT, entity, 12)
        proof_failed = False
        for msg in reversed(recent):
            if getattr(msg, "out", False) or msg.id <= after:
                continue
            after = msg.id
            if extract_task_urls(msg):
                tasks.append(msg)
            else:
                no_tasks = no_tasks or bool(distributor_account_status(comments.message_text(msg)))
                if await on_message(msg) == "failed":
                    proof_failed = True
        if before_proof is not None and proof_failed:
            return tasks
        if (tasks or no_tasks) and (before_proof is None or RUN_DONE > before_proof):
            return tasks
        if not RUN_TARGET or RUN_DONE < RUN_TARGET:
            await _sleep_poll(POLL_INTERVAL)
    return tasks or None


async def _wait_while_running(seconds: int) -> None:
    """Laisser Stop interrompre une pause sans annuler une tâche en cours."""
    deadline = time.monotonic() + seconds
    while RUN_ACTIVE and not STOP_REQUESTED and (remaining := deadline - time.monotonic()) > 0:
        await asyncio.sleep(min(0.5, remaining))


async def _next_replies(entity, message_id: int, before_proof: int | None) -> list:
    try:
        return await _task_replies(entity, message_id, before_proof) or []
    except Exception as error:
        log.warning("Réponse de SMM Kingdom indisponible (%s). Reprise au menu.", type(error).__name__)
        return []


async def _run_steps(steps, entity) -> list:
    """Conserver le compte pour les réponses directes, sinon reprendre au menu."""
    for step in steps or ():
        if STOP_REQUESTED or not RUN_ACTIVE:
            break
        before = RUN_DONE
        result = await on_message(step, account=SELECTED_ACCOUNT)
        if STOP_REQUESTED or not RUN_ACTIVE:
            break
        if result is None:
            continue
        if result == "failed":
            _discard_follow(step.id)
            continue
        replies = await _next_replies(entity, step.id, before if result == "proof" else None)
        if result == "proof" and RUN_DONE == before and RUN_ACTIVE and not STOP_REQUESTED:
            log.warning("Abonnement non confirmé. Tâche ignorée.")
            if not replies and await _skip_task(step, "follow") == "skip":
                return await _next_replies(entity, step.id, None)
            _discard_follow(step.id)
        return replies
    return []


async def _automation_loop(controller: int) -> None:
    """Boucle précise : RUN_TARGET tâches exactement, ou sans limite si RUN_TARGET vaut 0."""
    from telethon.errors import FloodWaitError

    global RUN_ACTIVE, AUTOMATION_TASK, SELECTED_ACCOUNT, RUN_BROWSER
    tried: set[str] = set()
    continuation = []
    last_account, last_candidates = "", []
    reason = "Aucune nouvelle tâche reçue chez le distributeur."
    cancelled = False
    try:
        entity = DISTRIBUTOR_ENTITY or DISTRIBUTOR_ID
        if CLIENT is None or entity is None:
            return
        domain = _network_domain()
        async with TASK_LOCK:
            profiles = await _rotation_profiles(domain)
        if domain == "instagram.com" and not profiles:
            reason = _NO_AVAILABLE_ACCOUNT
            return
        RUN_BROWSER = automation.TaskBrowser(profiles)
        FLAGGED_ACCOUNTS.clear()
        AUTO_FIX_SENT.clear()
        while RUN_ACTIVE and not STOP_REQUESTED and (not RUN_TARGET or RUN_DONE < RUN_TARGET):
            _require_access()
            if continuation:
                prompts, steps, chosen, candidates = [], continuation, "", []
                continuation = []
            else:
                try:
                    (_, prompts, steps), chosen, candidates = await _navigate(
                        CLIENT, entity, NETWORK, 20, 1, tried, profiles=profiles, previous_candidates=last_candidates)
                except FloodWaitError as error:
                    SELECTED_ACCOUNT = None
                    _note_flood_wait(error.seconds)
                    log.info("Telegram demande une attente de %s s.", error.seconds)
                    await _wait_while_running(max(1, error.seconds))
                    continue
                except Exception as error:
                    SELECTED_ACCOUNT = None
                    log.warning("Demande de tâche suivante impossible (%s)", type(error).__name__)
                    await _wait_while_running(2)
                    continue
            if STOP_REQUESTED or not RUN_ACTIVE:
                break
            if domain == "instagram.com" and not candidates and any(_is_account_prompt(msg) for msg in prompts):
                if RUN_DONE or last_candidates:
                    delay = random.randint(20, 60)
                    log.info("Aucun compte disponible pour le moment. Pause de %d s avant le prochain passage.", delay)
                    await _wait_while_running(delay)
                    tried.clear()
                    FLAGGED_ACCOUNTS.clear()
                    continue
                reason = _NO_AVAILABLE_ACCOUNT
                break
            if chosen:
                last_account, last_candidates = chosen, candidates
                tried.add(_account_label_key(chosen))
                unavailable = next((status for msg in steps
                                    if (status := distributor_account_status(comments.message_text(msg), chosen))), None)
                if unavailable:
                    if unavailable == "review":
                        log.info("Compte en vérification chez SMM Kingdom. Passage au compte suivant.")
                    elif unavailable == "flagged":
                        await _process_flagged(steps)
                    steps = []
            continuation = await _run_steps(steps, entity)
            if not chosen and steps and not continuation:
                chosen = last_account
            if STOP_REQUESTED or (RUN_TARGET and RUN_DONE >= RUN_TARGET):
                break
            if continuation:
                continue
            SELECTED_ACCOUNT = None
            candidates = candidates or last_candidates
            if candidates and all(_account_label_key(label) in tried for label in candidates):
                delay = random.randint(20, 60)
                log.info("Tour terminé. Pause de %d s avant le prochain passage.", delay)
                await _wait_while_running(delay)
                tried.clear()
            elif not chosen:
                await _sleep_poll(max(1.0, POLL_INTERVAL))
    except asyncio.CancelledError:
        cancelled = True
        raise
    finally:
        stopped = STOP_REQUESTED
        if RUN_BROWSER is not None:
            await RUN_BROWSER.close()
            RUN_BROWSER = None
        RUN_ACTIVE = False
        SELECTED_ACCOUNT = None
        if CLIENT is not None and not cancelled:
            # Le bot construit le clavier du bilan avec le dernier état reçu.
            await _send_state_sync(controller)
        if not cancelled:
            if RUN_TARGET and RUN_DONE >= RUN_TARGET:
                reason = "Objectif atteint."
            elif stopped or STOP_REQUESTED:
                reason = "Arrêt demandé."
            log.info("Automatisation terminée : %s", reason)
            final = automation_summary(RUN_COUNTS, RUN_TARGET, reason)
            if CLIENT is not None:
                try:
                    await _send_controller_notice(CLIENT, controller, final)
                except Exception as error:
                    log.warning("Bilan d'automatisation non envoyé (%s)", type(error).__name__)
        # Libérer seulement après les await : sinon un « start » pendant le bilan
        # lancerait une seconde boucle alors que celle-ci n’est pas terminée.
        AUTOMATION_TASK = None


async def control(text: str, controller: int) -> None:
    global RUN_TARGET, RUN_DONE, RUN_ACTIVE, STOP_REQUESTED, AUTOMATION_TASK, TASK_TYPES
    global SHUTDOWN_TASK, SELECTED_ACCOUNT
    _require_access()
    if SHUTDOWN_TASK is not None:
        return
    text = (text or "").strip()
    if text.startswith(SMM_AUTH_PREFIX):
        raw_label = text[len(SMM_AUTH_PREFIX):].strip()
        match = re.fullmatch(r"(.+?)(?:\s+@([\w.\-]+))?", raw_label)
        base = match.group(1).strip() if match else raw_label
        account = match.group(2) if match else None
        domain = next((d for d, name in SMM_AUTH_NETWORKS.items()
                       if name.casefold() == base.casefold()), None)
        if domain:
            display = f"{SMM_AUTH_NETWORKS[domain]} @{account}" if account else base
            await start_auth(domain, display, controller, account=account)
        return
    start = "DemondraBot · " + SMM_ACTIONS["start"]
    if text == start or text.startswith(start + " : "):
        raw = text.removeprefix(start).removeprefix(" : ").strip()
        match = re.fullmatch(rf"(?:({'|'.join(SMM_TASK_TYPES)}):)?([0-9]{{1,5}})", raw)
        if not match or not 0 <= int(match.group(2)) <= 10000:
            await _send_controller_notice(CLIENT, controller, TASK_COUNT_HINT)
            return
        task_types = match.group(1) or "both"  # ancien format sans type = les deux
        count = int(match.group(2))
        if DRY_RUN:
            await _send_controller_notice(
                CLIENT, controller,
                "🧪 Le compagnon SMM est en lecture seule (SMM_DRY_RUN=true dans smm/.env sur cet appareil). "
                "Aucune tâche n’a démarré.\n"
                "Pour lancer des tâches : règle SMM_DRY_RUN=false dans smm/.env, puis relance python -m smm.")
            return
        if AUTOMATION_TASK is not None and not AUTOMATION_TASK.done():
            reply = (f"⏳ Automatisation déjà en cours, sans limite. Tâches validées · {RUN_DONE}. Touche ⏹ Stop pour arrêter."
                     if not RUN_TARGET else
                     f"⏳ Automatisation déjà en cours. Tâches validées · {RUN_DONE}/{RUN_TARGET}.")
        elif AUTH_TASK is not None and not AUTH_TASK.done():
            reply = "⏳ Termine l’authentification en cours sur cet appareil, puis relance l’automatisation."
        elif TASK_LOCK.locked():
            reply = "⏳ Une tâche est en cours. Relance ▶ Commencer l'automatisation dès qu'elle est terminée."
        else:
            TASK_TYPES = SMM_TASK_TYPES[task_types]
            RUN_TARGET, RUN_DONE = count, 0
            RUN_COUNTS.clear()
            SELECTED_ACCOUNT = None
            RUN_ACTIVE = True
            STOP_REQUESTED = False
            AUTOMATION_TASK = asyncio.create_task(_automation_loop(controller))
            reply = ("▶ Automatisation commencée sans objectif. Touche ⏹ Stop pour l’arrêter."
                     if not count else
                     f"▶ Automatisation commencée. Arrêt après {count} tâche{'s' if count > 1 else ''} validée{'s' if count > 1 else ''}.")
        await _send_state_sync(controller)
        await _send_controller_notice(CLIENT, controller, reply)
        return
    action = next((key for key, label in SMM_ACTIONS.items()
                   if text == "DemondraBot · " + label), None)
    if not action:
        return
    if action in ("disconnect", "removeaccount"):
        STOP_REQUESTED = True
        # Telethon annule ce gestionnaire pendant disconnect().
        SHUTDOWN_TASK = asyncio.create_task(
            _shutdown_companion(controller, remove_session=action == "removeaccount"))
        await asyncio.shield(SHUTDOWN_TASK)
        return
    if action == "stop":
        if RUN_ACTIVE or (AUTOMATION_TASK is not None and not AUTOMATION_TASK.done()):
            STOP_REQUESTED = True
            return  # La boucle envoie le bilan avec le nombre définitif de tâches.
        await _send_state_sync(controller)
        await _send_controller_notice(CLIENT, controller, "Aucune automatisation en cours.")
        return
    state = None
    if action == "status":
        state = _companion_state()
        rows, detail = state
        reply = "\n".join(_account_lines(rows) + detail)
    else:
        mode = "Lecture seule" if DRY_RUN else "Exécution réelle"
        reply = f"📱 Telegram connecté · Écoute active\n{NETWORK.title()} · {mode}"
    if action == "stats":
        prefix = f"{'dry' if DRY_RUN else 'live'}:{DISTRIBUTOR_ID}:*"
        with closing(sqlite3.connect(DB_PATH)) as db:
            counts = dict(db.execute(
                "SELECT action, COUNT(*) FROM seen WHERE key GLOB ? AND key NOT GLOB '*:skip' GROUP BY action",
                (prefix,)))
        total = sum(counts.get(action, 0) for action in SMM_TASK_TYPES["all"])
        reply += (f"\nTâches effectuées : {total}\n"
                  f"Like : {counts.get('like', 0)} · Follow : {counts.get('follow', 0)} · "
                  f"Commentaire : {counts.get('comment', 0)} · Story : {counts.get('story', 0)}")
    await _send_state_sync(controller, state=state)
    await _send_controller_notice(CLIENT, controller, reply)


async def listen(entity) -> None:
    global ACCESS, DISTRIBUTOR_ID, CONTROLLER_ID, DISTRIBUTOR_ENTITY, STOP_REQUESTED, RUN_ACTIVE
    from telethon import events

    try:
        peer = await resolve_controller(CLIENT, entity.id)
    except RuntimeError as error:
        raise SystemExit(f"Compagnon arrêté. {error}") from None
    access = CompanionAccess(CLIENT, peer)
    await access.open()
    ACCESS = access
    CONTROLLER_ID = peer.id
    DISTRIBUTOR_ID = entity.id
    DISTRIBUTOR_ENTITY = entity
    STOP_REQUESTED = False
    handlers = set()

    @CLIENT.on(events.NewMessage(chats=peer, from_users=peer, incoming=True, forwards=False))
    async def handle_control(event):
        text = (event.raw_text or "").strip()
        if text == SMM_REVOKED:
            access.revoked.set()
            return
        if not access.active or SHUTDOWN_TASK is not None:
            return
        handlers.add(asyncio.current_task())
        try:
            await control(text, peer.id)
        finally:
            handlers.discard(asyncio.current_task())
        if text == "DemondraBot · " + SMM_ACTIONS["status"]:
            try:
                await event.message.delete()
            except Exception as error:
                log.warning("Message-relais Mon statut non supprimé (%s)", type(error).__name__)

    session = asyncio.create_task(_run_session(entity, access, handlers))
    monitor = asyncio.create_task(access.watch())
    revoked = asyncio.create_task(access.revoked.wait())
    try:
        await asyncio.wait((session, monitor, revoked), return_when=asyncio.FIRST_COMPLETED)
        if access.revoked.is_set():
            raise SystemExit(REVOKED)
        if monitor.done():
            raise SystemExit(monitor.result())
        await session
    finally:
        # Les tâches créées hors des gestionnaires Telethon survivent à sa déconnexion.
        STOP_REQUESTED = True
        RUN_ACTIVE = False
        ACCESS = None
        access.deadline = 0
        tasks = [t for t in (monitor, revoked, session, AUTOMATION_TASK, AUTH_TASK, *handlers) if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        PENDING_PROOF.clear()
        COMPLETE_PENDING.clear()
        if SHUTDOWN_TASK is None:
            await access.close()
        CONTROLLER_ID = None


async def _run_session(entity, access: CompanionAccess, handlers: set) -> None:
    from telethon import events

    if "--test-nav" in sys.argv:
        print("🧪 TEST NAVIGATION : Tasks -> choix du réseau -> étape suivante…")
        step1, step2, step3 = await test_navigation(CLIENT, entity, NETWORK)
        for label, replies in (("Après Tasks", step1), ("Après choix réseau", step2),
                               ("Après choix compte", step3)):
            print(f"📥 {label} : {len(replies)} réponse(s)")
            for m in replies:
                boutons = [getattr(b, "text", "?") for b in _flatten_buttons(m)]
                print(f"   {(m.text or '')[:300]}")
                if boutons:
                    print(f"   boutons : {boutons}")
        return
    if "--test-click" in sys.argv:
        print("🧪 TEST RÉEL : envoi de « 📝Tasks📝 » (équivalent du clic sur le bouton du bas)…")
        replies = await test_click(CLIENT, entity)
        if replies:
            for m in replies:
                boutons = [getattr(b, "text", "?") for b in _flatten_buttons(m)]
                print(f"📥 Réponse SMM : {(m.text or '')[:300]}")
                if boutons:
                    print(f"   boutons : {boutons}")
        else:
            print("⏰ Aucune réponse du distributeur dans le délai imparti.")
        return

    log.info("Compagnon connecté. Dans @DemondraBot, touche 🏠 Menu puis 📊 Mon statut.")
    await _send_state_sync(access.peer.id)

    @CLIENT.on(events.NewMessage(chats=entity, incoming=True))
    async def handler(event):
        if access.active and SHUTDOWN_TASK is None and (not RUN_ACTIVE or not extract_task_urls(event.message)):
            handlers.add(asyncio.current_task())
            try:
                await on_message(event.message)
            finally:
                handlers.discard(asyncio.current_task())

    log.info("Écoute SMM — dry_run=%s auto_navigate=%s réseau=%s",
             DRY_RUN, AUTO_NAVIGATE, NETWORK)
    # Conserver la connexion pour signaler la fermeture avant la déconnexion de main().
    await asyncio.shield(CLIENT.disconnected)


if __name__ == "__main__":
    asyncio.run(main())
