"""Suivi des tâches, des validations et des doublons dans SQLite."""
from __future__ import annotations

import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone

from .. import userbot as runtime
from ..messages import SMM_TASK_TYPES
from . import checkpoint

HISTORY_LIMIT = 200


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _init_restrictions(db) -> None:
    db.execute("CREATE TABLE IF NOT EXISTS instagram_restrictions ("
               "id INTEGER PRIMARY KEY, account TEXT NOT NULL, reason TEXT NOT NULL, created_at TEXT NOT NULL)")


def record_restriction(account: str, reason: str) -> None:
    try:
        with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
            _init_restrictions(db)
            db.execute("INSERT INTO instagram_restrictions (account, reason, created_at) VALUES (?, ?, ?)",
                       (account, reason, _now()))
    except sqlite3.Error as error:
        runtime.log.warning("Historique Instagram indisponible (%s)", type(error).__name__)


def db_init_seen() -> None:
    with closing(sqlite3.connect(runtime.DB_PATH)) as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS seen (key TEXT PRIMARY KEY, url TEXT,"
            " action TEXT, created_at TEXT)"
        )
        db.execute("CREATE INDEX IF NOT EXISTS seen_stats ON seen(action, key) "
                   "WHERE key NOT GLOB '*:skip'")
        db.execute("CREATE TABLE IF NOT EXISTS recent_validations ("
                   "id INTEGER PRIMARY KEY, distributor INTEGER NOT NULL, action TEXT NOT NULL)")
        db.execute("CREATE INDEX IF NOT EXISTS validation_order ON recent_validations(distributor, id)")
        db.execute("CREATE TABLE IF NOT EXISTS pending_follow (distributor INTEGER PRIMARY KEY,"
                   " message_id INTEGER NOT NULL, url TEXT NOT NULL, account TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS last_task_profile (distributor INTEGER PRIMARY KEY,"
                   " message_id INTEGER NOT NULL, url TEXT NOT NULL, account TEXT NOT NULL, label TEXT NOT NULL)")
        _init_restrictions(db)
        checkpoint.init_db(db)
        db.commit()


def _seen_actions(db, prefix: str, exclude: str = "") -> list[str]:
    """Lire les anciens historiques et les détections en lecture seule."""
    placeholders = ",".join("?" for _ in SMM_TASK_TYPES)
    rows = db.execute(
        "SELECT action FROM seen WHERE key GLOB ? AND key != ? AND key NOT GLOB '*:skip' "
        f"AND action IN ({placeholders}) ORDER BY rowid DESC LIMIT ?",
        (prefix, exclude, *SMM_TASK_TYPES, HISTORY_LIMIT),
    )
    return [action for action, in rows]


def db_action_counts() -> dict[str, int]:
    """Les validations et les réservations de tâches ont des historiques indépendants."""
    distributor = runtime.DISTRIBUTOR_ID
    with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
        db.execute("BEGIN")
        if runtime.DRY_RUN:
            counts = Counter(_seen_actions(db, f"dry:{distributor}:*"))
        else:
            counts = dict(db.execute("SELECT action, COUNT(*) FROM recent_validations "
                                     "WHERE distributor=? GROUP BY action", (distributor,)))
            if not counts:
                counts = Counter(_seen_actions(db, f"live:{distributor}:*"))
    return {action: counts.get(action, 0) for action in SMM_TASK_TYPES}


def db_new_task(message_id: int, url: str, action: str, *, record: bool = True, account=None) -> bool:
    """Vérifie le doublon ; ne réserve une tâche réelle qu'au moment de la lancer."""
    if runtime.RUN_PROGRESS and runtime.RUN_PROGRESS.pending == message_id:
        # Même si le distributeur a édité le lien, ce message a déjà pu déclencher une action.
        return False
    prefix = f"{'dry' if runtime.DRY_RUN else 'live'}:{runtime.DISTRIBUTOR_ID}:{message_id}:"
    key = prefix + url
    blocked_by = (key, key) if runtime.DRY_RUN else (f"{message_id}:{url}", prefix + "skip")
    with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
        if not record:
            return db.execute("SELECT 1 FROM seen WHERE key IN (?, ?, ?)", (key, *blocked_by)).fetchone() is None
        cur = db.execute(
            "INSERT OR IGNORE INTO seen SELECT ?, ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM seen WHERE key IN (?, ?))",
            (key, url, action if runtime.DRY_RUN else "pending", _now(), *blocked_by),
        )
        if cur.rowcount and not runtime.DRY_RUN and account:
            binding = (runtime.DISTRIBUTOR_ID, message_id, url, account)
            if action == "follow":
                db.execute("INSERT OR REPLACE INTO pending_follow VALUES (?, ?, ?, ?)", binding)
            label = getattr(runtime.RUN_BROWSER, "_users", {}).get(account)
            if runtime.RUN_ACTIVE and isinstance(label, str) and label:
                db.execute("INSERT OR REPLACE INTO last_task_profile VALUES (?, ?, ?, ?, ?)", (*binding, label))
                if runtime.RUN_PROGRESS:
                    runtime.RUN_PROGRESS.reserve(db, message_id, action, account)
        return cur.rowcount == 1


def last_task_profile():
    """Repère local à recouper avec le message exact dans la conversation."""
    with closing(sqlite3.connect(runtime.DB_PATH)) as db:
        return db.execute("SELECT message_id, url, account, label FROM last_task_profile WHERE distributor=?",
                          (runtime.DISTRIBUTOR_ID,)).fetchone()


def interrupted_task(mid: int, url: str, action: str, account: str) -> bool:
    state = runtime.RUN_PROGRESS
    if (not runtime.RUN_ACTIVE or not state or action not in ("like", "comment")
            or (mid, action, account) != (state.pending, state.action, state.account)):
        return False
    if last_task_profile() != (mid, url, account, state.label):
        return False
    with closing(sqlite3.connect(runtime.DB_PATH)) as db:
        return db.execute("SELECT 1 FROM seen WHERE key=? AND action='pending'",
                          (f"live:{runtime.DISTRIBUTOR_ID}:{mid}:{url}",)).fetchone() is not None


def _mark_validated(key, action: str, username=None) -> None:
    """Enregistrer une seule fois la validation et borner les deux historiques dans la même transaction."""
    if action not in SMM_TASK_TYPES:
        return
    distributor, message_id, url = key
    task = f"live:{distributor}:{message_id}:{url}"
    prefix = f"live:{distributor}:*"
    try:
        with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
            updated = db.execute("UPDATE seen SET action=? WHERE key=? AND action='pending'", (action, task))
            if not updated.rowcount:
                return
            if runtime.RUN_PROGRESS and username is not None and runtime.RUN_ACTIVE:
                runtime.RUN_PROGRESS.validated(db, username, action)
            # Au premier succès, reprendre les anciennes validations avant de nettoyer les réservations.
            if not db.execute("SELECT 1 FROM recent_validations WHERE distributor=? LIMIT 1", (distributor,)).fetchone():
                previous = _seen_actions(db, prefix, exclude=task)
                db.executemany("INSERT INTO recent_validations(distributor, action) VALUES (?, ?)",
                               ((distributor, name) for name in reversed(previous)))
            db.execute("INSERT INTO recent_validations(distributor, action) VALUES (?, ?)", (distributor, action))
            db.execute(
                "DELETE FROM recent_validations WHERE distributor=? AND id <= "
                "(SELECT id FROM recent_validations WHERE distributor=? ORDER BY id DESC LIMIT 1 OFFSET ?)",
                (distributor, distributor, HISTORY_LIMIT),
            )
            db.execute(
                "DELETE FROM seen WHERE key GLOB ? AND rowid <= "
                "(SELECT rowid FROM seen WHERE key GLOB ? ORDER BY rowid DESC LIMIT 1 OFFSET ?)",
                (prefix, prefix, HISTORY_LIMIT),
            )
    except sqlite3.Error as error:
        runtime.log.warning("Statistiques non enregistrées (%s)", type(error).__name__)


def _pending_account(key):
    with closing(sqlite3.connect(runtime.DB_PATH)) as db:
        row = db.execute("SELECT account FROM pending_follow WHERE distributor=? AND message_id=? AND url=?",
                         key).fetchone()
    return row[0] if row else None


def _close_pending_follow(message_id):
    with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
        db.execute("DELETE FROM pending_follow WHERE distributor=? AND message_id=?", (runtime.DISTRIBUTOR_ID, message_id))


def _discard_follow(message_id: int) -> None:
    """Une preuve tardive ne doit jamais valider une tâche abandonnée."""
    for pending in (runtime.PENDING_PROOF, runtime.COMPLETE_PENDING):
        for key in list(pending):
            if key[:2] == (runtime.DISTRIBUTOR_ID, message_id):
                del pending[key]
    try:
        _close_pending_follow(message_id)
    except sqlite3.Error as error:
        runtime.log.warning("Suivi de l’abonnement non effacé (%s)", type(error).__name__)


def db_new_skip(message_id: int, url: str, action: str) -> bool:
    """Réserve un seul Skip par message et respecte aussi l'ancien historique par lien."""
    prefix = f"live:{runtime.DISTRIBUTOR_ID}:{message_id}:"
    with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
        result = db.execute(
            "INSERT OR IGNORE INTO seen SELECT ?, ?, ?, ? "
            "WHERE NOT EXISTS (SELECT 1 FROM seen WHERE key GLOB ? OR key GLOB ?)",
            (prefix + "skip", url, action, _now(), prefix + "*", f"{message_id}:*"),
        )
        return result.rowcount == 1
