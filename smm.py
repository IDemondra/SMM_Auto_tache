"""Relais pour lancer le compagnon depuis son propre dossier."""

from pathlib import Path
import runpy
import sys


if __name__ == "__main__":
    project_root = str(Path(__file__).resolve().parent.parent)
    if project_root not in sys.path:
        sys.path.insert(0, project_root)
    runpy.run_module("smm", run_name="__main__", alter_sys=True)
