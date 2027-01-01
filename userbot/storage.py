"""Suivi des tâches, des validations et des doublons dans SQLite."""
from __future__ import annotations

import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from .. import userbot as runtime
from ..messages import SMM_TASK_TYPES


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
        db.execute("CREATE TABLE IF NOT EXISTS pending_follow (distributor INTEGER PRIMARY KEY,"
                   " message_id INTEGER NOT NULL, url TEXT NOT NULL, account TEXT NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS last_task_profile (distributor INTEGER PRIMARY KEY,"
                   " message_id INTEGER NOT NULL, url TEXT NOT NULL, account TEXT NOT NULL, label TEXT NOT NULL)")
        _init_restrictions(db)
        db.commit()


def db_action_counts() -> dict[str, int]:
    """Compter les actions du distributeur dans le mode courant, hors tâches ignorées."""
    prefix = f"{'dry' if runtime.DRY_RUN else 'live'}:{runtime.DISTRIBUTOR_ID}:*"
    with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
        # Les comptages par action doivent lire le même état, même si une tâche se termine.
        db.execute("BEGIN")
        return {
            action: db.execute(
                "SELECT COUNT(*) FROM seen WHERE action=? AND key GLOB ? AND key NOT GLOB '*:skip'",
                (action, prefix),
            ).fetchone()[0]
            for action in SMM_TASK_TYPES
        }


def db_new_task(message_id: int, url: str, action: str, *, record: bool = True, account=None) -> bool:
    """Vérifie le doublon ; ne réserve une tâche réelle qu'au moment de la lancer."""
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
        return cur.rowcount == 1


def last_task_profile():
    """Repère local à recouper avec le message exact dans la conversation."""
    with closing(sqlite3.connect(runtime.DB_PATH)) as db:
        return db.execute("SELECT message_id, url, account, label FROM last_task_profile WHERE distributor=?",
                          (runtime.DISTRIBUTOR_ID,)).fetchone()


def _mark_validated(key, action: str) -> None:
    """La réservation protège des doublons. Seule la validation alimente les statistiques.

    À chaque validation, les lignes live: au-delà des 200 plus récentes sont supprimées :
    la reprise ne consulte que les messages récents déjà traités.
    """
    distributor, message_id, url = key
    try:
        with closing(sqlite3.connect(runtime.DB_PATH)) as db, db:
            db.execute("UPDATE seen SET action=? WHERE key=?",
                       (action, f"live:{distributor}:{message_id}:{url}"))
            db.execute(
                "DELETE FROM seen WHERE key GLOB 'live:*' AND rowid NOT IN "
                "(SELECT rowid FROM seen WHERE key GLOB 'live:*' ORDER BY rowid DESC LIMIT 200)")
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
