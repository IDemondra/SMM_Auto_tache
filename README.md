# Compagnon SMM

Le compagnon exécute les tâches sur l’appareil où tu lances `python -m smm`. Utilise le compte Telegram autorisé par ton PIN. Tu peux piloter cette console depuis un autre appareil connecté au même compte. Un seul compagnon peut tourner à la fois pour ce compte.

## Installation

Décompresse l’archive et ouvre un terminal dans le dossier extrait. Utilise Python 3.10 ou une version plus récente.

Les commandes ci-dessous partent du dossier extrait du ZIP, qui contient `requirements.txt`, `requirements-termux.txt` et le dossier `smm/`. Si tu as cloné le compagnon seul, lance `python -m smm` dans le dossier qui contient `smm.py` et `__main__.py`, quel que soit son nom. Dans ce cas, enlève le préfixe `smm/` des chemins de configuration indiqués ci-dessous.

### Sur ordinateur

```sh
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Sous Termux

#### Installer le compagnon et Chromium

Installe [Termux](https://github.com/termux/termux-app#installation) sur Android. Pour ouvrir la fenêtre Instagram, installe aussi l’application Android [Termux:X11](https://github.com/termux/termux-x11/releases/tag/nightly) avec l’APK `termux-x11-default-release.apk`. Termux:X11 a besoin de l’application Android et du paquet Termux. [Guide officiel Termux:X11](https://github.com/termux/termux-x11#setup-instructions)

Mets à jour les paquets de base avant l’installation. Node.js et Chromium ont besoin des bibliothèques système de la même version du dépôt. [Installation des paquets Termux](https://github.com/termux/termux-packages/wiki/Termux-execution-environment#package-dependencies-are-outdated)

```sh
pkg update
pkg upgrade
pkg install x11-repo
pkg install python python-pip python-greenlet nodejs chromium termux-x11-nightly unzip
```

Pour un ZIP téléchargé dans le dossier **Téléchargements**, autorise l’accès aux fichiers quand Android te le demande, puis extrais le compagnon dans le dossier privé de Termux.

```sh
termux-setup-storage
mkdir -p "$HOME/smm-client"
unzip "$HOME/storage/downloads/smm-client.zip" -d "$HOME/smm-client"
cd "$HOME/smm-client"
```

Si tu as déjà le compagnon, ouvre son dossier (par exemple `cd ~/SMM_Auto_tache`). Si un environnement virtuel est actif, tape `deactivate` ou ouvre une nouvelle session Termux avant de continuer.

Depuis le dossier qui contient `requirements-termux.txt`, installe les dépendances une seule fois dans le Python de Termux. Tous tes projets Termux partagent ces versions. Le module natif `greenlet` est déjà fourni par `pkg`.

```sh
python -m pip install -r requirements-termux.txt
python -m pip check
```

Le compagnon utilise le Chromium et le Node.js installés par Termux. Le fichier de dépendances fixe [Playwright Termux 1.62.0](https://pypi.org/project/playwright-termux/1.62.0/) pour conserver l’interface Python utilisée par SMM. Cette installation utilise le paquet `chromium` de `pkg` et son lanceur `chromium-browser`. [Paquet Chromium de Termux](https://github.com/termux/termux-packages/tree/master/x11-packages/chromium)

#### Ouvrir Chromium et connecter Instagram

Depuis le dossier du compagnon, démarre l’affichage. Si ton serveur Termux:X11 tourne déjà sur `:1`, exporte simplement `DISPLAY`.

```sh
termux-x11 :1 &
export DISPLAY=:1
python -m smm --login instagram.com
```

Ouvre l’application **Termux:X11** sur ton téléphone pour voir la fenêtre Chromium. Connecte-toi à ton compte Instagram dans cette fenêtre. Si tu as besoin d’un nouveau compte, choisis **S’inscrire** sur la page Instagram et termine les étapes de confirmation dans le navigateur.

Quand ton compte Instagram est ouvert, reviens au terminal **Termux** et appuie sur **Entrée**. SMM ferme Chromium et conserve la session dans `smm/sessions/instagram/`. Ensuite, les tâches peuvent tourner avec Chromium sans fenêtre grâce au réglage `"headless": true` par défaut. Pour ouvrir la fenêtre via **Authentification** dans DemondraBot, démarre SMM depuis le terminal où `DISPLAY` est défini.

#### Ajouter un profil Instagram distinct

Copie le modèle seulement si tu n’as pas encore de configuration personnalisée. Ouvre ensuite le fichier avec ton éditeur. Voici les commandes avec `nano`.

```sh
test -f smm/config.json || cp smm/config.example.json smm/config.json
pkg install nano
nano smm/config.json
```

Dans le tableau `logins`, duplique l’entrée Instagram en gardant ses sélecteurs, son adresse de connexion et ses noms de cookies. Dans la copie, ajoute `account` et donne un chemin distinct à `user_data_dir` et à `cookies_file`. Adapte ces trois champs au pseudo du nouveau compte.

```json
{
  "account": "mon_deuxieme_compte",
  "user_data_dir": "sessions/instagram-mon_deuxieme_compte",
  "cookies_file": "sessions/instagram-mon_deuxieme_compte_cookies.json"
}
```

Lance ensuite la connexion pour ce profil pendant que Termux:X11 tourne. Saisis le compte voulu dans la fenêtre, puis confirme dans le terminal.

```sh
DISPLAY=:1 python -m smm --login instagram.com:mon_deuxieme_compte
```

Dans ton chat avec [SMM Kingdom](https://t.me/SmmKingdomTasksBot), envoie `/start` et suis le menu Instagram pour enregistrer ce même pseudo. Répète les deux étapes pour chaque compte que tu souhaites utiliser. Laisse `SMM_ACCOUNT_USERNAME` vide pour permettre la rotation entre les profils configurés.

#### Vérifier Termux avant le premier lancement

Commence par vérifier le navigateur sans ouvrir de site ni utiliser tes comptes.

```sh
node --version
chromium-browser --version
python - <<'PY'
import asyncio
from playwright.async_api import async_playwright
from smm.automation import _launch_kw

async def verifier():
    async with async_playwright() as playwright:
        navigateur = await playwright.chromium.launch(**_launch_kw({"browser": "chromium"}))
        try:
            page = await navigateur.new_page()
            await page.set_content("<h1>Chromium prêt</h1>")
            print(await page.locator("h1").inner_text())
        finally:
            await navigateur.close()

asyncio.run(verifier())
PY
```

Après avoir validé ton PIN dans DemondraBot et connecté Instagram, lance le compagnon en lecture seule et vérifie **📊 Mon statut**.

```sh
SMM_DRY_RUN=true python -m smm
```

À la première connexion Telegram, saisis ton numéro et le code Telegram dans le terminal. Une fois le statut vérifié, arrête la console avec `Ctrl+C` et lance les tâches depuis le même dossier.

```sh
SMM_DRY_RUN=false python -m smm
```

#### Relancer le compagnon sur Android

Ouvre Termux et lance le compagnon depuis son dossier. Si tu as cloné le dépôt dans `~/SMM_Auto_tache`, remplace la première ligne par `cd ~/SMM_Auto_tache`.

```sh
cd ~/smm-client
python -m smm
```

Laisse cette session Termux ouverte, puis renvoie `/start` à DemondraBot avec le même compte Telegram. La vue mobile est automatique avec `"mobile": null`.

En [veille profonde](https://developer.android.com/training/monitoring-device-state/doze-standby), Android peut couper le réseau ou suspendre Termux. Après 90 secondes sans confirmation, l’autorisation temporaire expire. Au réveil, relance le compagnon si nécessaire. Ton PIN déjà validé reste acquis tant que l’administrateur conserve ton accès.

## Connexion

1. Aucun `.env` à remplir : les identifiants d’application Telegram sont intégrés au code. Copie `.env.example` vers `.env` uniquement si tu veux régler une variable facultative (`SMM_DRY_RUN`, `SMM_ACCOUNT_USERNAME`…).
2. Dans ton chat privé avec [DemondraBot](https://t.me/DemondraBot), envoie `/start`, demande un PIN, puis saisis les huit chiffres reçus.
3. Lance `python -m smm`. À la première connexion, saisis ton numéro et le code Telegram dans le terminal du compagnon. La session est réutilisée aux lancements suivants.
4. Laisse le terminal ouvert et renvoie `/start` dans DemondraBot. Ouvre **Mon statut** pour vérifier la connexion, puis **Authentification** pour connecter un réseau social sur ton appareil.

Si le compagnon est hors ligne, `/start` te rappelle la commande à lancer. Vérifie que la console utilise bien le compte qui a validé le PIN. Chaque installation garde sa session Telegram et ses profils de navigateur en local. Pour un autre compte Telegram, utilise un dossier séparé, extrait du ZIP d’origine.

Le compagnon attend l’accord de DemondraBot avant d’écouter les tâches. Il vérifie ensuite ton accès toutes les 30 secondes, sans message dans la conversation. Si le bot ne répond plus pendant 90 secondes, le compagnon s’arrête. Vérifie ta connexion et relance-le une fois le bot disponible. Si une ancienne console s’est fermée brutalement, attends au maximum 90 secondes avant de relancer.

Si l’administrateur retire ton accès, DemondraBot t’envoie un message privé et le compagnon interrompt ses travaux. Pour revenir, demande un nouveau PIN avec `/code`. Ta session Telegram reste sur ton appareil.

Pour retirer le compte enregistré, laisse le compagnon tourner et touche **Automatisation SMM → Retirer mon compte local**. Le bot revient à **Connecter mon Telegram**. Le terminal confirme la suppression de la session ; tu peux ensuite relancer `python -m smm` quand tu souhaites connecter un compte.

## Automatisation Instagram

En lançant l’automatisation, le compagnon relève le pseudo du compte connecté dans le profil navigateur local. Ce même pseudo doit être enregistré chez [SMM Kingdom](https://t.me/SmmKingdomTasksBot). Si le distributeur attend déjà un compte, le compagnon reprend à cet écran. Pour un libellé personnalisé, renseigne `distributor_label` dans le profil ou utilise `SMM_ACCOUNT_USERNAME` pour épingler un compte.

Pour tourner sur plusieurs comptes Instagram, ajoute-les au fur et à mesure, sans limite : bouton **➕ Ajouter un compte Instagram** dans DemondraBot, ou `python -m smm --login instagram.com:<pseudo>` dans le terminal. Le compagnon crée le profil (dossier `sessions/instagram-<pseudo>` et entrée dans `config.json`) et l’utilise ensuite dans la rotation. Connecte chaque compte une fois dans sa fenêtre. Plusieurs comptes mémorisés dans le même profil Chromium ne donnent qu’un seul compte actif au compagnon.

Si SMM Kingdom annonce qu’un compte est en vérification 🟡 ou sans tâche, le compagnon tire au sort un des profils encore disponibles pour ce tour. Quand tous les profils ont été essayés, un nouveau tour commence avec la progression déjà acquise.

Pendant l’automatisation, **⏹ Stop** remplace **🤖 Automatisation SMM** dans le clavier Telegram. Une tâche déjà lancée peut se terminer. Le bilan indique le total réalisé sur l’objectif, ou le total seul en mode illimité, puis le nombre de commentaires, de likes et de follows. Le bouton de démarrage revient avec le bilan.

Pour un **Like**, le compagnon clique sur **✅Completed** après avoir vérifié l’action dans le navigateur. Pour **Follow the profile**, il envoie d’abord la capture et attend la confirmation de son enregistrement. Une tâche entre dans le bilan quand sa validation a été envoyée. Le compagnon attend la prochaine tâche du distributeur et l’enchaîne sans délai aléatoire par défaut. Le reçu de crédit ne déclenche aucune tâche.

Pour publier des commentaires, choisis **💬 Commentaires Instagram** ou **Follow + Like + commentaires** au démarrage d’une boucle. Le compagnon reprend le texte fourni par SMM Kingdom. Il vérifie que le commentaire est visible après rechargement avant de le valider auprès du distributeur et garde une trace de la tentative par publication et profil. Les commentaires ne génèrent ni capture d’écran ni message individuel de réussite. Si le texte ou la publication reste incertain, vérifie la tâche manuellement.

Le compagnon démarre en mode réel. Pour repasser en lecture seule (détection et rapports, aucune exécution), pose `SMM_DRY_RUN=true` dans `.env` (ou `smm/.env` depuis son dossier parent) avant de le lancer. Garde privés ton `.env`, ton fichier de session Telegram et tes profils navigateur.
