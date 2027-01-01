"""Suspension des tâches dans l’attente d’une intervention chez SMM Kingdom."""
from __future__ import annotations

import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass

from .. import automation, comments
from .. import userbot as runtime
from ..messages import SMM_FIX_COMMAND, flagged_account
from .parsing import _flatten_buttons
from .storage import _discard_follow

_CAPTCHA = re.compile(
    r"\b(?:captcha|recaptcha|hcaptcha|капч[ауы]|human verification|vérification humaine|"
    r"prove (?:that )?you(?:'re| are) (?:a )?human|i(?:'m| am) (?:a )?human|"
    r"(?:confirm|verify) (?:that )?you(?:'re| are) (?:a )?human|(?:you(?:'re| are)|i am) not a (?:robot|bot)|"
    r"(?:vous (?:êtes|n.êtes pas)|tu (?:es|n.es pas)) un (?:humain|robot)|je ne suis pas un robot|"
    r"(?:select|choose|click|enter|type|pick|choisis\w*|sélectionn\w*|cliqu\w*) [^\n]{0,60}"
    r"(?:number|digit|symbol|emoji|picture|image|chiffre|nombre|symbole)"
    r"(?!\s+(?:of|de|des)\s+(?:tasks?|tâches?)))\b", re.I)
_CAPTCHA_OK = re.compile(
    r"\b(?:captcha|human verification|vérification humaine|капча)\s+"
    r"(?:(?:has been|is|was|successfully|est|a été)\s+)*"
    r"(?:passed|solved|completed|verified|successful|correct|résolu|validé|réussi|пройдена)[e]?\b|"
    r"\b(?:successfully (?:passed|solved|completed) (?:the )?captcha|you have been verified as human)\b", re.I)
_VERIFIED = re.compile(r"\b(?:verification (?:successful|passed|completed)|vérification (?:réussie|validée))\b", re.I)
_FIX_OK = re.compile(r"\b(?:fixed|restored|reactivated|unblocked|resolved|réactivé|débloqué|résolu|rétabli)\b", re.I)
_NEGATIVE = re.compile(r"\b(?:not|never|failed|incorrect|invalid|pending|required|still|please|if|cannot|"
                       r"will|could|would|should|may|might|pas|encore|échec|échoué|invalide|attente|erreur|sera)\b|[?]", re.I)
_COMMAND = re.compile(r"/fix_([a-z0-9_.-]+)(?:@[a-z0-9_]+)?", re.I)
_ACCOUNT = re.compile(r"(?:\b(?:account|compte)\s+(?!(?:is|was|has|est|a été)\b)@?|@)([a-z0-9_.-]+)\b", re.I)
# Un pseudo Instagram n’est jamais vide.
_CAPTCHA_KEY = ""


def _captcha_prompt(msg, text: str) -> bool:
    if _CAPTCHA.search(text):
        return True
    buttons = _flatten_buttons(msg)
    labels = [str(getattr(b, "text", "")).strip() for b in buttons]
    if any(_CAPTCHA.search(label) for label in labels):
        return True
    if not getattr(msg, "photo", None) or not labels or any(getattr(b, "url", None) for b in buttons):
        return False
    if not text and len(labels) == 1:
        return bool(re.fullmatch(r"\W*(?:verify|vérifier|i.m human|je suis humain)\W*", labels[0], re.I))
    return len(labels) >= 2 and all(re.fullmatch(r"[\d\W]{1,10}|[a-zA-Z]", label) for label in labels)


@dataclass
class Hold:
    warning: int
    command: int = 0
    resolved: int = 0


class DistributorGuard:
    def __init__(self):
        self.holds: dict[str, Hold] = {}
        self.distributor = None

    @property
    def paused(self) -> bool:
        hold = self.holds.get(_CAPTCHA_KEY)
        return bool(hold and not hold.resolved)

    @property
    def resume_after(self) -> int:
        hold = self.holds.get(_CAPTCHA_KEY)
        return hold.resolved if hold else 0

    def restore(self, distributor: int) -> None:
        """Conserver les pauses même quand les alertes quittent l’historique récent."""
        with closing(sqlite3.connect(runtime.DB_PATH)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS distributor_holds ("
                       "distributor INTEGER, account TEXT, warning INTEGER, command INTEGER, resolved INTEGER,"
                       " PRIMARY KEY (distributor, account))")
            rows = db.execute("SELECT account, warning, command, resolved FROM distributor_holds WHERE distributor=?",
                              (distributor,))
            self.holds = {name: Hold(warning, command, resolved) for name, warning, command, resolved in rows}
        self.distributor = distributor
        runtime.FLAGGED_ACCOUNTS.clear()
        runtime.FLAGGED_ACCOUNTS.update(name for name, hold in self.holds.items() if name and not hold.resolved)

    def _save(self, name: str, hold: Hold) -> None:
        self.holds[name] = hold
        if name:
            if hold.resolved:
                runtime.FLAGGED_ACCOUNTS.discard(name)
            else:
                runtime.FLAGGED_ACCOUNTS.add(name)
        if self.distributor is not None:
            try:
                with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
                    db.execute("INSERT OR REPLACE INTO distributor_holds "
                               "(distributor, account, warning, command, resolved) VALUES (?, ?, ?, ?, ?)",
                               (self.distributor, name, hold.warning, hold.command, hold.resolved))
            except sqlite3.Error as error:
                runtime.log.warning("Pause non enregistrée (%s)", type(error).__name__)

    def confirm_account(self, name: str, *, command: int = 0) -> bool:
        hold = self.holds.get(name)
        if not name or not hold or hold.resolved or (command and command <= hold.warning):
            return False
        # Les identifiants de message de DemondraBot et de SMM Kingdom sont indépendants.
        command = command or hold.command
        self._save(name, Hold(hold.warning, command, command or hold.warning))
        return True

    def confirm_fix(self, command: str) -> str:
        match = SMM_FIX_COMMAND.fullmatch(command)
        if not match:
            return "Commande de reprise invalide."
        name = match[1].casefold() if match[1] else next(
            (key for key, hold in self.holds.items() if hold.warning == int(match[2])), "")
        if self.confirm_account(name):
            return f"✅ @{name} peut reprendre la rotation dès que le compte est disponible."
        return "Aucun signalement en attente pour cette commande."

    def observe(self, msg, *, image_only=False) -> str | None:
        mid = getattr(msg, "id", 0)
        if not isinstance(mid, int) or mid <= 0 or getattr(msg, "fwd_from", None):
            return None
        text = (comments.message_text(msg) or getattr(msg, "caption", "") or "").strip()
        if getattr(msg, "out", False):
            match = _COMMAND.fullmatch(text)
            if match:
                self.confirm_account(match[1].casefold(), command=mid)
            return None

        reply = getattr(msg, "reply_to_msg_id", None)
        captcha = self.holds.get(_CAPTCHA_KEY)
        direct = captcha and (mid == captcha.warning or reply == captcha.warning)
        if (_CAPTCHA_OK.search(text) or (direct and _VERIFIED.search(text))) and not _NEGATIVE.search(text):
            if captcha and not captcha.resolved and mid >= captcha.warning and (not reply or reply >= captcha.warning):
                self._save(_CAPTCHA_KEY, Hold(captcha.warning, resolved=mid))
            return None
        if _FIX_OK.search(text) and not _NEGATIVE.search(text):
            names = {match.casefold() for match in _ACCOUNT.findall(text)}
            for name, hold in self.holds.items():
                if not name or hold.resolved or not hold.command or mid <= hold.command:
                    continue
                if reply and reply != hold.command:
                    continue
                if names == {name} or (not names and reply == hold.command):
                    self._save(name, Hold(hold.warning, hold.command, mid))
                    break
            return None

        if image_only or _captcha_prompt(msg, text):
            name = _CAPTCHA_KEY
        elif not (name := flagged_account(text)):
            return None
        hold = self.holds.get(name)
        if hold and mid <= max(hold.warning, hold.command, hold.resolved):
            return None
        self._save(name, Hold(mid))
        if not name or account_blocked(runtime.SELECTED_ACCOUNT):
            # Après une intervention, une demande de capture peut viser une nouvelle tâche.
            for peer, task_id, _ in runtime.PENDING_PROOF.keys() | runtime.COMPLETE_PENDING.keys():
                if peer == runtime.DISTRIBUTOR_ID and task_id <= mid:
                    _discard_follow(task_id)
        if not hold or hold.resolved or hold.command:
            return name
        return None


def _remember_flagged(messages, *, image_only=False) -> dict[str, tuple[int, str]]:
    active = {}
    for msg in sorted(messages or (), key=lambda item: getattr(item, "id", 0)):
        name = runtime.GUARD.observe(msg, image_only=image_only)
        if name is not None:
            active[name] = (msg.id, comments.message_text(msg))
    return {name: value for name, value in active.items() if not runtime.GUARD.holds[name].resolved}


async def _process_flagged(messages, *, image_only=False) -> None:
    for name, (warning, text) in _remember_flagged(messages, image_only=image_only).items():
        if name:
            tasks = []
            if "new post" in text.casefold():
                tasks.append("publie le post demandé avec sa légende")
            if "new story" in text.casefold():
                tasks.append("publie la story demandée")
            instructions = " et ".join(tasks) or "effectue la correction demandée"
            # Telegram tronque les commandes avec un point ou plus de 32 caractères.
            command = f"/fix_{name}" if re.fullmatch(r"[a-z0-9_]{1,28}", name) else f"/fixid_{warning}"
            notice = (f"⚠️ Intervention manuelle requise.\nSur @{name}, {instructions}.\n\n"
                      f"Une fois le problème réglé, touche {command} ici pour remettre ce compte en rotation.\n"
                      "Si tu envoies la commande demandée dans SMM Kingdom, la reprise est automatique.")
        else:
            notice = ("⏸ Vérification possible dans SMM Kingdom. Ouvre la conversation Telegram "
                      "et résous manuellement le CAPTCHA. Les tâches sont en pause jusqu’à confirmation "
                      "de SMM Kingdom. Tu peux toujours utiliser Stop.")
        await notify_owner(notice)


async def notify_owner(text: str) -> None:
    try:
        if runtime.CONTROLLER_ID and runtime.CLIENT and not (runtime.CFG.get("_report_token") and runtime.CFG.get("_report_chat_id")):
            await runtime._send_controller_notice(runtime.CLIENT, runtime.CONTROLLER_ID, text)
        else:
            await runtime.report_owner(text)
    except Exception as error:
        runtime.log.warning("Notification d’intervention indisponible (%s)", type(error).__name__)


def account_blocked(key: str | None) -> bool:
    if not key:
        return False
    if key in runtime.BLOCKED_ACCOUNTS:
        return True
    users = getattr(runtime.RUN_BROWSER, "_users", {})
    if runtime.RUN_MENU and users.get(key) in runtime.RUN_MENU.reviewed:
        return True
    if not runtime.FLAGGED_ACCOUNTS:
        return False
    if key in users:
        return users[key] in runtime.FLAGGED_ACCOUNTS
    profile = automation.find_login_profile("instagram.com", runtime.CFG, account=key) or {}
    labels = (key.split(":", 1)[-1], profile.get("account"), profile.get("distributor_label"), profile.get("label"))
    return any(str(label).strip().lstrip("@").casefold() in runtime.FLAGGED_ACCOUNTS for label in labels if label)


def check_task_allowed() -> None:
    if runtime.GUARD.paused or account_blocked(runtime.SELECTED_ACCOUNT):
        raise RuntimeError("Intervention manuelle requise auprès du service de tâches.")
