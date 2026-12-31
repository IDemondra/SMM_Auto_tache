# Compagnon SMM

Le compagnon exécute les tâches sur l’appareil où tu lances `python -m smm`. Utilise le compte Telegram autorisé par ton PIN. Tu peux piloter cette console depuis un autre appareil connecté au même compte. Un seul compagnon peut tourner à la fois pour ce compte.

## Conditions d’utilisation

Usage personnel uniquement, avec ton propre compte Telegram autorisé par PIN. L’accès peut être retiré à tout moment par l’administrateur. Ne redistribue pas ce logiciel ni une version modifiée, et ne partage jamais tes sessions, cookies ou PIN. Le texte complet est dans [LICENSE](LICENSE).

## Installation

Utilise Python 3.10 ou une version plus récente. Sur Android, suis directement le [guide Termux](#sous-termux).

### Sur ordinateur

Ouvre un terminal dans le dossier qui contient `requirements.txt`, après avoir extrait le ZIP ou cloné le compagnon.

```sh
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Sous Termux

Si tout est déjà installé, passe à [l’étape 7 pour lancer le compagnon](#7-lancer-le-compagnon-sur-android). Pour [ajouter un autre compte Instagram](#6-connecter-un-ou-plusieurs-comptes-instagram), ouvre le dossier du compagnon et reprends à l’étape 5.

#### 1. Installer les deux applications sur le téléphone

**Termux** sert à saisir les commandes. **Termux:X11** affiche la fenêtre Chromium dans laquelle tu te connectes à Instagram. Pour cette fenêtre, il faut installer l’application Android **et** le paquet de l’étape 2 sur le même téléphone.

1. Installe [Termux](https://github.com/termux/termux-app#installation) si nécessaire, puis ouvre l’application une première fois.
2. Depuis le navigateur du téléphone, [télécharge l’APK officiel de Termux:X11](https://github.com/termux/termux-x11/releases/download/nightly/termux-x11-default-release.apk). Sur la [page de téléchargement](https://github.com/termux/termux-x11/releases/tag/nightly), le fichier se trouve dans **Assets** et s’appelle `termux-x11-default-release.apk`.
3. Dans **Téléchargements**, touche l’APK, puis **Installer**. Si Android le demande, autorise temporairement cette source pour l’installation, puis retire l’autorisation.
4. Vérifie que tu as les deux icônes **Termux** et **Termux:X11**. Ouvre **Termux:X11** et accepte les notifications si Android les demande. L’écran peut indiquer qu’il attend une connexion jusqu’à l’étape 5.

#### 2. Installer les paquets dans Termux

Reviens dans **Termux**. Exécute les lignes dans l’ordre et attends la fin de chaque installation. `x11-repo` donne accès aux paquets graphiques. `termux-x11-nightly` fournit la commande qui relie Chromium à l’application Android.

```sh
pkg update
pkg upgrade
pkg install x11-repo
pkg install termux-x11-nightly
pkg install python python-pip python-greenlet nodejs chromium unzip
```

Vérifie que Termux trouve les programmes :

```sh
command -v termux-x11
node --version
chromium-browser --version
```

La première ligne doit afficher un chemin qui se termine par `/bin/termux-x11`. Les deux autres affichent les versions de Node.js et Chromium. [Guide officiel Termux:X11](https://github.com/termux/termux-x11#setup-instructions)

#### 3. Ouvrir le dossier du compagnon

Si tu utilisais un environnement virtuel, tape `deactivate` ou ouvre une nouvelle session Termux. Choisis ensuite **un seul** des deux cas.

**Tu as déjà le dossier `SMM_Auto_tache`** avec `smm.py` et `__main__.py` :

```sh
cd ~/SMM_Auto_tache
```

**Tu viens de télécharger `smm-client.zip`** : autorise d’abord Termux à lire le dossier **Téléchargements**.

```sh
termux-setup-storage
```

Accepte la demande d’accès aux fichiers sur Android, puis extrais le ZIP dans le dossier privé de Termux :

```sh
mkdir -p "$HOME/smm-client"
unzip "$HOME/storage/downloads/smm-client.zip" -d "$HOME/smm-client"
cd ~/smm-client
```

Si tu as déjà extrait le ZIP, `cd ~/smm-client` suffit. Dans les deux cas, `ls requirements-termux.txt` doit afficher le nom du fichier. Reste dans ce dossier pour les commandes suivantes.

#### 4. Installer les dépendances dans le Python de Termux

L’installation est globale pour les projets qui utilisent le Python de Termux. Tu peux garder ton ancien environnement virtuel sur le téléphone. Les bases, la configuration et la session Telegram sont rangées dans `data/`. Les profils navigateur restent dans `sessions/`. Dans le ZIP, ces deux dossiers se trouvent sous `smm/`.

```sh
python -m pip install -r requirements-termux.txt
python -m pip check
```

Le résultat attendu de `pip check` est `No broken requirements found.` Tu peux ensuite relancer SMM sans réinstaller les dépendances. [Playwright Termux 1.62.0](https://pypi.org/project/playwright-termux/1.62.0/) utilise le Chromium et le Node.js installés par `pkg`, qui fournit aussi le module natif `greenlet`.

#### 5. Démarrer l’affichage de Chromium

Si le compagnon tourne déjà, termine la tâche en cours et arrête-le avec `Ctrl+C` avant d’ouvrir un profil depuis le terminal. Dans **Termux**, lance :

```sh
termux-x11 :1 &
export DISPLAY=:1
```

La première ligne démarre le serveur d’affichage. Si celui-ci tourne déjà sur `:1`, seule la ligne `export DISPLAY=:1` est nécessaire. Garde ce terminal ouvert : la fenêtre apparaît au lancement de la commande de connexion de l’étape 6.

La fenêtre Chromium utilise la surface disponible dans Termux:X11. Après une rotation du téléphone ou l’ouverture du clavier, laisse environ une seconde à Chromium pour s’ajuster si X11 a changé de taille. Les tâches sans fenêtre conservent leurs dimensions habituelles.

#### 6. Connecter un ou plusieurs comptes Instagram

**Un seul compte** : ouvre le profil Instagram par défaut.

```sh
python -m smm --login instagram.com
```

**Plusieurs comptes** : utilise `python -m smm --login instagram.com:pseudo` pour chaque compte. Remplace `pseudo` par le vrai nom d’utilisateur, sans `@`. Si ton premier compte est déjà connecté dans le profil par défaut, commence directement par le compte à ajouter.

Exemple pour `@alice` :

```sh
python -m smm --login instagram.com:alice
```

**Après chaque commande**, suis ces étapes avant de passer au compte suivant :

1. Ouvre **Termux:X11** sur le téléphone. Dans Chromium, connecte-toi au compte choisi ou touche **S’inscrire** pour en créer un. Termine les vérifications demandées par Instagram.
2. Vérifie le pseudo affiché dans Instagram. Reviens dans **Termux** et appuie sur **Entrée** pour enregistrer la session. Attends la fermeture de Chromium et le retour de l’invite de commande.
3. Dans [SMM Kingdom](https://t.me/SmmKingdomTasksBot), envoie `/start` et enregistre le même pseudo dans le menu Instagram.

Ensuite, pour `@bob`, lance cette commande et répète les trois étapes :

```sh
python -m smm --login instagram.com:bob
```

Pour chaque nouveau pseudo connecté, SMM ajoute automatiquement une entrée dans `data/config.json` et utilise un dossier de session distinct, par exemple `sessions/instagram-alice/` et `sessions/instagram-bob/`. Tant qu’aucune session n’est confirmée, le nouveau profil n’est pas enregistré dans `data/config.json` (`config.example.json` reste un modèle inchangé). Relancer la commande avec le même pseudo rouvre son profil. Pour un troisième compte, répète la commande avec son pseudo. Laisse `SMM_ACCOUNT_USERNAME` vide pour que le compagnon puisse utiliser plusieurs profils.

#### 7. Lancer le compagnon sur Android

Si tu n’as pas encore accès à [DemondraBot](https://t.me/DemondraBot), envoie `/start` et suis les instructions pour le PIN.

Ouvre **Termux** et choisis le bloc correspondant à ton installation. La commande `python -m smm` démarre en mode réel par défaut.

**Dossier `SMM_Auto_tache` :**

```sh
cd ~/SMM_Auto_tache
python -m smm
```

**ZIP extrait dans `smm-client` :**

```sh
cd ~/smm-client
python -m smm
```

À la première connexion Telegram, saisis ton numéro et ton code uniquement dans le terminal. Laisse Termux ouvert, touche **🏠 Menu** dans DemondraBot avec le même compte et vérifie tes comptes Instagram dans **📊 Mon statut**.

Les tâches utilisent Chromium sans fenêtre par défaut (`"headless": true`). La vue mobile est automatique avec `"mobile": null`. Pour ouvrir une fenêtre avec **🔐 Authentification** ou **➕ Ajouter un compte Instagram** depuis Telegram, effectue l’étape 5 dans ce terminal avant de lancer `python -m smm`.

En [veille profonde](https://developer.android.com/training/monitoring-device-state/doze-standby), Android peut couper le réseau ou suspendre Termux. Après 90 secondes sans confirmation, la session du compagnon expire. Au réveil, relance-le si nécessaire. Ton accès reste valable jusqu’à la fin de ton essai (30 minutes) ou de ton abonnement (30 jours).

#### Dépannage sous Termux

| Symptôme | Vérification |
| --- | --- |
| `termux-x11: command not found` | Dans Termux, lance `pkg install x11-repo` puis `pkg install termux-x11-nightly`. |
| Aucune icône Termux:X11 sur le téléphone | Installe l’APK Android de l’étape 1. |
| Chromium ne s’affiche pas | Vérifie que `echo "$DISPLAY"` affiche `:1` dans le terminal qui lance SMM. Reprends les étapes 5 et 6, puis ouvre l’application Termux:X11. |
| Grande bande blanche à droite ou boutons hors écran | Dans Termux:X11, ouvre **⚙️ → Output → Display resolution mode**, choisis **Native**, puis rouvre le profil. Si le clavier recouvre le bas de la page, masque-le pour retrouver toute la hauteur. |
| `No module named smm` | Reviens dans le dossier qui contient `requirements-termux.txt` et relance `python -m smm`. |
| `RecursionError` dans `smm.py` avec une ancienne version | Mets à jour le lanceur. En attendant, si le dossier est `~/SMM_Auto_tache` et contient `__main__.py`, fais `cd ~` puis `python -m SMM_Auto_tache`. |

Pour tester Chromium **sans fenêtre**, sans ouvrir de site ni utiliser tes comptes, exécute ce bloc depuis le dossier du compagnon. Le résultat attendu est `Chromium prêt`. Ce test est indépendant de l’affichage Termux:X11.

```sh
python - <<'PY'
import asyncio
from playwright.async_api import async_playwright
from smm.automation import _launch_kw

async def verifier():
    options = _launch_kw({})
    async with async_playwright() as playwright:
        navigateur = await playwright.chromium.launch(**options)
        try:
            page = await navigateur.new_page()
            await page.set_content("<h1>Chromium prêt</h1>")
            print(await page.locator("h1").inner_text())
        finally:
            await navigateur.close()

asyncio.run(verifier())
PY
```

## Connexion

1. Aucun fichier de configuration n’est requis. Pour régler une variable facultative (`SMM_DRY_RUN`, `SMM_ACCOUNT_USERNAME`…), copie `.env.example` vers `data/.env` depuis la racine du compagnon.
2. Dans ton chat privé avec [DemondraBot](https://t.me/DemondraBot), envoie `/start`, appuie sur **🔑 Demander un PIN**, puis choisis ton offre : **essai gratuit de 30 minutes** (une seule fois par compte) ou **abonnement de 30 jours**. L’administrateur reçoit ta demande et te transmet un PIN de 8 chiffres : saisis-le ici, en privé, dans les 15 minutes. Ne le confonds pas avec le code de connexion Telegram et ne l’envoie jamais dans un groupe.
3. Lance `python -m smm`. À la première connexion, saisis ton numéro et le code Telegram dans le terminal du compagnon. La session est réutilisée aux lancements suivants.
4. Laisse le terminal ouvert et touche **🏠 Menu** dans DemondraBot. Ouvre **📊 Mon statut** pour vérifier la connexion, puis **🔐 Authentification** → **➕ Ajouter un compte Instagram** pour connecter ton premier compte.

Si le compagnon est hors ligne, **🏠 Menu** te rappelle la commande à lancer. Vérifie que la console utilise bien le compte qui a validé le PIN. Chaque installation garde sa session Telegram et ses profils de navigateur en local. Pour un autre compte Telegram, utilise un dossier séparé, extrait du ZIP d’origine.

Le compagnon attend l’accord de DemondraBot avant d’écouter les tâches. Il vérifie ensuite ton accès toutes les 30 secondes, sans message dans la conversation. Si le bot ne répond plus pendant 90 secondes, le compagnon s’arrête. Vérifie ta connexion et relance-le une fois le bot disponible. Si une ancienne console s’est fermée brutalement, attends au maximum 90 secondes avant de relancer.

**📊 Mon statut** affiche ton offre, la date et l’heure d’expiration en UTC et le temps restant, même si le compagnon est arrêté. Touche à nouveau le bouton pour actualiser le décompte. Sous 24 heures, il indique les heures et minutes restantes. Un accès permanent n’a pas d’échéance.

Touche **🔑 Renouveler**, sélectionne l’abonnement et envoie le nouveau PIN en privé. Les 30 jours s’ajoutent au temps restant. Si ton accès expire ou est retiré, le compagnon s’arrête et ta session Telegram reste sur ton appareil. Pour revenir, touche **🔑 Demander un PIN**. **🆔 Mon ID** affiche l’identifiant à communiquer à l’administrateur. Les commandes `/start`, `/id`, `/code` et `/statut` restent disponibles.

Dans **🤖 Automatisation SMM**, tu peux consulter tes statistiques. **Arrêter la connexion locale** conserve la session Telegram. Pour la supprimer, choisis **Retirer mon compte local** et confirme. Attends la confirmation dans le terminal avant de relancer `python -m smm`.

## Automatisation Instagram

Au démarrage, le compagnon relève les pseudos des comptes Instagram connectés sur cet appareil. Il utilise ceux que propose aussi [SMM Kingdom](https://t.me/SmmKingdomTasksBot). Si le distributeur attend déjà un compte, le compagnon reprend à cet écran. Pour associer un profil à un libellé précis du menu, renseigne `distributor_label`. Pour épingler un compte connecté, indique son pseudo dans `SMM_ACCOUNT_USERNAME`.

La console indique pourquoi un profil est ignoré et donne son numéro dans l’ordre des profils Instagram de `data/config.json`. Si la lecture du pseudo échoue, le compagnon réessaie uniquement les profils concernés au début du tour suivant, même si aucun pseudo n’a pu être lu. Si la session est absente, reconnecte le compte. Au démarrage, si aucun compte ne correspond au menu et qu’aucune détection n’est en attente, le bilan indique « Aucun compte Instagram disponible. »

Dans **🔐 Authentification**, les comptes connectés apparaissent un par ligne, comme dans **📊 Mon statut**. Touche le bouton d’un compte pour ouvrir son profil Chromium sur cet appareil. Reconnecte-toi si Instagram redirige vers une page de connexion ou de vérification, puis ferme Chromium pour enregistrer la session. Le statut Telegram sera actualisé après ce contrôle.

Tu peux ajouter des comptes Instagram sans limite, même quand tous les comptes sont connectés. Utilise **➕ Ajouter un compte Instagram** ou `python -m smm --login instagram.com:<pseudo>` dans le terminal. Le compagnon prépare un dossier de session distinct, puis ajoute l’entrée dans `data/config.json` seulement après la première connexion confirmée ; si la fenêtre est fermée ou expire sans session, aucun nouveau profil n’est enregistré. Le compte connecté est ensuite utilisé dans la rotation. Plusieurs comptes mémorisés dans le même profil Chromium ne donnent qu’un seul compte actif au compagnon.

À chaque tour, le compagnon mélange les comptes disponibles et les essaie une fois chacun. Si SMM Kingdom annonce qu’un compte est en vérification 🟡 ou sans tâche, il passe au suivant.

Une fois le tour terminé, le compagnon attend entre **20 et 60 secondes** avant de mélanger à nouveau les comptes. Avec un seul compte, il attend aussi entre deux passages et reprend directement ce compte. **Stop** interrompt la pause. La progression est conservée et la recherche se termine dès que l’objectif est atteint.

**Interventions manuelles**

- Quand SMM Kingdom signale un profil, le compagnon t’indique les actions à faire. Effectue-les puis envoie toi-même `/fix_pseudo` dans SMM Kingdom en reprenant le pseudo de l’alerte. Les autres comptes restent disponibles. Seule une réponse positive de SMM Kingdom liée à la commande ou au compte le remet dans la rotation.
- Un CAPTCHA détecté ou une image isolée reçue en réponse au menu met les échanges automatiques avec SMM Kingdom en pause. Ouvre sa conversation dans Telegram et résous la vérification. La série reprend après confirmation reconnue. **Stop** reste disponible.
- Si Instagram affiche une demande de vérification ou une restriction reconnue, seul ce profil est suspendu. Arrête la série, reconnecte ce compte dans **🔐 Authentification**, puis relance la série.

Les pauses SMM Kingdom restent enregistrées après redémarrage. Si la réponse de SMM Kingdom est ambiguë ou absente, la pause reste active. La table `instagram_restrictions` de `data/smm_tasks.db` conserve le profil, le motif et la date UTC de chaque suspension Instagram.

Ouvre **🤖 Automatisation SMM → Commencer l’automatisation**. Indique un nombre de 1 à 10 000 ou `0` pour une série sans limite. Choisis ensuite Follow, Like, Follow + Like, Commentaires, Stories ou **Tout**. Pendant la série, **⏹ Stop** apparaît à côté du menu. La tâche en cours peut se terminer avant le bilan.

Si une tâche échoue, le compagnon clique sur **Skip** quand il peut identifier un seul bouton. Si le bouton manque, si le clic échoue ou si SMM Kingdom ne répond plus, le compagnon passe aux autres tâches ou revient au menu. Il respecte les délais imposés par Telegram. Une tâche ignorée ne compte pas dans l’objectif.

Le compagnon ignore notamment les liens ambigus, les pages indisponibles, les boutons introuvables et les actions sans confirmation. Pour une **Story**, il avance jusqu’à la fermeture du lecteur avant de valider. Si Instagram redemande une connexion, vérifie le compte dans **🔐 Authentification** avant de réessayer.

Si SMM Kingdom attribue à nouveau une tâche, le compagnon vérifie l’état affiché par Instagram pour le compte sélectionné. Un **Like** déjà présent est validé sans recliquer sur le cœur. Pour **Follow the profile**, si Instagram affiche déjà **Abonné(e)** ou **Following**, le compagnon prend une nouvelle capture du profil sans modifier l’abonnement. Il envoie cette preuve même si les captures de réussite ordinaires sont désactivées, puis attend l’accusé de SMM Kingdom avant d’envoyer **✅Completed**. Une demande d’abonnement en attente ne suffit pas.

Les captures sont enregistrées dans `data/screenshots/` en JPEG, avec une qualité de 75 %. Après confirmation de la preuve par SMM Kingdom et envoi de **✅Completed**, seule la capture de cet abonnement est supprimée. Les preuves non confirmées et les captures de diagnostic restent sur l’appareil.

Si la capture échoue ou disparaît avant l’envoi, le compagnon vérifie à nouveau l’abonnement et tente une nouvelle capture. Après une interruption, il peut retrouver le Follow en attente dans les messages récents grâce au compte, au lien et au message enregistrés localement. Il ne renvoie pas automatiquement une preuve dont l’envoi est incertain.

Si une image masque la dernière tâche, le compagnon consulte les messages précédents pour retrouver le profil demandé et le compte choisi. Il ne lit pas le texte des images. Une image seule déclenche une nouvelle lecture. Si aucun compte connecté ne correspond au rappel, le compagnon ignore la tâche sans envoyer de capture.

Une tâche entre dans le bilan quand sa validation a été envoyée. Le compagnon attend la prochaine tâche du distributeur et l’enchaîne sans délai aléatoire par défaut. Le reçu de crédit ne déclenche aucune tâche.

Pour les commentaires, le compagnon reprend le texte fourni par SMM Kingdom. Il vérifie que le commentaire est visible après rechargement avant de le valider auprès du distributeur et garde une trace de la tentative par publication et profil. Les commentaires ne génèrent ni capture d’écran ni message individuel de réussite. Si le texte est ambigu ou que la publication reste incertaine après le clic, le compagnon passe à la tâche suivante.

Le compagnon démarre en mode réel. Pour repasser en lecture seule (détection et rapports, aucune exécution), pose `SMM_DRY_RUN=true` dans `data/.env` (ou `smm/data/.env` depuis son dossier parent) avant de le lancer. Garde privés les fichiers de `data/` et les profils navigateur dans `sessions/`.
