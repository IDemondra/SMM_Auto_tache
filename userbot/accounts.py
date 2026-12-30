"""Détection, sélection et rotation des comptes disponibles."""
from __future__ import annotations

import os
import re
from collections.abc import Iterable
from pathlib import Path

from .. import automation, comments
from .. import userbot as runtime
from ..automation.profiles import InstagramLookupError
from ..messages import SMM_AUTH_NETWORKS, flagged_account
from .delivery import _require_access
from .parsing import _flatten_buttons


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


async def _rotation_profiles(domain: str | None, *,
                             retry: list[tuple[int, dict]] | None = None) -> dict[str, str]:
    """Associe les pseudos du distributeur aux profils navigateur locaux."""
    labels: dict[str, str] = {}
    if not domain:
        return labels
    profiles = automation.profiles_for_domain(domain, runtime.CFG)
    await _identify_profiles(domain, enumerate(profiles, 1), labels, retry)
    return labels


def _profile_reference(number: int, prof: dict) -> str:
    # Les dossiers personnalisés peuvent contenir un pseudo ou un chemin privé.
    folder = Path(str(prof.get("user_data_dir") or "")).name
    reference = f"Profil Instagram n°{number}"
    if re.fullmatch(r"instagram-compte[0-9]+(?:-[0-9]+)?", folder):
        return f"{reference} ({folder})"
    return reference


async def _profile_label(domain: str, prof: dict) -> str:
    if prof.get("session_verified") is False:
        raise InstagramLookupError("Instagram n’a pas confirmé le compte. Reconnecte-le dans Chromium.")
    label = str(prof.get("distributor_label") or "").strip()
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
        except Exception as error:
            if isinstance(error, automation.InstagramSessionChallenge):
                prof["session_verified"] = False
                try:
                    automation._save_config(runtime.CFG, runtime.BASE)
                except OSError as save_error:
                    runtime.log.warning("État de session non enregistré (%s)", type(save_error).__name__)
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
            runtime.log.info("%s ignoré. SMM_ACCOUNT_USERNAME impose un autre compte.", reference)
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


def _remember_flagged(messages) -> dict[str, tuple[int, str]]:
    """Traiter les alertes et les commandes de résolution dans l’ordre chronologique."""
    active = {}
    for msg in sorted(messages or (), key=lambda item: getattr(item, "id", 0)):
        text = comments.message_text(msg)
        if getattr(msg, "out", False):
            for pseudo in re.findall(r"/fix_([\w.\-]+)", text, re.I):
                key = pseudo.casefold()
                runtime.FLAGGED_ACCOUNTS.discard(key)
                active.pop(key, None)
        elif (pseudo := flagged_account(text)):
            runtime.FLAGGED_ACCOUNTS.add(pseudo)
            active[pseudo] = (getattr(msg, "id", 0), text)
    return active


async def _process_flagged(messages) -> None:
    active = _remember_flagged(messages)
    for pseudo, (message_id, text) in active.items():
        key = pseudo, message_id
        if key not in runtime.FLAGGED_REPORTED:
            runtime.FLAGGED_REPORTED.add(key)
            await runtime.report_owner(f"⚠️ [SMM] Compte signalé par SMM Kingdom : @{pseudo}\n{text.strip()}")
    if not runtime.RUN_ACTIVE or runtime.DRY_RUN or runtime.CLIENT is None or not (runtime.DISTRIBUTOR_ENTITY or runtime.DISTRIBUTOR_ID):
        return
    for pseudo, (message_id, _text) in active.items():
        key = pseudo, message_id
        if key in runtime.AUTO_FIX_SENT:
            runtime.FLAGGED_ACCOUNTS.discard(pseudo)
            continue
        _require_access()
        runtime.AUTO_FIX_SENT.add(key)
        try:
            await runtime.CLIENT.send_message(runtime.DISTRIBUTOR_ENTITY or runtime.DISTRIBUTOR_ID, f"/fix_{pseudo}")
        except Exception as error:
            runtime.AUTO_FIX_SENT.discard(key)
            runtime.log.warning("Commande de résolution non envoyée (%s)", type(error).__name__)
            continue
        runtime.FLAGGED_ACCOUNTS.discard(pseudo)
        runtime.log.info("Commande de résolution envoyée.")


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
    """Conserve le dernier clavier reçu pendant une seule série, avant filtrage local."""

    def __init__(self):
        self.offered: list[str] = []
        self._ignored: dict[str, str] = {}
        self._references = {
            automation.profile_key(prof): _profile_reference(number, prof)
            for number, prof in enumerate(automation.profiles_for_domain("instagram.com", runtime.CFG), 1)
        }

    def report_status(self, key: str | None, status: str, label: str = "") -> None:
        pseudo = label.strip().lstrip("@")
        if status == "empty" and pseudo:
            runtime.log.info("Profil instagram %s n'a aucune tâche disponible.", pseudo)
            return
        reason = {
            "empty": "aucune tâche disponible chez SMM Kingdom",
            "review": "compte en vérification chez SMM Kingdom",
            "flagged": "compte signalé par SMM Kingdom",
        }.get(status)
        if reason:
            reference = f"Profil instagram {pseudo}" if pseudo else self._references.get(key, "Compte Instagram")
            runtime.log.info("%s, %s.", reference, reason)

    def remember(self, labels: Iterable[str], profiles: dict[str, str]) -> None:
        self.offered = list(labels)
        offered = {_account_label_key(label) for label in self.offered}
        ignored = {}
        for label, key in profiles.items():
            if label in runtime.FLAGGED_ACCOUNTS:
                ignored[key] = "Compte signalé par SMM Kingdom."
            elif label not in offered:
                ignored[key] = "Le pseudo est absent du menu SMM Kingdom."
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
