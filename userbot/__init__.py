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
import logging
import random as random
import re
import secrets as secrets
import sqlite3 as sqlite3
import sys as sys
import time as time
from collections import Counter, defaultdict
from contextlib import closing as closing
from dataclasses import dataclass as dataclass
from datetime import datetime as datetime
from datetime import timezone as timezone
from itertools import chain as chain
from pathlib import Path as Path
from typing import Literal
from urllib.parse import urlparse as urlparse

from .. import automation
from .. import comments as comments
from ..access import REVOKED as REVOKED
from ..access import CompanionAccess
from ..config import configure_console as configure_console
from ..config import load_config as load_config
from ..config import load_env as load_env
from ..config.paths import DATA_DIR, ROOT
from ..messages import SMM_ACCESS_PREFIX as SMM_ACCESS_PREFIX
from ..messages import SMM_ACTIONS as SMM_ACTIONS
from ..messages import SMM_AUTH_NETWORKS as SMM_AUTH_NETWORKS
from ..messages import SMM_AUTH_PREFIX as SMM_AUTH_PREFIX
from ..messages import SMM_OFFLINE_PREFIX as SMM_OFFLINE_PREFIX
from ..messages import SMM_REPORT_PREFIX as SMM_REPORT_PREFIX
from ..messages import SMM_REVOKED as SMM_REVOKED
from ..messages import TASK_COUNT_HINT as TASK_COUNT_HINT
from ..messages import account_status_lines as account_status_lines
from ..messages import automation_summary as automation_summary
from ..messages import companion_state_payload as companion_state_payload
from ..messages import distributor_account_status as distributor_account_status
from ..messages import flagged_account as flagged_account
from ..messages import send_report as send_report
from .accounts import _account_key_for as _account_key_for
from .accounts import _matching_accounts as _matching_accounts
from .guards import _process_flagged as _process_flagged
from .guards import DistributorGuard, _remember_flagged as _remember_flagged
from .accounts import _rotation_profiles as _rotation_profiles
from .auth import AUTH_MESSAGES as AUTH_MESSAGES
from .auth import _companion_state as _companion_state
from .auth import _open_auth_window as _open_auth_window
from .auth import _run_auth as _run_auth
from .auth import _send_state_sync as _send_state_sync
from .auth import _wait_for_session as _wait_for_session
from .auth import connected_accounts as connected_accounts
from .auth import connected_networks as connected_networks
from .auth import networks_state as networks_state
from .auth import start_auth as start_auth
from .commands import control as control
from .connection import _distributor_target as _distributor_target
from .connection import _env_bool as _env_bool
from .connection import listen as listen
from .connection import load_settings as load_settings
from .connection import main as main
from .connection import resolve_controller as resolve_controller
from .connection import resolve_distributor as resolve_distributor
from .delivery import _note_flood_wait as _note_flood_wait
from .delivery import _wait_while_running as _wait_while_running
from .delivery import report_owner as report_owner
from .history import _history_messages as _history_messages
from .history import _note_poll_duration as _note_poll_duration
from .history import _sleep_poll as _sleep_poll
from .history import send_and_wait as send_and_wait
from .history import test_click as test_click
from .incoming import on_message as on_message
from .loop import _automation_loop as _automation_loop
from .loop import _task_replies as _task_replies
from .navigation import _navigate as _navigate
from .navigation import _resume_follow as _resume_follow
from .navigation import test_navigation as test_navigation
from .parsing import extract_task_urls as extract_task_urls
from .parsing import guess_action as guess_action
from .parsing import parse_reward as parse_reward
from .proofs import _PendingConfirmation
from .relay import _report_distributor_missing as _report_distributor_missing
from .relay import _send_controller_notice as _send_controller_notice
from .relay import _shutdown_companion as _shutdown_companion
from .storage import _now as _now
from .storage import _pending_account as _pending_account
from .storage import db_init_seen as db_init_seen
from .storage import db_new_skip as db_new_skip
from .storage import db_new_task as db_new_task
from .tasks import _count_executed_task as _count_executed_task
from .tasks import execute_and_validate as execute_and_validate
from .tasks import execute_task as execute_task

BASE = DATA_DIR
CONFIG_EXAMPLE = ROOT / "config.example.json"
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
PENDING_PROOF: dict = {}  # (distributeur, message, URL) -> (capture, expiration, automatisation, pseudo)
COMPLETE_PENDING: dict[tuple, _PendingConfirmation] = {}
TASK_LOCK = asyncio.Lock()
AUTH_TASK = None
LAST_FINISHED = None
LAST_TASK = None
NETWORK = "instagram"
DRY_RUN = False
AUTO_NAVIGATE = False
RUN_TARGET = 0  # nombre de tâches demandé avec ▶ Commencer l'automatisation
RUN_DONE = 0  # tâches prises en charge pendant la boucle en cours
RUN_COUNTS: Counter[str] = Counter()
RUN_BY_ACCOUNT: dict[str, Counter[str]] = defaultdict(Counter)
LIKE_STREAK: dict = {"account": None, "count": 0}  # Like consécutifs du compte : alternance réel/visite seule
RUN_DIAGNOSTICS = None
SESSION_USER_ID = None
RUN_PROGRESS = None
RESUME_TOKEN = None
RUN_ACTIVE = False
STOP_REQUESTED = False
AUTOMATION_TASK = None
RUN_BROWSER: automation.TaskBrowser | None = None
RUN_MENU = None  # Même sélection pour la boucle et les alertes reçues en direct.
LIVE_REPLIES = None  # Disponible uniquement quand l'écoute du distributeur est installée.
POLL_INTERVAL = 2.0  # Espacement minimal entre deux lectures d'historique ; relevé après un ralentissement Telegram.
LAST_HISTORY_CALL = 0.0
SHUTDOWN_TASK: asyncio.Task[bool] | None = None
DISTRIBUTOR_ENTITY = None
SELECTED_ACCOUNT = None  # profil choisi chez le distributeur pour les tâches suivantes
FLAGGED_ACCOUNTS: set[str] = set()  # comptes signalés (story/Pending VIP) à ignorer dans la boucle
GUARD = DistributorGuard()
PROOF_BACK_SENT: set[tuple[int, int]] = set()  # ❌ preuve exigée sans capture : Back déjà envoyé pour ce message
BLOCKED_ACCOUNTS: dict[str, str] = {}  # sessions Instagram à vérifier avant de rejoindre une prochaine rotation
VALIDATE_WORDS = ("done", "check", "complete", "completed", "verify", "submit", "finish",
                  "terminé", "valider", "fait")
UPLOAD_WORDS = ("upload", "send", "screenshot", "capture", "envoyer", "upload screenshot",
                "send screenshot", "envoyer une capture")
COMPLETE_WORDS = ("complet", "complete", "completed")  # bouton vert du distributeur après la preuve
SKIP_WORDS = ("skip", "passer", "ignorer")
BACK_WORDS = ("back", "retour")  # bouton de sortie du distributeur
_FOLLOW_ACTION_RE = re.compile(r"\bAction\s*:\s*Follow the profile\b", re.I)
_PROOF_SAVED_RE = re.compile(r"\bscreenshots? saved successfully\b", re.I)
_PROOF_WORDS = re.compile(r"\b(screenshots?|captures?|proofs?|preuves?|скриншот[а-я]*)\b", re.I)
_COMPLETION_RECEIPT_RE = re.compile(
    r"^\W*(?:thank you for completing the task\s*:|your balance has been replenished\b)", re.I)
TaskResult = Literal["next", "proof", "skip", "failed"]
