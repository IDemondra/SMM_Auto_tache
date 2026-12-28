"""Permet de lancer et d’importer le compagnon depuis son propre dossier."""

from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import runpy
import sys


if __name__ in ("smm", "__main__"):
    # Dans ce dossier, « smm » désigne ce fichier. Charger le paquet local par son chemin.
    spec = spec_from_file_location("smm", Path(__file__).resolve().with_name("__init__.py"))
    package = module_from_spec(spec)
    sys.modules[spec.name] = package
    spec.loader.exec_module(package)

if __name__ == "__main__":
    runpy.run_module("smm.__main__", run_name="__main__", alter_sys=True)
