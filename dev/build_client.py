"""Construit le ZIP client SMM à partir des seuls fichiers distribuables."""

from pathlib import Path
from pathlib import PurePosixPath
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile


SMM_DIR = Path(__file__).resolve().parents[1]
FILES = {
    "LICENSE": "LICENSE",
    "README.md": "README.md",
    "requirements.txt": "requirements.txt",
    "requirements-termux.txt": "requirements-termux.txt",
    "smm/__init__.py": "__init__.py",
    "smm/__main__.py": "__main__.py",
    "smm/smm.py": "smm.py",
    "smm/access.py": "access.py",
    "smm/comments.py": "comments.py",
    "smm/messages.py": "messages.py",
    "smm/miniapp/index.html": "miniapp/index.html",
    "smm/.env.example": ".env.example",
    "smm/config.example.json": "config.example.json",
}
PACKAGES = ("automation", "config", "userbot")
ENV_DEFAULTS = {"SMM_DRY_RUN": "false", "SMM_AUTO_NAVIGATE": "false"}


def env_template(source: Path) -> bytes:
    data = source.read_bytes()
    for raw_line in data.decode("utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        value = value.strip().strip("\"'")
        if not sep or (value and value != ENV_DEFAULTS.get(key.strip())):
            raise SystemExit("Le modèle smm/.env.example contient une valeur personnalisée.")
    return data


def main() -> None:
    output = SMM_DIR / "dist" / "smm-client.zip"
    output.parent.mkdir(exist_ok=True)
    if output.parent.resolve() != output.parent:
        raise SystemExit("Le dossier smm/dist doit se trouver dans le projet.")

    with TemporaryDirectory(dir=output.parent) as tmp:
        candidate = Path(tmp) / output.name
        with ZipFile(candidate, "w", compression=ZIP_DEFLATED) as bundle:
            for name, relative in FILES.items():
                source = SMM_DIR / relative
                if not source.is_file() or source.resolve() != source:
                    raise SystemExit(f"Le fichier client {relative} doit être un fichier local du projet.")
                if name == "smm/.env.example":
                    bundle.writestr(name, env_template(source))
                else:
                    bundle.write(source, arcname=name)
            for package in PACKAGES:
                for source in sorted((SMM_DIR / package).glob("*.py")):
                    relative = source.relative_to(SMM_DIR)
                    if not source.is_file() or source.resolve() != source:
                        raise SystemExit(f"Le module client {relative} doit être un fichier local du projet.")
                    archive_name = PurePosixPath("smm") / PurePosixPath(relative.as_posix())
                    bundle.write(source, arcname=str(archive_name))
        candidate.replace(output)
    print(output.relative_to(SMM_DIR.parent))


if __name__ == "__main__":
    main()
