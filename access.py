"""Autorisation privée du compagnon par le bot de commande vérifié."""
from __future__ import annotations

import asyncio
import secrets
import time

from .messages import SMM_ACCESS_PREFIX, SMM_ACCESS_TTL, SMM_OFFLINE_TIMEOUT


CHECK_INTERVAL = SMM_ACCESS_TTL // 3
CHECK_TIMEOUT = 12
OFFLINE_TIMEOUT = SMM_OFFLINE_TIMEOUT
UNAVAILABLE = ("DemondraBot ne confirme plus l’accès. Vérifie ta connexion et envoie /start à @DemondraBot. "
               "Quand le bot répond, relance python -m smm. Si le problème persiste, préviens l’administrateur.")
REVOKED = "Accès SMM retiré. Dans @DemondraBot, touche 🔑 Demander un PIN ou envoie /code."


def _clock() -> float:
    # CLOCK_MONOTONIC peut s'arrêter pendant la veille profonde d'Android.
    if hasattr(time, "CLOCK_BOOTTIME"):
        return time.clock_gettime(time.CLOCK_BOOTTIME)
    return time.monotonic()


class CompanionAccess:
    def __init__(self, client, peer):
        self.client = client
        self.peer = peer
        self.instance = secrets.token_hex(16)
        self.revoked = asyncio.Event()
        self.command_ready = asyncio.Event()
        self.deadline = 0.0
        self.interrupted = False
        self.waiting_control = False
        self.sync_pending = False

    @property
    def active(self) -> bool:
        return not self.interrupted and not self.revoked.is_set() and _clock() < self.deadline

    async def _check(self, action: str, timeout: float) -> str | None:
        nonce = secrets.token_hex(8)
        query = f"{SMM_ACCESS_PREFIX}{action}:{self.instance}:{nonce}"
        try:
            # Une requête inline seule ne publie rien. Ne jamais cliquer sur le résultat.
            results = await asyncio.wait_for(
                self.client.inline_query(self.peer, query, entity=self.peer), timeout)
        except Exception:
            return None
        if not results or len(results) != 1:
            return None
        result = getattr(results[0], "result", None)
        answer = getattr(result, "id", "")
        prefix = nonce + ":"
        if not isinstance(answer, str) or not answer.startswith(prefix):
            return None
        status = answer[len(prefix):]
        description = getattr(result, "description", None)
        if action == "renew" and status == "ok":
            # Après une coupure, le serveur livre Stop en priorité avant toute nouvelle tâche.
            self.waiting_control = description == "pending" and (not self.active or self.waiting_control)
            if description == "pending":
                self.command_ready.set()
        if action == "pull" and status in ("command", "more"):
            if not isinstance(description, str) or not description or len(description) > 128:
                return None
            if status == "more":
                self.command_ready.set()
            return description
        return status

    async def next_command(self) -> str:
        while True:
            await self.command_ready.wait()
            self.command_ready.clear()
            # Telegram peut prévenir le compagnon avant que le bot ait traité la saisie.
            for delay in (0, 0.5, 1.5):
                if delay:
                    await asyncio.sleep(delay)
                if not self.active:
                    break
                command = await self._check("pull", CHECK_TIMEOUT)
                if command == "idle":
                    self.waiting_control = False
                if command in (None, "idle"):
                    continue
                if self.active and command not in ("expired", "busy", "denied", "revoked"):
                    self.waiting_control = False
                    return command
                break

    async def open(self) -> None:
        started = _clock()
        status = await self._check("open", CHECK_TIMEOUT)
        if status is None:
            await asyncio.sleep(1)
            started = _clock()
            status = await self._check("open", CHECK_TIMEOUT)
        if status == "busy":
            raise SystemExit("Un autre compagnon est actif sur ce compte. Ferme son terminal avec Ctrl+C. "
                             f"S’il est déjà fermé, attends {SMM_ACCESS_TTL} secondes puis relance python -m smm.")
        if status in ("revoked", "denied"):
            raise SystemExit("Accès refusé. Ouvre @DemondraBot avec ce compte et touche 🔑 Demander un PIN.")
        if status != "ok" or _clock() >= started + SMM_ACCESS_TTL:
            raise SystemExit(UNAVAILABLE)
        self.deadline = started + SMM_ACCESS_TTL

    async def watch(self, sync_state=None) -> str:
        delay = CHECK_INTERVAL
        unreachable_since = None
        while not self.revoked.is_set():
            remaining = self.deadline - _clock()
            if remaining > 0:
                unreachable_since = None
                await asyncio.sleep(min(delay, remaining))
            else:
                # Coupure serveur/redéploiement : réessayer, sans abandonner le processus,
                # jusqu'à OFFLINE_TIMEOUT ; le serveur accepte ensuite la même instance.
                if unreachable_since is None:
                    unreachable_since = _clock()
                elif _clock() - unreachable_since > OFFLINE_TIMEOUT:
                    return UNAVAILABLE
                await asyncio.sleep(delay)
            started = _clock()
            status = await self._check("renew", CHECK_TIMEOUT)
            if status in ("denied", "revoked"):
                self.revoked.set()
                return REVOKED
            if status in ("busy", "expired"):
                self.deadline = 0
                return ("Session expirée. Dans @DemondraBot, touche 📊 Mon statut ou envoie /start pour vérifier ton accès. "
                        "Si ton essai ou ton abonnement est terminé, touche 🔑 Demander un PIN ou envoie /code. "
                        "Ferme toute autre console SMM, puis relance python -m smm.")
            if status == "ok":
                recovered = not self.active
                self.deadline = started + SMM_ACCESS_TTL
                self.interrupted = False
                if sync_state and self.active and (recovered or self.sync_pending):
                    self.sync_pending = False
                    try:
                        await asyncio.wait_for(sync_state(self.peer.id), CHECK_TIMEOUT)
                    except (OSError, asyncio.TimeoutError):
                        self.sync_pending = True
            elif status is None:
                self.interrupted = True
            delay = min(CHECK_INTERVAL, 5) if status is None else CHECK_INTERVAL
        return REVOKED

    async def close(self) -> None:
        self.deadline = 0
        if not self.revoked.is_set() and self.client.is_connected():
            await self._check("close", 3)
