"""Authentification et état des profils sur cet appareil."""
from __future__ import annotations

import asyncio
import secrets

from .. import automation
from .. import userbot as runtime
from ..automation.chromium import _manual_page
from ..config.paths import profile_path
from ..messages import (
    SMM_AUTH_NETWORKS,
    SMM_TASKS_LABEL,
    account_status_lines,
    companion_state_payload,
)
from .delivery import _require_access
from .relay import _send_companion_payload


async def _wait_for_session(page, prof: dict, timeout: float, interval: float = 2.0) -> str:
    """Attend la connexion manuelle dans la fenêtre locale : 'ok', 'closed' ou 'timeout'."""
    deadline = runtime.time.monotonic() + timeout
    while True:
        if await automation._session_cookie_names(page, prof):
            return "ok"
        if getattr(page, "is_closed", lambda: False)():
            return "closed"
        remaining = deadline - runtime.time.monotonic()
        if remaining <= 0:
            return "timeout"
        await asyncio.sleep(min(interval, remaining))


async def _open_auth_window(prof: dict, *, wait_for_close: bool = False) -> str:
    """Ouvre Chromium local; le parcours manuel peut attendre sa fermeture sans délai."""
    from playwright.async_api import TimeoutError as PlaywrightTimeout

    data_dir = prof.get("user_data_dir") or f"sessions/{prof['domain'].split('.')[0]}"
    async with _manual_page(runtime.CFG, profile_path(runtime.BASE, data_dir), prof) as page:
        if not prof.get("user_data_dir") and prof.get("cookies_file"):
            await automation._load_cookies(page, prof, runtime.BASE)
        try:
            await page.goto(prof.get("url") or f"https://{prof['domain']}",
                            wait_until="domcontentloaded", timeout=60000)
        except PlaywrightTimeout:
            runtime.log.warning("Chargement de %s incomplet; Chromium reste ouvert pour la vérification manuelle.",
                                prof["domain"])
        if wait_for_close:
            await page.wait_for_event("close", timeout=0)  # 0 = aucun délai, fermeture manuelle seule
            outcome = "closed"
        else:
            outcome = await _wait_for_session(page, prof, float(runtime.CFG.get("auth_timeout_seconds", 300)))
    data_profile = {**prof, "user_data_dir": data_dir}
    session = automation.profile_session_cookie_names(data_profile, runtime.BASE)
    verified = (
        await automation.verified_instagram_username(data_profile, cfg=runtime.CFG, base=runtime.BASE)
        if prof.get("domain", "").casefold().endswith("instagram.com") and session else bool(session)
    )
    prof["session_verified"] = bool(verified)
    if session and not prof.get("user_data_dir"):
        prof["user_data_dir"] = data_dir
    automation._save_config(runtime.CFG, runtime.BASE)
    if session and verified:
        outcome = "ok"
    elif session:
        outcome = "invalid"
    elif outcome == "ok":
        outcome = "closed"
    return outcome


def connected_accounts() -> list[str]:
    """Clés des profils locaux avec session (cookies jamais lus), multi-comptes inclus."""
    return [automation.profile_key(prof) for prof in runtime.CFG.get("logins", [])
            if automation.profile_is_connected(prof, runtime.BASE)]


def connected_networks() -> list[str]:
    """Réseaux dont au moins un profil local contient une session."""
    connected = set(runtime.connected_accounts())
    return [domain for domain in SMM_AUTH_NETWORKS
            if domain in connected or any(k.startswith(domain + ":") for k in connected)]


def _account_rows(domains=None) -> list[tuple[str, str, bool]]:
    """Comptes locaux, sans le profil modèle tant qu'il n'a pas de session."""
    connected = set(runtime.connected_accounts() if domains is None else domains)
    rows = []
    for domain, label in SMM_AUTH_NETWORKS.items():
        profs = automation.profiles_for_domain(domain, runtime.CFG)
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
    mode = "Lecture seule" if runtime.DRY_RUN else "Exécution réelle"
    lines = [f"Écoute active · {mode}"]
    if runtime.RUN_ACTIVE:
        lines.append(SMM_TASKS_LABEL)
    if runtime.RUN_TARGET:
        etat = "en cours" if runtime.RUN_ACTIVE else "terminée" if runtime.RUN_DONE >= runtime.RUN_TARGET else "arrêtée"
        lines.append(f"Automatisation : {etat} · {runtime.RUN_DONE}/{runtime.RUN_TARGET}")
    elif runtime.RUN_ACTIVE or runtime.RUN_DONE:
        etat = "en cours" if runtime.RUN_ACTIVE else "arrêtée"
        lines.append(f"Automatisation sans limite : {etat} · {runtime.RUN_DONE} tâche{'s' if runtime.RUN_DONE > 1 else ''}")
    if rows and all(online for _, _, online in rows):
        lines.append("Tous tes réseaux sont connectés sur cet appareil.")
    elif rows:
        lines.append("Pour reconnecter un compte, touche 🔐 Authentification puis son pseudo.")
    else:
        lines.append("Pour connecter Instagram, touche 🔐 Authentification puis ➕ Ajouter un compte Instagram.")
    return rows, lines


async def _send_state_sync(controller: int, *, state=None) -> None:
    """Synchronise silencieusement l'état complet : DemondraBot le stocke et répond seul ensuite."""
    if runtime.SHUTDOWN_TASK is not None:
        return
    try:
        rows, detail = state if state is not None else _companion_state()
        # Un ancien message ne peut pas supprimer le compte recréé avec le même pseudo.
        previous = runtime.CFG.get("_removal_ids", {})
        refs = {key: previous.get(key) or secrets.token_hex(12) for key, _, _ in rows}
        runtime.CFG["_removal_ids"] = refs
        payload = companion_state_payload(
            rows, detail, running=runtime.RUN_ACTIVE and not runtime.STOP_REQUESTED, removal_ids=refs,
            instagram_tasks_per_account=runtime.CFG.get("instagram_tasks_per_account", 0))
        await _send_companion_payload(runtime.CLIENT, controller, payload)
    except Exception as error:
        if runtime.ACCESS is not None:
            runtime.ACCESS.sync_pending = True
        runtime.log.warning("Synchro d'état du compagnon impossible (%s)", type(error).__name__)


AUTH_MESSAGES = {
    "ok": "✅ {label} connecté sur cet appareil. Session enregistrée localement.",
    "timeout": "⌛ Connexion {label} non terminée dans le délai. Relance 🔐 Authentification "
               "ou utilise : python -m smm --login {domain}",
    "closed": "⚠️ Fenêtre {label} fermée avant la confirmation de connexion. Relance 🔐 Authentification.",
    "invalid": "⚠️ Instagram ne confirme pas le compte {label}. Il apparaît maintenant déconnecté. "
               "Reconnecte-toi dans Chromium, puis ferme la fenêtre.",
    "error": "⚠️ Connexion {label} non confirmée sur cet appareil. Dans le terminal du compagnon : "
             "python -m smm --login {domain}",
    "save_error": "⚠️ Impossible d’enregistrer {label} dans config.json. "
                  "Vérifie l’espace libre et les droits d’écriture du dossier, puis relance 🔐 Authentification.",
}


async def _run_auth(prof: dict, label: str, controller: int, created: bool = False,
                    open_existing: bool = False) -> None:
    domain = prof["domain"]
    key = automation.profile_key(prof)
    try:
        outcome = await runtime._open_auth_window(prof, wait_for_close=True)
    except Exception as error:
        try:
            verified = await automation.verified_instagram_username(
                prof, cfg=runtime.CFG, base=runtime.BASE)
        except Exception as verification_error:
            runtime.log.warning("Connexion %s interrompue après fermeture (%s, vérification %s)",
                                domain, type(error).__name__, type(verification_error).__name__)
            outcome = "error"
        else:
            if verified:
                prof["session_verified"] = True
                try:
                    if not created:
                        automation._save_config(runtime.CFG, runtime.BASE)
                except OSError as save_error:
                    runtime.log.warning("Enregistrement du profil impossible (%s)", type(save_error).__name__)
                    outcome = "save_error"
                else:
                    runtime.log.info("Session %s confirmée après fermeture du navigateur.", domain)
                    outcome = "ok"
            else:
                runtime.log.warning("Connexion %s impossible (%s)", domain, type(error).__name__)
                outcome = "error"
    if outcome not in AUTH_MESSAGES:
        outcome = "error"
    if outcome == "ok":
        try:
            detected = await automation.rename_generic_instagram_profile(prof, cfg=runtime.CFG, base=runtime.BASE)
            if created:
                automation.save_instagram_profile(prof, cfg=runtime.CFG, base=runtime.BASE)
            if detected:
                key = automation.profile_key(prof)
                label = f"Instagram @{detected}"
        except OSError as error:
            runtime.log.warning("Enregistrement du profil impossible (%s)", type(error).__name__)
            outcome = "save_error"
    message = AUTH_MESSAGES[outcome].format(label=label, domain=key)
    state = None
    if outcome in ("ok", "invalid", "closed", "timeout"):
        state = _companion_state([*runtime.connected_accounts(), key] if outcome == "ok" else None)
    if outcome == "ok":
        message += "\n" + "\n".join(_account_lines(state[0]))
    elif outcome == "invalid":
        message += "\n" + "\n".join(_account_lines(state[0]))
    try:
        if state is not None:
            await runtime._send_state_sync(controller, state=state)
        await runtime._send_controller_notice(runtime.CLIENT, controller, message)
    except Exception as error:
        runtime.log.warning("Réponse d’authentification non envoyée (%s)", type(error).__name__)


async def start_auth(domain: str, label: str, controller: int, account=None, *, open_existing: bool = False) -> None:
    """Connexion manuelle dans le navigateur de cet appareil."""
    prof = automation.find_login_profile(domain, runtime.CFG, account=account)
    if open_existing:
        key = f"{domain}:{account.casefold()}" if account else domain
        if not prof or automation.profile_key(prof) != key:
            await runtime._send_controller_notice(
                runtime.CLIENT, controller, "Profil retiré ou modifié. Rouvre 🔐 Authentification.")
            return
    created = False
    if not prof and domain == "instagram.com" and account:
        try:
            prof = automation.ensure_instagram_profile(account, cfg=runtime.CFG, base=runtime.BASE, persist=False)
            created = True
            if automation.profile_session_cookie_names(prof, runtime.BASE):
                automation.save_instagram_profile(prof, cfg=runtime.CFG, base=runtime.BASE)
                created = False
        except OSError as error:
            runtime.log.warning("Enregistrement du profil impossible (%s)", type(error).__name__)
            return await runtime._send_controller_notice(runtime.CLIENT, controller, AUTH_MESSAGES["save_error"].format(label=label))
        except (RuntimeError, ValueError) as error:
            runtime.log.warning("Création du profil Instagram impossible (%s)", type(error).__name__)
    if not prof:
        await runtime._send_controller_notice(
            runtime.CLIENT, controller, f"❌ Profil {label} introuvable dans la config de cet appareil.")
        return
    if (prof.get("session_verified") is False
            and automation.profile_session_cookie_names(prof, runtime.BASE)):
        open_existing = True
    connected = runtime.connected_accounts()
    key = automation.profile_key(prof)
    if key in connected and not open_existing:
        await runtime._send_controller_notice(
            runtime.CLIENT, controller,
            f"✅ {label} est déjà connecté sur cet appareil.\n"
            f"Aucune connexion nécessaire. Pour changer de compte, lance dans le terminal du compagnon : "
            f"python -m smm --login {key}\n" + networks_state(connected))
        return
    if runtime.AUTH_TASK is not None and not runtime.AUTH_TASK.done():
        await runtime._send_controller_notice(
            runtime.CLIENT, controller, "⏳ Une connexion est déjà en cours sur cet appareil. Termine-la d’abord.")
        return
    if runtime.RUN_ACTIVE or runtime.TASK_LOCK.locked():
        await runtime._send_controller_notice(
            runtime.CLIENT, controller,
            "⏳ Une tâche SMM ou une automatisation est en cours. Attends la fin ou touche Stop avant de te connecter.")
        return
    # Réserver la connexion avant le premier await.
    runtime.AUTH_TASK = asyncio.current_task()
    try:
        await runtime._send_controller_notice(
            runtime.CLIENT, controller,
            f"🌐 Ouverture de la fenêtre {label} sur ton appareil…\n"
            "Termine la connexion et les vérifications Instagram dans Chromium, puis ferme la fenêtre pour enregistrer la session. "
            "Ne saisis jamais ton mot de passe dans Telegram.")
    finally:
        runtime.AUTH_TASK = None
    _require_access()
    if runtime.SHUTDOWN_TASK is None:
        runtime.AUTH_TASK = asyncio.create_task(
            _run_auth(prof, label, controller, created=created, open_existing=open_existing))
