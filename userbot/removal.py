"""Retrait local d’un profil Instagram désigné par sa clé exacte."""
from __future__ import annotations

import asyncio
import json
import secrets
import shutil
import sqlite3
from contextlib import ExitStack, closing
from pathlib import Path

from .. import automation
from .. import userbot as runtime
from ..automation.profiles import screenshot_prefix
from ..config.paths import profile_path


class RemovalError(Exception):
    """Motif de refus affichable dans Telegram."""


def _checked(path: Path) -> Path:
    absolute = path.absolute()
    if path.is_symlink() or path.resolve() != absolute:
        raise RemovalError("Retrait refusé. Un chemin de stockage est redirigé.")
    return absolute


def _profile_paths(prof: dict, base: Path, others: list[dict]) -> list[Path]:
    root = _checked(profile_path(base, "sessions"))
    paths = []
    for field in ("user_data_dir", "cookies_file"):
        value = prof.get(field)
        if not value:
            continue
        path = _checked(profile_path(base, value))
        directory = field == "user_data_dir"
        legacy_cookie = path.parent == base and path.name.endswith("_cookies.json")
        if (Path(value).is_absolute() or path.parent != root and (directory or not legacy_cookie)
                or (not directory and path.suffix != ".json")
                or (path.exists() and not (path.is_dir() if directory else path.is_file()))):
            raise RemovalError("Retrait refusé. Vérifie les chemins du profil dans config.json.")
        for other in others:
            for key in ("user_data_dir", "cookies_file"):
                if not other.get(key):
                    continue
                sibling = profile_path(base, other[key]).resolve()
                if path == sibling or path in sibling.parents or sibling in path.parents:
                    raise RemovalError("Retrait refusé. Un autre profil utilise les mêmes fichiers.")
        if path.exists():
            paths.append(path)
    return paths


def _labels(prof: dict) -> set[str]:
    return {str(prof.get(field) or "").strip().lstrip("@").casefold()
            for field in ("account", "label", "distributor_label", "username")} - {""}


def _purge_history(db, key: str, names: set[str], admin_db: Path | None) -> list[tuple]:
    if admin_db and admin_db.exists():
        db.execute("ATTACH DATABASE ? AS server", (str(_checked(admin_db)),))
    db.execute("BEGIN IMMEDIATE")
    if admin_db and admin_db.exists():
        if db.execute("SELECT 1 FROM server.tasks WHERE account=? AND status IN ('queued','running')", (key,)).fetchone():
            raise RemovalError("Une tâche de ce profil est en attente. Réessaie après sa fin.")
        db.execute("DELETE FROM server.tasks WHERE account=?", (key,))
    tables = {row[0] for row in db.execute("SELECT name FROM main.sqlite_master WHERE type='table'")}
    pending = []
    if "instagram_restrictions" in tables:
        db.execute("DELETE FROM instagram_restrictions WHERE account=?", (key,))
    if "distributor_holds" in tables:
        db.executemany("DELETE FROM distributor_holds WHERE account=?", [(name,) for name in names])
    if "pending_follow" in tables:
        pending = db.execute("SELECT distributor,message_id,url FROM pending_follow WHERE account=?", (key,)).fetchall()
        db.execute("DELETE FROM pending_follow WHERE account=?", (key,))
    if "seen" in tables:
        # Le profil générique « instagram.com » ne doit pas englober les profils nommés.
        prefix = f"comment:{key}:"
        db.execute("DELETE FROM seen WHERE instr(key, ?)=1 AND instr(substr(key, ?), ':')=0",
                   (prefix, len(prefix) + 1))
        db.executemany("DELETE FROM seen WHERE key=? AND action='pending'",
                       [(f"live:{peer}:{mid}:{url}",) for peer, mid, url in pending])
    return pending


def _profile_shots(base: Path, prof: dict, pending: list[tuple]) -> set[Path]:
    root = _checked(base / "screenshots")
    shots = {_checked(path) for path in root.glob(screenshot_prefix(prof) + "*.jpg") if path.is_file()}
    for key in pending:
        proof = runtime.PENDING_PROOF.get(key)
        confirmation = runtime.COMPLETE_PENDING.get(key)
        for value in (proof and proof[0], confirmation and confirmation.shot):
            if value:
                path = Path(value).absolute()
                if path.parent == root and path.suffix == ".jpg" and path.is_file():
                    shots.add(_checked(path))
    return shots


def _forget(key: str, names: set[str], pending: list[tuple]) -> None:
    if runtime.SELECTED_ACCOUNT == key:
        runtime.SELECTED_ACCOUNT = None
    runtime.BLOCKED_ACCOUNTS.pop(key, None)
    runtime.FLAGGED_ACCOUNTS.difference_update(names)
    for name in names:
        runtime.GUARD.holds.pop(name, None)
    for item in pending:
        runtime.PENDING_PROOF.pop(item, None)
        runtime.COMPLETE_PENDING.pop(item, None)
        runtime.PROOF_BACK_SENT.discard(item[:2])
        if runtime.LAST_TASK == item:
            runtime.LAST_TASK = None


def _erase(paths: list[Path]) -> bool:
    complete = True
    for path in paths:
        try:
            if path.is_dir():
                shutil.rmtree(path)
            else:
                path.unlink()
        except OSError:
            complete = False
    return complete


async def remove_instagram_profile(key: str, *, cfg: dict, base: Path, admin_db: Path | None = None) -> bool:
    if (runtime.RUN_ACTIVE or runtime.RUN_BROWSER is not None or runtime.TASK_LOCK.locked()
            or any(task and not task.done() for task in (runtime.AUTOMATION_TASK, getattr(runtime, "AUTH_TASK", None)))):
        raise RemovalError("Termine la connexion ou arrête les tâches avant de retirer un compte.")
    base = _checked(base)
    matches = [p for p in automation.profiles_for_domain("instagram.com", cfg) if automation.profile_key(p) == key]
    if len(matches) != 1:
        raise RemovalError("Profil inconnu ou ambigu. Rouvre 🔐 Authentification.")
    prof = matches[0]
    others = [p for p in cfg["logins"] if p is not prof]
    config = _checked(base / "config.json")
    _checked(base / "config.json.tmp")
    saved = json.loads(config.read_text(encoding="utf-8")) if config.exists() else cfg
    if saved.get("logins") != cfg["logins"]:
        raise RemovalError("La configuration a changé. Relance le programme avant le retrait.")
    paths = _profile_paths(prof, base, others)
    names = _labels(prof)
    for other in others:
        names.difference_update(_labels(other))
    history = _checked(base / "smm_tasks.db")

    # Aucun await entre la vérification et le retrait du profil en mémoire.
    # Un renommage local reste réversible si la sauvegarde échoue.
    staged = []
    with closing(sqlite3.connect(history if history.exists() else ":memory:", timeout=0.5)) as db, ExitStack() as rollback:
        pending = _purge_history(db, key, names, admin_db)
        paths.extend(_profile_shots(base, prof, pending))
        for path in paths:
            target = path.with_name(".retrait-" + secrets.token_hex(16))
            path.rename(target)
            rollback.callback(target.rename, path)
            staged.append(target)
        existed = config.exists()
        automation._save_config({**saved, "logins": others}, base)
        if existed:
            rollback.callback(automation._save_config, saved, base)
        else:
            rollback.callback(config.unlink)
        db.commit()
        rollback.pop_all()
    cfg["logins"] = others
    cfg.get("_removal_ids", {}).pop(key, None)
    _forget(key, names, pending)
    return await asyncio.to_thread(_erase, staged)


async def removal_notice(key: str, label: str, *, cfg: dict, base: Path, admin_db: Path | None = None) -> str:
    try:
        complete = await remove_instagram_profile(key, cfg=cfg, base=base, admin_db=admin_db)
    except RemovalError as error:
        return f"⚠️ {error}"
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as error:
        runtime.log.warning("Retrait Instagram interrompu (%s)", type(error).__name__)
        return "⚠️ Retrait interrompu. Ferme Chromium, vérifie les fichiers du profil et réessaie."
    if not complete:
        return f"⚠️ {label} retiré. Certains fichiers .retrait-… restent à effacer après fermeture de Chromium."
    return f"✅ {label} retiré de cet appareil. Sa session et ses données locales associées ont été effacées."
