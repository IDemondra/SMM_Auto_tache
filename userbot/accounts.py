"""Détection, sélection et rotation des comptes disponibles."""
from __future__ import annotations

import os
import re

from .. import automation, comments
from .. import userbot as runtime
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


async def _rotation_profiles(domain: str | None) -> dict[str, str]:
    """Associe les pseudos du distributeur aux profils navigateur locaux."""
    if not domain:
        return {}
    forced = _account_label_key(os.getenv("SMM_ACCOUNT_USERNAME", ""))
    labels: dict[str, str] = {}
    for prof in automation.profiles_for_domain(domain, runtime.CFG):
        label = str(prof.get("distributor_label") or "").strip()
        if domain == "instagram.com" and (prof.get("user_data_dir") or prof.get("cookies_file")):
            if label:
                if not automation.profile_session_cookie_names(prof, runtime.BASE):
                    continue
            else:
                try:
                    label = await automation.instagram_username(prof, cfg=runtime.CFG, base=runtime.BASE)
                except Exception as error:
                    runtime.log.warning("Pseudo Instagram indisponible (%s)", type(error).__name__)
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


def _matching_accounts(labels, profiles, domain) -> list[str]:
    if domain != "instagram.com":
        return []
    matches = {}
    for label in labels:
        key = _account_label_key(label)
        if profiles.get(key) and key not in runtime.FLAGGED_ACCOUNTS:
            matches.setdefault(key, label)
    return list(matches.values())
