"""Connexion Telegram et identification des interlocuteurs."""
from __future__ import annotations

import asyncio
import logging
import os
import re
import sys
from pathlib import Path

from .. import automation
from .. import userbot as runtime
from ..access import REVOKED, CompanionAccess
from ..config import configure_console, load_config
from ..config.paths import prepare_data
from ..messages import SMM_ACTIONS, SMM_REVOKED
from . import checkpoint
from .delivery import AccessPaused, _console_text
from .history import LiveReplies
from .navigation import test_navigation
from .parsing import _flatten_buttons, extract_task_urls
from .relay import _report_distributor_missing
from .storage import db_init_seen


class _ConsoleHandler(logging.StreamHandler):
    """Regroupe les messages du transport et de l’émetteur pour une même coupure."""

    _phase = ""

    def _connection_message(self, text: str) -> str | None:
        if text.startswith(("Server closed the connection", "The server closed the connection while sending",
                            "Connection closed while receiving data", "Connection closed while sending data")):
            if self._phase in ("lost", "retrying", "closing"):
                return ""
            self._phase = "lost"
            return "Oups, connexion perdue !"
        if text.startswith("Automatic reconnection failed"):
            self._phase = ""
            return "Échec de la reconnexion. Vérifie ta connexion Internet."
        if text.startswith("Connection to ") and text.endswith(" complete!"):
            self._phase = ""
            return "Connexion établie."
        if text.startswith("Connecting to ") and not self._phase:
            self._phase = "connecting"
            return "Connexion en cours..."
        if text.startswith(("Closing current connection to begin reconnect", "Connecting to ",
                            "Failed reconnection attempt ")) or re.match(r"Attempt \d+ at connecting failed:", text):
            if self._phase == "retrying":
                return ""
            self._phase = "retrying"
            return "Tentative de reconnexion..."
        if " during disconnect: " in text and self._phase:
            return ""
        if text.startswith("Disconnecting from "):
            self._phase = "closing"
            return ""
        if text.startswith("Disconnection from ") and text.endswith(" complete!"):
            self._phase = ""
            return "Déconnexion terminée."
        return None

    def emit(self, record: logging.LogRecord) -> None:
        if record.name not in ("telethon.network.connection.connection", "telethon.network.mtprotosender"):
            return super().emit(record)
        line = self._connection_message(record.getMessage())
        if line is None:
            return super().emit(record)
        if line:
            try:
                self.stream.write(line + self.terminator)
                self.flush()
            except Exception:
                self.handleError(record)


async def _receive_distributor_message(msg):
    """Terminer le traitement des alertes et preuves avant de réveiller la boucle."""
    menu = runtime.RUN_MENU
    if runtime.RUN_ACTIVE and extract_task_urls(msg):
        await runtime._process_flagged([msg])
    else:
        await runtime.on_message(msg)
    if menu and menu is runtime.RUN_MENU and runtime.RUN_ACTIVE and runtime.LIVE_REPLIES:
        runtime.LIVE_REPLIES.add(msg)


def _env_bool(name: str, default: bool) -> bool:
    value = os.getenv(name, "").strip().lower()
    if value in ("1", "true", "yes", "oui"):
        return True
    if value in ("0", "false", "no", "non"):
        return False
    return default


def _distributor_target():
    """Distributeur figé en dur pour cette installation : pas de réglage .env."""
    return runtime.DEFAULT_DISTRIBUTOR_USERNAME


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
    peer = await runtime.resolve_distributor(
        client, "DemondraBot",
        hint="Ouvre la conversation avec @DemondraBot dans Telegram puis relance le compagnon.")
    if (not getattr(peer, "bot", False) or peer.id == distributor_id or
            peer.id != runtime.DEFAULT_CONTROLLER_ID):
        raise RuntimeError("Le bot de commande ne correspond pas à l’identifiant attendu.")
    return peer


def load_settings(base: Path, *, legacy: bool = False) -> dict:
    runtime.load_env(base)
    cfg = load_config(base, fallback=None if legacy else runtime.CONFIG_EXAMPLE)
    token = os.getenv("SMM_REPORT_BOT_TOKEN", "").strip()
    chat_id = os.getenv("SMM_REPORT_CHAT_ID", "").strip()
    if legacy:
        token = token or os.getenv("BOT_TOKEN", "")
        chat_id = chat_id or os.getenv("OWNER_ID", "")
    try:
        cfg["_report_chat_id"] = int(chat_id or 0)
    except ValueError:
        raise SystemExit("L’identifiant du chat de rapport doit être numérique.") from None
    cfg["_report_token"] = token
    return cfg


async def main(base: Path | None = None, *, legacy: bool = False) -> None:
    runtime.BASE = base if base is not None else prepare_data()
    runtime.CONTROLLER_ID = None
    runtime.SHUTDOWN_TASK = None
    runtime.DB_PATH = runtime.BASE / "smm_tasks.db"
    configure_console()
    console = _ConsoleHandler()
    console.addFilter(lambda record: not (
        record.name == "telethon.client.users" and record.levelno == logging.INFO
        and re.fullmatch(r"Sleeping (?:early )?for .+ flood wait", record.getMessage())
    ))
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[console])
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("telethon.client.uploads").setLevel(logging.WARNING)
    runtime.CFG = load_settings(runtime.BASE, legacy=legacy)
    if "--login" in sys.argv:
        arg = sys.argv.index("--login") + 1
        if arg >= len(sys.argv):
            raise SystemExit("Usage : python -m smm --login <domaine>")
        await automation.manual_login(sys.argv[arg], cfg=runtime.CFG, base=runtime.BASE)
        return
    api_id = os.getenv("TELEGRAM_API_ID", "") or runtime.DEFAULT_TELEGRAM_API_ID
    api_hash = os.getenv("TELEGRAM_API_HASH", "") or runtime.DEFAULT_TELEGRAM_API_HASH
    target = _distributor_target()
    if not api_id or not api_hash:
        raise SystemExit("Identifiants Telegram intégrés absents du code du compagnon.")
    runtime.DRY_RUN = _env_bool("SMM_DRY_RUN", False)  # réel par défaut : la commande seule suffit, SMM_DRY_RUN=true réactive la lecture seule
    runtime.AUTO_NAVIGATE = not runtime.DRY_RUN and _env_bool("SMM_AUTO_NAVIGATE", False)
    if runtime.DRY_RUN and ("--test-nav" in sys.argv or "--test-click" in sys.argv):
        raise SystemExit("Ces options utilisent Telegram en direct. Le compagnon est en mode test.")
    db_init_seen()
    try:
        from telethon import TelegramClient
    except ImportError as e:
        raise SystemExit("Telethon introuvable : pip install telethon") from e
    session_file = runtime.BASE / "smm_session.session"
    runtime.CLIENT = TelegramClient(str(session_file), int(api_id), api_hash,
                                    connection_retries=None, retry_delay=2)
    print("📱 Connexion à TON compte Telegram : entre ton numéro international,")
    print("   puis saisis dans ce terminal le code reçu dans ton application Telegram.")
    print("   Une session existante sera réutilisée. N’envoie jamais ton code à un bot.")
    print("   La session sera sauvegardée localement et révocable dans Telegram.")
    try:
        await runtime.CLIENT.start()  # Téléphone, code et éventuel mot de passe saisis localement.
        identity = await runtime.CLIENT.get_me(input_peer=True)
        if not identity or not identity.user_id:
            raise SystemExit("Compte Telegram introuvable. Reconnecte la session du compagnon.")
        runtime.SESSION_USER_ID = identity.user_id
        try:
            entity = await runtime.resolve_distributor(runtime.CLIENT, target)
        except RuntimeError as error:
            await _report_distributor_missing(runtime.CLIENT, target)
            raise SystemExit(f"❌ {error}") from None
        if not getattr(entity, "bot", False):
            raise SystemExit("L'identifiant configuré ne correspond pas à un bot Telegram.")
        await runtime.listen(entity)
    finally:
        runtime.SESSION_USER_ID = None
        if runtime.SHUTDOWN_TASK is not None:
            if await runtime.SHUTDOWN_TASK:
                try:
                    for suffix in ("", "-journal", "-wal", "-shm"):
                        session_file.with_suffix(".session" + suffix).unlink(missing_ok=True)
                except OSError:
                    raise SystemExit("Impossible de supprimer la session Telegram locale. "
                                     "Vérifie qu’aucun autre compagnon ne l’utilise.") from None
                print("🗑 Session Telegram supprimée. Relance le compagnon pour te connecter.")
        else:
            await runtime.CLIENT.disconnect()


async def listen(entity) -> None:
    from telethon import events

    try:
        peer = await runtime.resolve_controller(runtime.CLIENT, entity.id)
    except RuntimeError as error:
        raise SystemExit(f"Compagnon arrêté. {error}") from None
    access = CompanionAccess(runtime.CLIENT, peer)
    await access.open()
    runtime.ACCESS = access
    runtime.CONTROLLER_ID = peer.id
    runtime.DISTRIBUTOR_ID = entity.id
    runtime.DISTRIBUTOR_ENTITY = entity
    runtime.GUARD.restore(entity.id)
    runtime.STOP_REQUESTED = False
    handlers = set()

    @runtime.CLIENT.on(events.NewMessage(chats=peer, outgoing=True, forwards=False))
    async def wake_control(event):
        # La saisie réveille uniquement la lecture. Seule la réponse du bot donne l'ordre.
        text = (event.raw_text or "").strip()
        if text in ("⏹ Stop", SMM_ACTIONS["stop"], SMM_ACTIONS["stats"]) or re.fullmatch(r"[0-9]{1,5}", text):
            access.command_ready.set()

    @runtime.CLIENT.on(events.UserUpdate(chats=peer))
    async def wake_inline_control(event):
        if event.typing:
            access.command_ready.set()

    async def receive_controls():
        while True:
            command = await access.next_command()
            if runtime.SHUTDOWN_TASK is not None:
                return
            try:
                await runtime.control(command, peer.id)
            except AccessPaused:
                continue  # Le contrôle de présence se charge de rétablir le canal.
            except Exception as error:
                runtime.log.warning("Commande non traitée (%s)", type(error).__name__)

    @runtime.CLIENT.on(events.NewMessage(chats=peer, from_users=peer, incoming=True, forwards=False))
    async def handle_control(event):
        text = (event.raw_text or "").strip()
        if text == SMM_REVOKED:
            access.revoked.set()
            return
        if not access.active or runtime.SHUTDOWN_TASK is not None or not text.startswith("DemondraBot · "):
            return
        start_command = "DemondraBot · " + SMM_ACTIONS["start"]
        if text == start_command or text.startswith(start_command + " : "):
            try:
                await event.message.delete()
            except Exception as error:
                runtime.log.warning("Commande de démarrage non supprimée (%s)", type(error).__name__)
        handlers.add(asyncio.current_task())
        try:
            await runtime.control(text, peer.id)
        finally:
            handlers.discard(asyncio.current_task())
        if text == "DemondraBot · " + SMM_ACTIONS["status"]:
            try:
                await event.message.delete()
            except Exception as error:
                runtime.log.warning("Message-relais Mon statut non supprimé (%s)", type(error).__name__)

    session = asyncio.create_task(_run_session(entity, access, handlers))
    controls = asyncio.create_task(receive_controls())
    monitor = asyncio.create_task(access.watch(runtime._send_state_sync))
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
        runtime.STOP_REQUESTED = True
        runtime.RUN_ACTIVE = False
        runtime.LIVE_REPLIES = None
        runtime.ACCESS = None
        access.deadline = 0
        tasks = [t for t in (monitor, revoked, session, controls, runtime.AUTOMATION_TASK, runtime.AUTH_TASK, *handlers)
                 if t is not None]
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        if access.revoked.is_set():
            checkpoint.clear()
        runtime.RUN_PROGRESS = runtime.RESUME_TOKEN = None
        runtime.PENDING_PROOF.clear()
        runtime.COMPLETE_PENDING.clear()
        runtime.PROOF_BACK_SENT.clear()
        if runtime.SHUTDOWN_TASK is None:
            await access.close()
        runtime.CONTROLLER_ID = None


async def _run_session(entity, access: CompanionAccess, handlers: set) -> None:
    from telethon import events

    if "--test-nav" in sys.argv:
        print("🧪 TEST NAVIGATION : Tasks -> choix du réseau -> étape suivante…")
        step1, step2, step3 = await test_navigation(runtime.CLIENT, entity, runtime.NETWORK)
        for label, replies in (("Après Tasks", step1), ("Après choix réseau", step2),
                               ("Après choix compte", step3)):
            print(f"📥 {label} : {len(replies)} réponse(s)")
            for m in replies:
                boutons = [_console_text(str(getattr(b, "text", "?"))) for b in _flatten_buttons(m)]
                response = _console_text(m.text or "")
                print(f"   {response[:300]}")
                if boutons:
                    print(f"   boutons : {boutons}")
        return
    if "--test-click" in sys.argv:
        print("🧪 TEST RÉEL : envoi de « 📝Tasks📝 » (équivalent du clic sur le bouton du bas)…")
        replies = await runtime.test_click(runtime.CLIENT, entity)
        if replies:
            for m in replies:
                boutons = [_console_text(str(getattr(b, "text", "?"))) for b in _flatten_buttons(m)]
                response = _console_text(m.text or "")
                print(f"📥 Réponse Telegram : {response[:300]}")
                if boutons:
                    print(f"   boutons : {boutons}")
        else:
            print("⏰ Aucune réponse du distributeur dans le délai imparti.")
        return

    runtime.log.info("Compagnon connecté. Dans @DemondraBot, envoie /start puis touche 📊 Mon statut.")
    await runtime._send_state_sync(access.peer.id)
    await checkpoint.offer()

    @runtime.CLIENT.on(events.MessageEdited(chats=entity, incoming=True, forwards=False))
    @runtime.CLIENT.on(events.NewMessage(chats=entity, outgoing=True, pattern=r"(?i)^/fix_"))
    async def intervention(event):
        if access.active and runtime.SHUTDOWN_TASK is None:
            await runtime._process_flagged([event.message])

    @runtime.CLIENT.on(events.NewMessage(chats=entity, incoming=True))
    async def handler(event):
        if access.active and runtime.SHUTDOWN_TASK is None:
            handlers.add(asyncio.current_task())
            try:
                await _receive_distributor_message(event.message)
            finally:
                handlers.discard(asyncio.current_task())

    runtime.LIVE_REPLIES = LiveReplies()
    runtime.log.info("Écoute des tâches — dry_run=%s auto_navigate=%s réseau=%s",
             runtime.DRY_RUN, runtime.AUTO_NAVIGATE, runtime.NETWORK)
    # Conserver la connexion pour signaler la fermeture avant la déconnexion de main().
    await asyncio.shield(runtime.CLIENT.disconnected)
