"""Autorisation privée du compagnon par le bot de commande vérifié."""
from __future__ import annotations

import asyncio
import secrets
import time

from .messages import SMM_ACCESS_PREFIX, SMM_ACCESS_TTL


CHECK_INTERVAL = SMM_ACCESS_TTL // 3
CHECK_TIMEOUT = 12
UNAVAILABLE = ("DemondraBot ne confirme plus l’accès. Vérifie la connexion et le mode inline "
               "du bot, puis relance python -m smm.")
REVOKED = "Accès SMM retiré. Pour demander un nouvel accès, envoie /code à @DemondraBot."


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
        self.deadline = 0.0

    @property
    def active(self) -> bool:
        return not self.revoked.is_set() and _clock() < self.deadline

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
        answer = getattr(getattr(results[0], "result", None), "id", "")
        prefix = nonce + ":"
        return answer[len(prefix):] if isinstance(answer, str) and answer.startswith(prefix) else None

    async def open(self) -> None:
        started = _clock()
        status = await self._check("open", CHECK_TIMEOUT)
        if status is None:
            await asyncio.sleep(1)
            started = _clock()
            status = await self._check("open", CHECK_TIMEOUT)
        if status == "busy":
            raise SystemExit(f"Un autre compagnon est actif sur ce compte. Ferme-le ou attends {SMM_ACCESS_TTL} secondes.")
        if status in ("revoked", "denied"):
            raise SystemExit("Accès SMM refusé. Envoie /start à @DemondraBot avec ce compte et demande un PIN.")
        if status != "ok" or _clock() >= started + SMM_ACCESS_TTL:
            raise SystemExit(UNAVAILABLE)
        self.deadline = started + SMM_ACCESS_TTL

    async def watch(self) -> str:
        delay = CHECK_INTERVAL
        while self.active:
            await asyncio.sleep(min(delay, self.deadline - _clock()))
            if not self.active:
                break
            started = _clock()
            status = await self._check("renew", min(CHECK_TIMEOUT, self.deadline - started))
            if status in ("denied", "revoked"):
                self.revoked.set()
                return REVOKED
            if status in ("busy", "expired"):
                self.deadline = 0
                return "Session du compagnon expirée. Relance python -m smm."
            if status == "ok" and self.active:
                self.deadline = started + SMM_ACCESS_TTL
            delay = min(CHECK_INTERVAL, 5) if status is None else CHECK_INTERVAL
        return REVOKED if self.revoked.is_set() else UNAVAILABLE

    async def close(self) -> None:
        self.deadline = 0
        if not self.revoked.is_set() and self.client.is_connected():
            await self._check("close", 3)
