"""Diagnostic en mémoire, limité à la série en cours."""
from __future__ import annotations

import time

from .. import automation, comments
from .. import userbot as runtime
from .guards import notify_owner

_LIMIT = 3
_PAUSE_MINUTES = 5
_ADVICE = {
    "timeout": "Délai dépassé. Vérifie la connexion et le résultat sur Instagram avant de réessayer.",
    "network": "Connexion interrompue. Vérifie le réseau de ton appareil.",
    "button": "Commande Instagram introuvable. Vérifie que la page s’affiche et que l’action est disponible.",
    "uncertain": "Action non confirmée. Vérifie le résultat sur Instagram avant de réessayer.",
    "proof": "Capture manquante. Vérifie le navigateur et l’espace libre sur ton appareil.",
    "validation": "Validation impossible. Vérifie le message et les boutons du distributeur. La tâche ne compte pas.",
}


def profile_name(account: str | None) -> str:
    return getattr(runtime.RUN_BROWSER, "_users", {}).get(account) or (account or "").partition(":")[2]


def error_kind(error: Exception) -> str | None:
    if isinstance(error, TimeoutError) or type(error).__name__ == "TimeoutError":
        return "timeout"
    if isinstance(error, ConnectionError):
        return "network"
    if isinstance(error, (automation.MissingActionButton, comments.CommentUnavailable)):
        return "button"
    if isinstance(error, (automation.UnconfirmedClick, comments.CommentUnconfirmed)):
        return "uncertain"
    return None


class RunDiagnostics:
    def __init__(self) -> None:
        self._errors: dict[tuple[str, str], tuple[str, int, float]] = {}

    def success(self, profile: str, action: str) -> None:
        self._errors.pop((profile, action), None)

    def paused(self, profile: str, action: str, *, now: float | None = None) -> bool:
        entry = self._errors.get((profile, action))
        if not entry or not entry[2]:
            return False
        if (time.monotonic() if now is None else now) < entry[2]:
            return True
        self.success(profile, action)
        return False

    def failure(self, profile: str, action: str, kind: str, *, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        if self.paused(profile, action, now=now):
            return False
        key = profile, action
        previous, count, _ = self._errors.get(key, ("", 0, 0))
        count = count + 1 if previous == kind else 1
        until = now + _PAUSE_MINUTES * 60 if count >= _LIMIT else 0
        self._errors[key] = kind, count, until
        return bool(until)

    async def report(self, profile: str, action: str, kind: str, label: str) -> None:
        paused = self.failure(profile, action, kind)
        if not paused and self._errors[profile, action][1] != 1:
            return
        advice = _ADVICE[kind]
        if kind == "uncertain" and action == "story":
            advice = "La Story ne s’est pas ouverte sur le profil demandé. Tâche ignorée."
        elif kind == "uncertain" and action == "comment":
            advice = "Commentaire non confirmé pour ce profil. Aucun nouvel envoi."
        message = f"⚠️ {label} · @{profile}\n{advice}"
        if paused:
            message += f"\n⏸ {_LIMIT} échecs consécutifs. Cette action est en pause {_PAUSE_MINUTES} min sur ce profil."
        await notify_owner(message)
