"""Emplacements locaux et reprise de l'ancienne arborescence au démarrage."""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT / "data"
PROFILE_DIR = ROOT / "sessions"
DATABASES = ("smm_tasks.db", "smm_session.session")


def profile_path(base: Path, relative: str | Path) -> Path:
    """Garde les profils navigateur dans le dossier sessions/ du programme."""
    path = Path(relative)
    if base == DATA_DIR and path.parts[:1] == ("sessions",):
        return PROFILE_DIR.joinpath(*path.parts[1:])
    return base / path


def prepare_data(root: Path = ROOT) -> Path:
    """Déplace uniquement les données connues, sans fusionner deux installations."""
    data = root / "data"
    if data.is_symlink() or data.resolve() != data.absolute():
        raise RuntimeError("Le dossier data doit rester dans le dossier du programme.")
    data.mkdir(mode=0o700, exist_ok=True)
    names = {".env", "config.json", "config.json.tmp", "screenshots", "legacy"}
    for database in DATABASES:
        group = [database + suffix for suffix in ("", "-journal", "-wal", "-shm")]
        if any((root / name).exists() for name in group) and any((data / name).exists() for name in group):
            raise RuntimeError(f"Deux versions de {database} détectées. Aucun fichier remplacé.")
        names.update(group)
    names.update(path.name for path in root.glob("*_cookies.json"))
    pending = []
    for name in sorted(names):
        source, target = root / name, data / name
        if not source.exists() and not source.is_symlink():
            continue
        if source.is_symlink() or source.resolve() != source.absolute():
            raise RuntimeError(f"Déplacement impossible pour le lien {name}.")
        if target.exists() or target.is_symlink():
            raise RuntimeError(f"{name} existe à la racine et dans data/. Aucun fichier remplacé.")
        pending.append((source, target))
    for source, target in pending:
        source.rename(target)
    return data
