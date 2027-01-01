# -*- coding: utf-8 -*-
"""Simulation isolée du userbot SMM : faux messages du distributeur,
faux client Telegram. Lancer avec python -m smm.dev.simulation."""
import asyncio
import base64
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

from smm import userbot as smm
from smm.config import configure_console


class FakeMsg:
    def __init__(self, mid, text, buttons=None, out=False):
        self.id = mid
        self.text = text
        self.caption = None
        self.entities = []
        self.buttons = buttons or []
        self.out = out
        self.clicked = []

    async def click(self, index=None, **kw):
        self.clicked.append(index)


class FakeClient:
    def __init__(self):
        self.sent = []
        self._parts = {}
        self.files = []
        self.messages = [SimpleNamespace(id=10, text="ancien message", out=False, buttons=[])]

    async def get_messages(self, entity, limit=5):
        return list(reversed(self.messages[-limit:]))

    async def inline_query(self, peer, query, *, entity=None):
        prefix, action, session, index, total, chunk = query.split(":", 5)
        if (prefix, action) != ("smm1", "x"):
            raise ValueError("Requête de simulation inconnue")
        parts = self._parts.setdefault(session, {})
        parts[int(index)] = chunk
        if len(parts) == int(total):
            encoded = "".join(parts[i] for i in range(len(parts)))
            del self._parts[session]
            payload = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4)).decode()
            await self.receive_payload(peer, payload)
        return [SimpleNamespace(result=SimpleNamespace(id=f"{session}:{index}:ok"))]

    async def receive_payload(self, peer, payload):
        self.sent.append((peer, payload))

    async def get_entity(self, target):
        raise RuntimeError("Could not find the input entity (simulation)")

    async def get_dialogs(self, limit=300):
        return [SimpleNamespace(entity=SimpleNamespace(id=424242, username="SmmKingdom"))]

    async def send_message(self, entity, text, **kwargs):
        self.sent.append((entity, text))
        nid = max(m.id for m in self.messages) + 1
        self.messages.append(SimpleNamespace(id=nid, text=text, out=True, buttons=[]))
        if "Tasks" in text:  # le faux distributeur répond comme le vrai menu
            self.messages.append(SimpleNamespace(
                id=nid + 1, text="Choose social network :", out=False,
                buttons=[[SimpleNamespace(text="Instagram", url=None, data=b"i")]]))
        elif text.lower() == "instagram":
            self.messages.append(SimpleNamespace(
                id=nid + 1, text="Choose your account :", out=False,
                buttons=[[SimpleNamespace(text="compte_x", url=None, data=None)],
                         [SimpleNamespace(text="Transfer VIP", url=None, data=None)],
                         [SimpleNamespace(text="Back", url=None, data=None)]]))
        elif text in ("compte_x", "✅Completed"):
            task = FakeMsg(nid + 1, f"Task: Like https://www.instagram.com/p/compte_x-{nid}/",
                           [[SimpleNamespace(text="✅Completed")]])
            click = task.click

            async def complete(index):
                await click(index)
                await self.send_message(entity, "✅Completed")

            task.click = complete
            self.messages.append(task)

    async def send_file(self, entity, file):
        self.files.append((entity, file))

    async def disconnect(self):
        self.disconnected = True


async def simulate():
    reports = []
    executed = []

    async def fake_report(text, photo=None):
        reports.append((text, photo))

    async def fake_execute(task):
        task["screenshot"] = "preuve.png"
        executed.append(task)

    smm.report_owner = fake_report
    smm.execute_task = fake_execute
    smm.CLIENT = FakeClient()
    smm.CONTROLLER_ID = smm.DEFAULT_CONTROLLER_ID
    smm.ACCESS = SimpleNamespace(active=True)
    smm.DISTRIBUTOR_ID = 424242
    smm.NETWORK = "instagram"
    os.environ.pop("SMM_ACCOUNT_USERNAME", None)
    smm.CFG = {"inter_task_delay_max_seconds": 0,
               "logins": [{"domain": "instagram.com", "username": "compte_x"}]}
    os.environ["SMM_BOT_ID"] = "424242"
    assert smm._distributor_target() == "SmmKingdomTasksBot"
    print("[OK] cible distributeur : figée en dur sur @SmmKingdomTasksBot, .env ignoré")
    ent = await smm.resolve_distributor(FakeClient(), 424242)
    assert ent.id == 424242
    print("[OK] résolution distributeur : retrouvée dans les dialogues quand l'ID seul ne suffit pas")

    # Navigation auto : « Choose social network » -> envoi du réseau choisi
    smm.AUTO_NAVIGATE = True
    smm.DRY_RUN = True
    await smm.on_message(FakeMsg(1, "Instagram :\nChoose social network :"))
    assert smm.CLIENT.sent == []
    smm.DRY_RUN = False
    await smm.on_message(FakeMsg(1, "Instagram :\nChoose social network :"))
    assert smm.CLIENT.sent == [(424242, "Instagram")], smm.CLIENT.sent
    print("[OK] navigation automatique bloquée en lecture seule, active en mode réel simulé")

    # Dry-run : tâche détectée, rapportée, rien exécuté ni cliqué
    smm.AUTO_NAVIGATE = False
    smm.DRY_RUN = True
    msg = FakeMsg(2, "Follow @compte https://www.instagram.com/compte_x/ Reward 5 CashCoins",
                  buttons=[[SimpleNamespace(text="✅ Done", url=None, data=b"x")]])
    await smm.on_message(msg)
    assert executed == [] and msg.clicked == []
    assert any("dry-run" in t and "compte_x" in t and "5 CashCoins" in t for t, _ in reports), reports
    await smm.on_message(msg)  # doublon : ignoré
    assert len([r for r in reports if "dry-run" in r[0]]) == 1
    print("[OK] dry-run : tâche parsée (follow, récompense), rapportée, doublon ignoré, aucun clic")

    # Mode auto : exécution via le moteur + clic du bouton de validation
    smm.DRY_RUN = False
    reports.clear()
    msg2 = FakeMsg(3, "Like this reel https://www.instagram.com/reel/abc/",
                   buttons=[[SimpleNamespace(text="✅ Done", url=None, data=b"x")]])
    await smm.on_message(msg2)
    assert len(executed) == 1 and executed[0]["instruction"] == "like", executed
    assert msg2.clicked == [0], msg2.clicked
    assert not reports, reports
    # Règle SMM : un Like ne requiert PAS de capture-preuve chez le distributeur
    assert not smm.PENDING_PROOF and smm.CLIENT.files == []
    print("[OK] mode auto Like : exécution + validation, aucune capture conservée/envoyée")

    # Follow : exécution, puis capture exigée par le distributeur
    msg_f = FakeMsg(4, "Follow https://www.instagram.com/compte_x/",
                    buttons=[[SimpleNamespace(text="✅ Done", url=None, data=b"x")]])
    await smm.on_message(msg_f)
    assert executed[-1]["instruction"] == "follow" and msg_f.clicked == [0]
    assert (smm.DISTRIBUTOR_ID, msg_f.id, executed[-1]["url"]) in smm.PENDING_PROOF
    print("[OK] mode auto Follow : exécution + validation, capture gardée pour preuve")

    # Le distributeur demande la capture : clic upload + envoi du fichier preuve
    msg3 = FakeMsg(5, "Please send a screenshot as proof",
                   buttons=[[SimpleNamespace(text="📸 Upload screenshot", url=None, data=b"u")]])
    await smm.on_message(msg3)
    assert msg3.clicked == [0], msg3.clicked
    assert smm.CLIENT.files == [(424242, "preuve.png")], smm.CLIENT.files
    assert not reports, reports
    print("[OK] preuve Follow demandée : bouton upload cliqué puis capture envoyée au distributeur")

    # Test-click : envoyer « Tasks » comme un clic réel et lire la réponse
    client2 = FakeClient()
    replies = await smm.test_click(client2, 424242, timeout=2, interval=0.01)
    assert client2.sent == [(424242, "📝Tasks📝")], client2.sent
    assert [m.text for m in replies] == ["Choose social network :"], replies
    print("[OK] test-click : « Tasks » envoyé comme un vrai clic, réponse du distributeur lue")

    client3 = FakeClient()
    s1, s2, s3 = await smm.test_navigation(client3, 424242, "instagram", timeout=2, interval=0.01)
    assert client3.sent == [(424242, "📝Tasks📝"), (424242, "Instagram"), (424242, "compte_x")], client3.sent
    assert s1 and s1[0].text.startswith("Choose social network")
    assert s2 and "Choose your account" in s2[0].text, s2
    assert s3 and "compte_x" in s3[0].text, s3
    print("[OK] test-nav : Tasks -> Instagram -> compte choisi (VIP/Back ignorés) -> tâche suivante lue")

    # Nos propres messages sortants sont ignorés (pas de boucle)
    avant = len(reports)
    await smm.on_message(FakeMsg(4, "https://www.instagram.com/réponse/", out=True))
    assert len(reports) == avant
    print("[OK] messages sortants ignorés (anti-boucle)")

    # Boucle précise : Completed déclenche la tâche suivante, arrêt à l'objectif.
    smm.CLIENT = FakeClient()
    smm.PENDING_PROOF = {}
    avant_boucle = len(executed)
    await smm.control("start:2", smm.CONTROLLER_ID)
    await asyncio.wait_for(smm.AUTOMATION_TASK, timeout=15)
    assert len(executed) == avant_boucle + 2, executed
    assert smm.RUN_DONE == 2 and smm.RUN_TARGET == 2 and not smm.RUN_ACTIVE
    assert any("2/2" in t for _, t in smm.CLIENT.sent), smm.CLIENT.sent
    assert [t for entity, t in smm.CLIENT.sent if entity == 424242][-5:] == [
        "📝Tasks📝", "Instagram", "compte_x", "✅Completed", "✅Completed",
    ]
    print("[OK] boucle précise : 2 tâches validées à la suite puis arrêt à l'objectif")

    # Authentification locale relayée par DemondraBot : fenêtre simulée, aucun navigateur
    async def fake_open_auth(prof, *, wait_for_close):
        assert prof["domain"] == "instagram.com", prof
        assert wait_for_close is True
        return "ok"

    smm._open_auth_window = fake_open_auth
    vrai_connected = smm.connected_accounts
    smm.connected_accounts = lambda: ["instagram.com"]
    avant_deja = len(smm.CLIENT.sent)
    await smm.control("auth:instagram.com", smm.CONTROLLER_ID)
    smm.connected_accounts = vrai_connected
    deja_replies = [t for _, t in smm.CLIENT.sent[avant_deja:]]
    assert smm.AUTH_TASK is None
    assert any("déjà connecté sur cet appareil" in t and "Aucune connexion nécessaire" in t
               for t in deja_replies), deja_replies
    print("[OK] auth client déjà connecté : aucune fenêtre rouverte, changement par le terminal indiqué")
    avant_auth = len(smm.CLIENT.sent)
    await smm.control("auth:instagram.com", smm.CONTROLLER_ID)
    await smm.AUTH_TASK
    auth_replies = [t for _, t in smm.CLIENT.sent[avant_auth:]]
    assert any("Ouverture de la fenêtre Instagram" in t for t in auth_replies), auth_replies
    assert any("Instagram connecté" in t for t in auth_replies), auth_replies
    assert any("Telegram : connecté" in t and "Instagram : connecté" in t
               for t in auth_replies), auth_replies
    assert smm.networks_state([]).splitlines() == ["👤 Comptes connectés", "✅ Telegram : connecté"]
    ancien_cfg = smm.CFG
    smm.CFG = {"logins": [
        {"domain": "instagram.com", "account": "alice"},
        {"domain": "instagram.com", "account": "bob"}]}
    lignes_multi = smm.networks_state(["instagram.com:alice"]).splitlines()
    assert "✅ Instagram @alice : connecté (session présente)" in lignes_multi, lignes_multi
    assert "❌ Instagram @bob : non connecté" in lignes_multi, lignes_multi
    smm.CFG = ancien_cfg
    print("[OK] auth invité : commande relayée, fenêtre locale simulée, succès et liste des auths (multi-comptes inclus)")

    avant_arret = len(smm.CLIENT.sent)
    await smm.control("disconnect", smm.CONTROLLER_ID)
    arret = [t for _, t in smm.CLIENT.sent[avant_arret:]]
    assert arret and arret[-1].startswith(smm.SMM_REPORT_PREFIX), arret
    assert "Compagnon arrêté" in arret[-1], arret
    assert smm.CLIENT.disconnected
    print("[OK] arrêt du compagnon : confirmation relayée par DemondraBot")
    print("SIMULATION SMM OK — aucune connexion Telegram réelle.")


def main():
    configure_console()
    with tempfile.TemporaryDirectory() as td:
        # Même structure qu’un dépôt cloné sous Termux, avec une entrée sans accès réseau.
        folder = Path(td) / "SMM_Auto_tache"
        folder.mkdir()
        source_root = Path(__file__).resolve().parents[1]
        for name in ("__init__.py", "__main__.py", "smm.py", "comments.py"):
            shutil.copyfile(source_root / name, folder / name)
        for package in ("automation", "config"):
            shutil.copytree(source_root / package, folder / package)
        stub = folder / "userbot"
        stub.mkdir()
        (stub / "__init__.py").write_text(
            "import sys\nasync def main(): print(*sys.argv[1:])\n", encoding="utf-8")
        result = subprocess.run([sys.executable, "-E", "-m", "smm", "--login", "instagram.com"],
                                cwd=folder, capture_output=True, text=True, timeout=10)
        assert result.returncode == 0, result.stderr[-500:]
        assert result.stdout.strip() == "--login instagram.com"
        subprocess.run([sys.executable, "-E", "-c", "from smm.automation import _launch_kw"],
                       cwd=folder, check=True, timeout=10)
        print("[OK] dossier renommé : lancement, arguments et import du test Chromium")

        smm.DB_PATH = Path(td) / "smm_sim.db"
        smm.db_init_seen()
        asyncio.run(simulate())


if __name__ == "__main__":
    main()
