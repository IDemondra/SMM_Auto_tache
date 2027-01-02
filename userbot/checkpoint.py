"""Une seule série locale, rattachée au compte Telegram et à ses deux bots."""
from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
import time
from contextlib import closing
from dataclasses import asdict, dataclass, field

from .. import userbot as runtime
from ..messages import SMM_RESUME_PREFIX, SMM_TASK_TYPES
from .relay import _send_companion_payload

LIFETIME = 24 * 3600


def init_db(db):
    db.execute("CREATE TABLE IF NOT EXISTS run_checkpoint ("
               "id INTEGER PRIMARY KEY CHECK(id=1), owner INTEGER, controller INTEGER, "
               "distributor INTEGER, expires INTEGER, state TEXT NOT NULL)")
    db.execute("DELETE FROM run_checkpoint WHERE expires<=?", (int(time.time()),))


def _identity():
    return runtime.SESSION_USER_ID, runtime.CONTROLLER_ID, runtime.DISTRIBUTOR_ID


def _enabled():
    return (not runtime.DRY_RUN and runtime.NETWORK == "instagram"
            and all(type(uid) is int and uid > 0 for uid in _identity()))


def prepare_like_streak(streak: dict, action: str, account: str | None) -> None:
    if action != "like" or streak.get("account") != account:
        streak.update(account=None, count=0)


@dataclass
class RunProgress:
    expires_at = 0
    target: int
    limit: int
    by_account: dict[str, dict[str, int]] = field(default_factory=dict)
    tried: list[str] = field(default_factory=list)
    label: str = ""
    account: str = ""
    through: int = 0
    pending: int = 0
    action: str = ""
    like_streak: dict = field(default_factory=lambda: {"account": None, "count": 0})

    @property
    def done(self):
        return sum(sum(row.values()) for row in self.by_account.values())

    def valid(self):
        return (all(type(n) is int and n >= 0 for n in (self.target, self.limit, self.through, self.pending))
                and self.target <= 10000 and self.limit <= 10000
                and isinstance(self.tried, list) and all(isinstance(label, str) for label in self.tried)
                and isinstance(self.label, str) and isinstance(self.account, str)
                and (not self.label or self.label in self.tried)
                and self.action in ("", "like", "comment")
                and bool(self.action) == bool(self.pending)
                and (not self.pending or (self.label and self.account))
                and isinstance(self.like_streak, dict)
                and isinstance(self.like_streak.get("account"), (str, type(None)))
                and type(self.like_streak.get("count")) is int and self.like_streak["count"] >= 0
                and isinstance(self.by_account, dict)
                and all(isinstance(row, dict) and all(k in SMM_TASK_TYPES and type(n) is int and n > 0
                                                     for k, n in row.items()) for row in self.by_account.values())
                and (not self.target or self.done < self.target)
                and self.through <= self.done + self.limit)

    def write(self, db):
        if self.target and self.done >= self.target:
            db.execute("DELETE FROM run_checkpoint")
            return
        db.execute("INSERT OR REPLACE INTO run_checkpoint VALUES(1,?,?,?,?,?)",
                   (*_identity(), int(time.time()) + LIFETIME, json.dumps(asdict(self), separators=(",", ":"))))

    def save(self):
        with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
            self.write(db)

    def select(self, label, account, through, tried):
        if (label, account) != (self.label, self.account):
            self.pending, self.action = 0, ""
        self.label, self.account, self.through = label, account, through
        self.tried = sorted(tried)
        self.save()

    def reserve(self, db, mid, action, account):
        # Enregistrer la rupture de la série même si le navigateur s'arrête en cours de tâche.
        prepare_like_streak(self.like_streak, action, account)
        # Les Follow ont déjà leur propre réservation. Une Story ne se rejoue pas.
        if account == self.account and action in ("like", "comment"):
            self.pending, self.action = mid, action
        else:
            self.pending, self.action = 0, ""
        self.write(db)

    def finish_attempt(self, mid):
        if self.pending == mid:
            self.pending, self.action = 0, ""
            self.save()

    def validated(self, db, label, action):
        row = self.by_account.setdefault(label, {})
        row[action] = row.get(action, 0) + 1
        self.pending, self.action = 0, ""
        self.write(db)


def begin(target):
    runtime.RESUME_TOKEN = None
    if not _enabled():
        return None
    progress = RunProgress(target, runtime.CFG.get("instagram_tasks_per_account", 0))
    progress.save()
    return progress


def load():
    if not _enabled():
        return None
    with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
        now = int(time.time())
        db.execute("DELETE FROM run_checkpoint WHERE expires<=? OR expires>?", (now, now + LIFETIME))
        row = db.execute("SELECT state, expires FROM run_checkpoint WHERE owner=? AND controller=? AND distributor=?",
                         _identity()).fetchone()
        if row:
            try:
                state = RunProgress(**json.loads(row[0]))
                if state.valid():
                    state.expires_at = row[1]
                    return state
            except (TypeError, ValueError, RecursionError):
                pass
            db.execute("DELETE FROM run_checkpoint")
    return None


def clear():
    runtime.RESUME_TOKEN = runtime.RUN_PROGRESS = None
    if all(_identity()):
        try:
            with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
                db.execute("DELETE FROM run_checkpoint WHERE owner=? AND controller=? AND distributor=?", _identity())
        except sqlite3.Error as error:
            runtime.log.warning("Suppression de la sauvegarde impossible (%s)", type(error).__name__)


def remove_profile(db, key, names):
    row = db.execute("SELECT state FROM run_checkpoint").fetchone()
    if not row:
        return
    try:
        state = RunProgress(**json.loads(row[0]))
        if (state.valid() and state.account != key and not names.intersection(state.by_account)
                and not names.intersection(state.tried)):
            return
    except (TypeError, ValueError, RecursionError):
        pass
    db.execute("DELETE FROM run_checkpoint")


def _expire_offer(token):
    if runtime.RESUME_TOKEN == token and load() is None:
        runtime.RESUME_TOKEN = None


async def offer():
    if runtime.RUN_ACTIVE or runtime.STOP_REQUESTED or not runtime.ACCESS or not runtime.ACCESS.active:
        return
    state = load()
    if state is None:
        return
    runtime.RESUME_TOKEN = secrets.token_hex(12)
    asyncio.get_running_loop().call_later(max(0, state.expires_at - time.time()), _expire_offer, runtime.RESUME_TOKEN)
    payload = f"{SMM_RESUME_PREFIX}{runtime.RESUME_TOKEN}:{state.done}:{state.target}"
    try:
        await _send_companion_payload(runtime.CLIENT, runtime.CONTROLLER_ID, payload)
    except Exception as error:
        runtime.log.warning("Proposition de reprise non transmise (%s)", type(error).__name__)

