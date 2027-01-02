"""Détection, sélection et rotation des comptes disponibles."""
from __future__ import annotations

import os
import random
import re
from collections.abc import Iterable
from pathlib import Path

from .. import automation, comments
from .. import userbot as runtime
from ..automation.profiles import InstagramLookupError, verified_profile_label
from ..messages import SMM_AUTH_NETWORKS
from .guards import notify_owner
from .parsing import _flatten_buttons
from .storage import record_restriction


def _network_domain(network: str | None = None) -> str | None:
    name = runtime.NETWORK if network is None else network
    return next((d for d, label in SMM_AUTH_NETWORKS.items() if label.casefold() == name.casefold()), None)


def _domain_for_url(url: str) -> str | None:
    host = automation.web_host(url, secure=True)
    return next((d for d in SMM_AUTH_NETWORKS if automation._matches_domain(host, d)), None)


def _account_key_for(domain: str | None, candidate: str | None = None) -> str | None:
    """Un pseudo explicite ne doit jamais se rabattre sur un autre profil."""
    if not domain:
        return None
    profs = automation.profiles_for_domain(domain, runtime.CFG)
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
    if runtime.SELECTED_ACCOUNT in keys:
        return runtime.SELECTED_ACCOUNT
    return keys[0] if len(keys) == 1 else None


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


async def _rotation_profiles(domain: str | None, *, menu: AccountMenu | None = None,
                             retry: list[tuple[int, dict]] | None = None) -> dict[str, str]:
    """Associe les pseudos du distributeur aux profils navigateur locaux."""
    labels: dict[str, str] = {}
    if not domain:
        return labels
    profiles = list(enumerate(automation.profiles_for_domain(domain, runtime.CFG), 1))
    if menu and domain == "instagram.com" and not os.getenv("SMM_ACCOUNT_USERNAME", "").strip():
        # Différer les ouvertures de Chromium, sans deviner le pseudo des anciennes sessions.
        ready = []
        for number, prof in profiles:
            if (prof.get("session_verified") is not False and not _saved_label(domain, prof)
                    and (prof.get("user_data_dir") or prof.get("cookies_file"))):
                menu.deferred.append((number, prof))
            else:
                ready.append((number, prof))
        if len(menu.deferred) > 1:
            random.shuffle(menu.deferred)
        profiles = ready
    await _identify_profiles(domain, profiles, labels, retry)
    return labels


def _profile_reference(number: int, prof: dict) -> str:
    # Les dossiers personnalisés peuvent contenir un pseudo ou un chemin privé.
    folder = Path(str(prof.get("user_data_dir") or "")).name
    reference = f"Profil n°{number}"
    if re.fullmatch(r"instagram-compte[0-9]+(?:-[0-9]+)?", folder):
        return f"{reference} ({folder.removeprefix('instagram-')})"
    return reference


def suspend_instagram(prof: dict, reason: str, *, cfg: dict, base: Path) -> None:
    key = automation.profile_key(prof)
    runtime.BLOCKED_ACCOUNTS[key] = reason
    if prof.get("session_verified") is False:
        return
    prof["session_verified"] = False
    record_restriction(key, reason)
    try:
        automation._save_config(cfg, base)
    except OSError as error:
        runtime.log.warning("État de session non enregistré (%s)", type(error).__name__)


async def pause_instagram(prof: dict, error: automation.InstagramSessionChallenge) -> None:
    reason = automation.failure_reason(error)
    suspend_instagram(prof, reason, cfg=runtime.CFG, base=runtime.BASE)
    runtime.log.warning("Profil mis en pause. %s Reconnexion manuelle requise.", reason)
    label = automation.profile_display(prof)
    await notify_owner(
        f"🔐 {label} en pause. {reason}\n"
        "Les autres profils restent disponibles. Pour réactiver celui-ci, arrête l’automatisation, "
        "reconnecte ce compte dans 🔐 Authentification puis relance les tâches.")
    if runtime.CONTROLLER_ID is not None:
        await runtime._send_state_sync(runtime.CONTROLLER_ID)


def _saved_label(domain: str, prof: dict) -> str:
    label = str(prof.get("distributor_label") or "").strip()
    return label or (verified_profile_label(prof) if domain == "instagram.com" and runtime.RUN_ACTIVE else "")


async def _profile_label(domain: str, prof: dict) -> str:
    if prof.get("session_verified") is False:
        raise InstagramLookupError("Instagram n’a pas confirmé le compte. Reconnecte-le dans Chromium.", retryable=False)
    label = _saved_label(domain, prof)
    if domain == "instagram.com" and (prof.get("user_data_dir") or prof.get("cookies_file")):
        if not label:
            username = await automation.instagram_username(prof, cfg=runtime.CFG, base=runtime.BASE, strict=True)
            if not username:
                raise InstagramLookupError("Instagram n’a renvoyé aucun pseudo.")
            return username
        if not automation.profile_session_cookie_names(prof, runtime.BASE, strict=True):
            raise InstagramLookupError("Aucune session Instagram détectée.", retryable=False)
    return label or next((str(prof[key]).strip() for key in ("label", "account", "username")
                          if str(prof.get(key) or "").strip()), "")


async def _identify_profiles(domain: str, profiles: Iterable[tuple[int, dict]], labels: dict[str, str],
                             retry: list[tuple[int, dict]] | None, *, retrying: bool = False) -> None:
    forced = _account_label_key(os.getenv("SMM_ACCOUNT_USERNAME", ""))
    for number, prof in profiles:
        if retry is not None and runtime.STOP_REQUESTED:
            break
        reference = _profile_reference(number, prof)
        try:
            key = _account_label_key(await _profile_label(domain, prof))
        except automation.InstagramSessionChallenge as error:
            await pause_instagram(prof, error)
            continue
        except Exception as error:
            if isinstance(error, InstagramLookupError):
                if not error.retryable:
                    runtime.log.info("%s ignoré. %s", reference, error)
                    continue
                reason = str(error)
            elif isinstance(error, TimeoutError):
                reason = "Le délai de lecture du pseudo est dépassé."
            else:
                reason = f"Lecture du pseudo impossible ({type(error).__name__})."
            if retry is not None:
                retry.append((number, prof))
                reason += " Nouvelle tentative au prochain tour."
            runtime.log.warning("%s ignoré. %s", reference, reason)
            continue
        if not key:
            runtime.log.info("%s ignoré. Aucun pseudo configuré.", reference)
        elif forced and key != forced:
            runtime.log.info("%s ignoré. Un autre compte est imposé par la configuration.", reference)
        elif key in labels:
            runtime.log.info("%s ignoré. Ce pseudo est déjà utilisé par un autre profil.", reference)
        else:
            labels[key] = automation.profile_key(prof)
            if retrying:
                runtime.log.info("%s de nouveau disponible. Pseudo identifié.", reference)
            if forced:
                if retry is not None:
                    retry.clear()
                break


async def _retry_profiles(labels: dict[str, str], retry: list[tuple[int, dict]]) -> None:
    """Seuls les profils non identifiés sont rouverts, une fois par tour."""
    pending = retry.copy()
    retry.clear()
    await _identify_profiles("instagram.com", pending, labels, retry, retrying=True)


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


class AccountMenu:
    """Conserve le clavier et les comptes en vérification pour la durée de la série."""

    def __init__(self):
        self.starting = True
        self.preferred = ""
        self.deferred: list[tuple[int, dict]] = []
        self.retry: list[tuple[int, dict]] = []
        self.offered: list[str] = []
        self.reviewed: set[str] = set()
        self.last_chosen = ""
        self.announced = ""
        self._ignored: dict[str, str] = {}
        self._references = {
            automation.profile_key(prof): _profile_reference(number, prof)
            for number, prof in enumerate(automation.profiles_for_domain("instagram.com", runtime.CFG), 1)
        }

    async def find_more(self, profiles: dict[str, str], *, all_profiles: bool = False) -> bool:
        """Vérifier les profils différés jusqu'au prochain compte utilisable sur le clavier."""
        if not self.deferred or runtime.STOP_REQUESTED:
            return False
        offered = {_account_label_key(label) for label in self.offered}
        known = set(profiles)
        found = False
        async with runtime.TASK_LOCK:
            # Éviter de garder deux instances de Chromium en mémoire sur le téléphone.
            await runtime.RUN_BROWSER.close()
            while self.deferred and not runtime.STOP_REQUESTED:
                await _identify_profiles("instagram.com", [self.deferred.pop(0)], profiles, self.retry)
                added = profiles.keys() - known - runtime.FLAGGED_ACCOUNTS - self.reviewed
                found = bool(added & offered if offered else added)
                if not all_profiles and found:
                    break
            runtime.RUN_BROWSER.set_profiles(profiles)
        if self.offered:
            self.remember(self.offered, profiles)
        return found

    @property
    def awaiting_choice(self) -> bool:
        return _account_label_key(self.last_chosen) in self.reviewed

    def announce(self) -> None:
        label = self.last_chosen.strip().lstrip("@")
        if label and self.announced != label.casefold() and not self.awaiting_choice:
            runtime.log.info("Profil %s", label)
            self.announced = label.casefold()

    def report_status(self, key: str | None, status: str, label: str = "") -> None:
        pseudo = label.strip().lstrip("@")
        if status == "review" and pseudo:
            self.reviewed.add(_account_label_key(pseudo))
        if status == "empty" and pseudo:
            runtime.log.info("Profil %s n'a aucune tâche disponible.", pseudo)
            return
        reason = {
            "empty": "aucune tâche disponible auprès du service de tâches",
            "review": "compte en vérification auprès du service de tâches",
            "flagged": "compte signalé par le service de tâches",
        }.get(status)
        if reason:
            reference = f"Profil {pseudo}" if pseudo else self._references.get(key, "Compte")
            runtime.log.info("%s, %s.", reference, reason)

    def remember(self, labels: Iterable[str], profiles: dict[str, str]) -> None:
        self.offered = list(labels)
        offered = {_account_label_key(label) for label in self.offered}
        ignored = {}
        for label, key in profiles.items():
            if label in runtime.FLAGGED_ACCOUNTS:
                ignored[key] = "Compte signalé par le service de tâches."
            elif label not in offered:
                ignored[key] = "Le pseudo est absent du menu des tâches."
        for key, reason in ignored.items():
            if reason != self._ignored.get(key):
                runtime.log.info("%s ignoré. %s", self._references.get(key, "Compte Instagram"), reason)
        self._ignored = ignored


def _matching_accounts(labels, profiles, domain, *, menu=None, previous=None) -> list[str]:
    if domain != "instagram.com":
        return []
    if not labels and previous is not None:
        labels = (menu.offered if menu else []) or previous
    if labels and menu is not None:
        menu.remember(labels, profiles)
    matches = {}
    for label in labels:
        key = _account_label_key(label)
        if profiles.get(key) and key not in runtime.FLAGGED_ACCOUNTS:
            matches.setdefault(key, label)
    return list(matches.values())
