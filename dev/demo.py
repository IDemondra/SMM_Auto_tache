# -*- coding: utf-8 -*-
"""Démonstration temps réel du flux SMM (100 % simulée, aucune connexion réelle).
Lancer avec python -m smm.dev.demo."""
import asyncio
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace

from smm import userbot as smm
from smm.config import configure_console
from smm.dev.simulation import FakeClient, FakeMsg

START = time.monotonic()


def stamp() -> str:
    return f"T+{time.monotonic() - START:4.1f}s"


async def say(msg: str) -> None:
    print(f"[{stamp()}] {msg}", flush=True)


class DemoClient(FakeClient):
    async def send_message(self, entity, text, **kwargs):
        await say(f"🤖 USERBOT -> Smm Kingdom : « {text} »")
        return await super().send_message(entity, text, **kwargs)

    async def send_file(self, entity, file):
        await say("🤖 USERBOT -> Smm Kingdom : 📸 envoi de la capture-preuve")
        return await super().send_file(entity, file)


class DemoMsg(FakeMsg):
    async def click(self, index=None, **kw):
        await say(f"🤖 USERBOT -> clic bouton validation n°{index} chez Smm Kingdom")
        return await super().click(index)


async def fake_execute(task):
    task["screenshot"] = "preuve-demo.png"
    await say(f"🌐 MOTEUR -> ouverture du lien : {task['url']}")
    await asyncio.sleep(1.2)
    if task["instruction"] == "like":
        await say("🌐 MOTEUR -> clic Like sur le bouton principal identifié")
        await asyncio.sleep(1.2)
        await say("🌐 MOTEUR -> vérification : bouton devenu « Unlike » ✔")
        task["action_confirmed"] = True
    elif task["instruction"] == "follow":
        await say("🌐 MOTEUR -> clic Follow exact")
        await asyncio.sleep(1.2)
        await say("🌐 MOTEUR -> vérification : bouton devenu « Following » ✔")
    else:
        await say("🌐 MOTEUR -> visite simple effectuée")
    await asyncio.sleep(0.8)


async def main():
    configure_console()
    with tempfile.TemporaryDirectory() as td:
        smm.DB_PATH = Path(td) / "smm_demo.db"
        smm.db_init_seen()
        smm.CLIENT = DemoClient()
        smm.ACCESS = SimpleNamespace(active=True)
        smm.DISTRIBUTOR_ID = 424242
        smm.NETWORK = "instagram"
        smm.CFG = {"inter_task_delay_max_seconds": 0, "logins": [{"domain": "instagram.com"}]}

        async def fake_report(text, photo=None):
            await say("📨 Rapport local")
            for line in text.splitlines():
                print(f"[{stamp()}]    {line}", flush=True)

        smm.report_owner = fake_report
        smm.execute_task = fake_execute

        await say("▶ Démarrage du programme SMM (session locale, dry-run par défaut)…")
        await asyncio.sleep(1.5)

        smm.AUTO_NAVIGATE = True
        smm.DRY_RUN = True
        await say("📥 Smm Kingdom -> « Choose social network : »")
        await asyncio.sleep(1.0)
        await smm.on_message(DemoMsg(1, "Instagram :\nChoose social network :"))
        assert not smm.CLIENT.sent
        await say("🔒 Lecture seule : aucun envoi au distributeur.")
        await asyncio.sleep(1.5)

        await say("📥 Smm Kingdom -> nouvelle tâche (Follow + 5 CashCoins)")
        await asyncio.sleep(1.0)
        await smm.on_message(DemoMsg(2, "Follow @compte https://www.instagram.com/compte_x/ Reward 5 CashCoins"))
        await asyncio.sleep(1.5)

        await say("🔁 Le même message arrive en double -> ignoré (anti-doublon)")
        await smm.on_message(DemoMsg(2, "Follow @compte https://www.instagram.com/compte_x/ Reward 5 CashCoins"))
        await asyncio.sleep(1.5)

        await say("🔄 Bascule en mode automatique (SMM_DRY_RUN=false)…")
        smm.DRY_RUN = False
        await smm.on_message(DemoMsg(1, "Choose social network :"))
        assert smm.CLIENT.sent == [(424242, "Instagram")]
        await asyncio.sleep(1.2)

        await say("📥 Smm Kingdom -> tâche Like sur un Reel, avec bouton « ✅ Done »")
        await asyncio.sleep(1.0)
        msg = DemoMsg(3, "Like this reel https://www.instagram.com/reel/abc/",
                      buttons=[[SimpleNamespace(text="✅ Done", url=None, data=b"x")]])
        await smm.on_message(msg)
        assert msg.clicked == [0] and not smm.CLIENT.files
        await say("✔ Like : validation demandée, aucune capture envoyée au distributeur.")
        await asyncio.sleep(1.5)

        await say("📥 Smm Kingdom -> tâche Follow, avec bouton « ✅ Done »")
        await asyncio.sleep(1.0)
        msg_f = DemoMsg(4, "Follow https://www.instagram.com/compte_x/",
                        buttons=[[SimpleNamespace(text="✅ Done", url=None, data=b"x")]])
        await smm.on_message(msg_f)
        assert msg_f.clicked == [0] and not smm.CLIENT.files
        await say("✔ Follow : validation demandée, capture en attente.")
        await asyncio.sleep(1.5)

        await say("📥 Smm Kingdom -> « Please send a screenshot as proof » (bouton Upload)")
        await asyncio.sleep(1.0)
        await smm.on_message(DemoMsg(5, "Please send a screenshot as proof",
                                     buttons=[[SimpleNamespace(text="📸 Upload screenshot",
                                                               url=None, data=b"u")]]))
        assert smm.CLIENT.files == [(424242, "preuve-demo.png")]
        await asyncio.sleep(1.0)
        print(f"[{stamp()}] 🏁 Démo terminée : navigation + dry-run + exécution + validation + preuve simulées en direct.", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
