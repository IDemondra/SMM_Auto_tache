# Compagnon SMM

Le compagnon exécute les tâches sur l’appareil où tu lances `python -m smm`. Utilise le compte Telegram autorisé par ton PIN ou le compte propriétaire défini par `OWNER_ID`. Tu peux piloter cette console depuis un autre appareil connecté au même compte. Un seul compagnon peut tourner à la fois pour ce compte.

## Conditions d’utilisation

Usage personnel uniquement, avec ton propre compte Telegram autorisé. L’accès peut être retiré à tout moment par l’administrateur. Ne redistribue pas ce logiciel ni une version modifiée, et ne partage jamais tes sessions, cookies ou PIN. Le texte complet est dans [LICENSE](LICENSE).

## Installation

Utilise Python 3.10 ou une version plus récente. Sur Android, suis directement le [guide Termux](#sous-termux).

### Sur ordinateur

Ouvre un terminal dans le dossier du compagnon récupéré depuis GitHub, là où se trouve `requirements.txt`.

```sh
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Sous Termux

Si tout est déjà installé, reprends à [l’étape 5](#5-démarrer-laffichage-de-chromium) pour ouvrir des profils Instagram depuis le bot. Pour lancer uniquement les tâches en arrière-plan, passe directement à [l’étape 6](#6-lancer-le-compagnon-sur-android).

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
pkg install python python-pip python-greenlet nodejs chromium
```

Vérifie que Termux trouve les programmes.

```sh
command -v termux-x11
node --version
chromium-browser --version
```

La première ligne doit afficher un chemin qui se termine par `/bin/termux-x11`. Les deux autres affichent les versions de Node.js et Chromium. [Guide officiel Termux:X11](https://github.com/termux/termux-x11#setup-instructions)

#### 3. Ouvrir le dossier du compagnon

Si tu utilisais un environnement virtuel, tape `deactivate` ou ouvre une nouvelle session Termux. Ouvre le dossier du compagnon récupéré depuis GitHub. Les exemples utilisent `~/SMM_Auto_tache`. Adapte ce chemin si tu as choisi un autre emplacement.

```sh
cd ~/SMM_Auto_tache
ls requirements-termux.txt
```

Si `ls` affiche `requirements-termux.txt`, reste dans ce dossier pour les commandes suivantes.

#### 4. Installer les dépendances dans le Python de Termux

L’installation est globale pour les projets qui utilisent le Python de Termux. Tu peux garder ton ancien environnement virtuel sur le téléphone. Les bases, la configuration et la session Telegram sont rangées dans `data/`. Les profils navigateur restent dans `sessions/`.

```sh
python -m pip install -r requirements-termux.txt
python -m pip check
```

Le résultat attendu de `pip check` est `No broken requirements found.` Tu peux ensuite relancer SMM sans réinstaller les dépendances. [Playwright Termux 1.62.0](https://pypi.org/project/playwright-termux/1.62.0/) utilise le Chromium et le Node.js installés par `pkg`, qui fournit aussi le module natif `greenlet`.

#### 5. Démarrer l’affichage de Chromium

Pour ajouter ou reconnecter un compte Instagram depuis le bot, démarre Termux:X11 dans le terminal où tu lanceras le compagnon.

```sh
termux-x11 :1 -legacy-drawing &
export DISPLAY=:1
```

L’option [`-legacy-drawing`](https://github.com/termux/termux-x11#running-graphical-applications) peut éviter un écran noir sur certains téléphones. Si le serveur tourne déjà sur `:1`, exécute seulement `export DISPLAY=:1`. L’option de rendu prend effet au démarrage du serveur.

Garde ce terminal ouvert pour l’étape suivante. Chromium s’affichera dans Termux:X11 quand tu ouvriras un profil depuis le bot. Après une rotation du téléphone ou l’ouverture du clavier, laisse environ une seconde à Chromium pour s’ajuster si X11 a changé de taille.

#### 6. Lancer le compagnon sur Android

Si tu n’as pas encore accès à [DemondraBot](https://t.me/DemondraBot), envoie `/start` et suis les instructions pour le PIN.

Dans le même terminal, lance le compagnon. Il démarre en mode réel par défaut.

```sh
cd ~/SMM_Auto_tache
python -m smm
```

À la première connexion Telegram, saisis ton numéro et ton code uniquement dans le terminal. Laisse Termux ouvert. Si tes comptes Instagram sont déjà connectés, tu peux lancer les tâches depuis le bot.

**Pour ajouter ou reconnecter un compte Instagram**, vérifie que tu as suivi l’étape 5 avant de lancer le compagnon.

1. Dans DemondraBot, envoie `/start` puis ouvre **🔐 Authentification**. Touche **➕ Ajouter un compte Instagram** ou choisis un compte existant.
2. Dans **Termux:X11**, termine la connexion et les vérifications Instagram dans Chromium. Ferme la fenêtre pour enregistrer la session.
3. Dans le bot, vérifie le compte dans **📊 Mon statut**.

Les tâches utilisent Chromium sans fenêtre par défaut (`"headless": true`). La vue mobile est automatique avec `"mobile": null`.

En [veille profonde](https://developer.android.com/training/monitoring-device-state/doze-standby), Android peut couper le réseau ou suspendre Termux. Après 90 secondes sans confirmation, la session du compagnon expire. Au réveil, relance-le si nécessaire. Ton accès reste valable jusqu’à la fin de ton essai (30 minutes) ou de ton abonnement (30 jours).

#### Dépannage sous Termux

| Symptôme | Vérification |
| --- | --- |
| `termux-x11: command not found` | Dans Termux, lance `pkg install x11-repo` puis `pkg install termux-x11-nightly`. |
| Aucune icône Termux:X11 sur le téléphone | Installe l’APK Android de l’étape 1. |
| Chromium ne s’affiche pas | Vérifie que `echo "$DISPLAY"` affiche `:1` dans le terminal qui lance SMM. Reprends les étapes 5 et 6, puis ouvre le profil depuis **🔐 Authentification**. |
| Écran noir avec « X server stalled » | Reviens dans **Termux** quelques secondes, puis rouvre **Termux:X11** sans relancer le serveur. Si le message revient, essaie le réglage ci-dessous. |
| Écran noir sans ce message | Ouvre les réglages de Termux:X11 puis reviens à l’écran principal pour rafraîchir l’affichage. Au prochain démarrage du serveur, utilise `-legacy-drawing` comme à l’étape 5. |
| Grande bande blanche à droite ou boutons hors écran | Dans Termux:X11, ouvre **⚙️ → Output → Display resolution mode**, choisis **Native**, puis rouvre le profil. Si le clavier recouvre le bas de la page, masque-le pour retrouver toute la hauteur. |
| `No module named smm` | Reviens dans le dossier qui contient `requirements-termux.txt` et relance `python -m smm`. |
| `RecursionError` dans `smm.py` avec une ancienne version | Mets à jour le lanceur. En attendant, si le dossier est `~/SMM_Auto_tache` et contient `__main__.py`, fais `cd ~` puis `python -m SMM_Auto_tache`. |

**Si « X server stalled » revient**

Termux:X11 ne reçoit plus de signal du serveur depuis plus de trois secondes. Android peut avoir suspendu Termux en arrière-plan. L’option `-legacy-drawing` agit uniquement sur le rendu graphique.

1. Dans **Termux:X11**, ouvre **⚙️ → Other** et active [**Prevent background throttling of Termux while Termux:X11 is in foreground**](https://github.com/termux/termux-x11/pull/1246). Si tu utilises l’APK standard de l’étape 1 et que l’option manque, mets à jour l’application depuis la [page officielle](https://github.com/termux/termux-x11/releases/tag/nightly).
2. Ce réglage demande l’autorisation Android d’exécuter des commandes dans Termux. Accorde-la uniquement à l’application officielle **Termux:X11** si tu acceptes cet accès.
3. Reviens dans Chromium. Si le problème persiste, essaie de garder **Termux** et **Termux:X11** visibles en écran partagé. Si le blocage disparaît, la mise en veille de Termux est une cause probable.

**Tester Chromium sans fenêtre**

Pour tester Chromium sans ouvrir de site ni utiliser tes comptes, exécute ce bloc depuis le dossier du compagnon. Le résultat attendu est `Chromium prêt`. Ce test est indépendant de l’affichage Termux:X11.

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

Le propriétaire saute la demande de PIN à l’étape 2. Connecte le compte Telegram correspondant à `OWNER_ID` dans le terminal de SMM. L’accès est permanent. Le menu **⚙️ Administration** remplace **🔑 Renouveler** pour ce compte. Instagram reste sur cet appareil.

1. Aucun fichier de configuration n’est requis. Pour régler une variable facultative (`SMM_DRY_RUN`, `SMM_ACCOUNT_USERNAME`…), copie `.env.example` vers `data/.env` depuis la racine du compagnon.
2. Dans ton chat privé avec [DemondraBot](https://t.me/DemondraBot), envoie `/start`, appuie sur **🔑 Demander un PIN**, puis choisis l’**essai gratuit de 30 minutes** (une seule fois par compte) ou l’**abonnement de 30 jours**. Après approbation par l’administrateur, le bot t’envoie un PIN de 8 chiffres. Renvoie-le dans ce même chat privé dans les 15 minutes. Ne communique jamais ton code de connexion Telegram. Sans réponse sous 24 h, tu peux refaire ta demande.
3. Lance `python -m smm`. À la première connexion, saisis ton numéro et le code Telegram dans le terminal du compagnon. La session est réutilisée aux lancements suivants.
4. Laisse le terminal ouvert et envoie `/start` à DemondraBot. Ouvre **📊 Mon statut** pour vérifier la connexion, puis **🔐 Authentification** → **➕ Ajouter un compte Instagram** pour connecter ton premier compte.

Si le compagnon est hors ligne, `/start` te rappelle la commande à lancer. Vérifie que la console utilise bien le compte qui a validé le PIN. Chaque installation garde sa session Telegram et ses profils de navigateur en local. Pour un autre compte Telegram, installe le compagnon dans un dossier séparé.

Le compagnon attend l’accord de DemondraBot avant d’écouter les tâches. Il vérifie ensuite ton accès toutes les 30 secondes, sans message dans la conversation. En cas de coupure, il suspend la série et vérifie régulièrement le retour de l’accès. Si une ancienne console s’est fermée brutalement, attends au maximum 90 secondes avant de relancer.

**📊 Mon statut** affiche ton offre, la date et l’heure d’expiration en UTC et le temps restant, même si le compagnon est arrêté. Touche à nouveau le bouton pour actualiser le décompte. Sous 24 heures, il indique les heures et minutes restantes. Un accès permanent n’a pas d’échéance.

Le bot te rappelle l’échéance de ton abonnement 3 jours puis 24 h avant son expiration, même si SMM est hors ligne. Touche **🔑 Renouveler** et renvoie en privé le nouveau PIN reçu après approbation. Les 30 jours s’ajoutent au temps restant. Si ton accès expire ou est retiré, le compagnon s’arrête et ta session Telegram reste sur ton appareil. Pour revenir, touche **🔑 Demander un PIN**. **🆔 Mon ID** affiche l’identifiant à communiquer à l’administrateur. Les commandes `/start`, `/id`, `/code` et `/statut` restent disponibles.

**🤖 Automatisation SMM** regroupe **▶ Commencer l’automatisation**, **🔢 Tâches par compte** et **📈 Mes statistiques**.

Quand ton compagnon est connecté, deux boutons apparaissent sous **🆔 Mon ID** dans le clavier principal.

- **🔌 Déconnexion du compagnon** arrête le programme SMM et conserve ta session sur cet appareil. Relance `python -m smm` dans le terminal pour reprendre.
- **🗑 Supprimer ma session Telegram** arrête SMM et efface la session de cet appareil si tu touches **🗑 Confirmer le retrait** dans les deux minutes. Tu peux aussi choisir **‹ Annuler**. Ton compte Telegram, tes conversations et tes profils Instagram restent intacts. Attends la confirmation dans le terminal avant de relancer `python -m smm` et de saisir ton numéro et ton code Telegram.

## Automatisation Instagram

SMM gère chaque erreur dès qu’elle se produit. Si la même cause reconnue se répète trois fois sur une action et un profil, il suspend cette combinaison pendant 5 minutes. Une réussite remet le compteur à zéro. Les publications indisponibles ne comptent pas comme des pannes. Les compteurs d’erreurs restent en mémoire sur l’appareil et disparaissent à la fin de la série.

### Reprendre une série interrompue

Après une coupure réseau, la série reprend automatiquement une fois l’accès confirmé. Après la fermeture imprévue du programme, relance `python -m smm` sur le même appareil avec le même compte Telegram. Touche **▶ Reprendre** ou **🗑 Abandonner** dans le message privé du bot. Par exemple, pour 83 tâches validées sur 200, il en reste 117. Les séries sans limite peuvent aussi reprendre. Le serveur et le compagnon doivent tous deux prendre en charge cette fonction.

Le compagnon conserve une seule série dans `data/smm_tasks.db` pendant 24 h après la dernière mise à jour. Il retrouve les compteurs, les profils déjà essayés et le quota restant du dernier profil s’il est toujours disponible. La sauvegarde réutilise les références des tâches déjà présentes en local. Elle ne copie ni texte, ni lien, ni capture, ni diagnostic. **Stop**, une déconnexion volontaire, l’abandon ou l’objectif atteint la suppriment. Commencer une nouvelle série la remplace.

Si Chromium se ferme pendant une tâche, SMM tente de le rouvrir au maximum deux fois et vérifie la session. Après un clic possible, il vérifie le Like, l’abonnement ou le commentaire du profil sans répéter l’action. Il ne rejoue pas une Story interrompue. Une validation Telegram dont l’envoi est incertain ne sera pas renvoyée automatiquement.

### Économie de données

Le mode économie est actif par défaut, y compris avec les anciens fichiers de configuration. Pour le couper, règle `"data_saver": false` dans `data/config.json`, puis redémarre le compagnon. Les autres réglages sont facultatifs et valent `true` par défaut.

| Réglage | Effet |
| --- | --- |
| `low_resolution_images` | En vue mobile sans fenêtre, demande une densité de 1 au lieu de 2. Les sites qui proposent plusieurs tailles peuvent envoyer des images plus légères. |
| `reduce_video_preload` | Pendant les Like, Follow et commentaires, bloque les fichiers vidéo et les flux dont le chemin se termine par `.mp4`, `.webm`, `.m4s`, `.m3u8` ou `.mpd`. Les Stories et la connexion manuelle gardent accès aux vidéos. |
| `preserve_browser_cache` | Conserve le cache HTTP du profil. Garde cette option active pour éviter de télécharger à nouveau les mêmes ressources. |
| `stop_idle_downloads` | Après les contrôles et les captures, ouvre une page vide dans l’onglet réutilisé pour interrompre les chargements entre les tâches. |
| `network_usage_stats` | Affiche dans la console les Mo reçus par la page principale de chaque tâche. Ce compteur fonctionne aussi avec le mode économie désactivé pour faciliter la comparaison. |

Le compteur additionne les octets des réponses réseau terminées. Les transferts interrompus, les autres onglets et le trafic Telegram ne sont pas inclus. Aucun lien ni contenu de requête n’est enregistré par ce compteur.

### Profils et rotation

Au démarrage, le compagnon relève les pseudos des comptes Instagram connectés sur cet appareil. Il utilise ceux que propose aussi [SMM Kingdom](https://t.me/SmmKingdomTasksBot). Si le distributeur attend déjà un compte, le compagnon reprend à cet écran. Pour associer un profil à un libellé précis du menu, renseigne `distributor_label`. Pour épingler un compte connecté, indique son pseudo dans `SMM_ACCOUNT_USERNAME`.

La console indique pourquoi un profil est ignoré et donne son numéro dans l’ordre des profils Instagram de `data/config.json`. Si la lecture du pseudo échoue, le compagnon réessaie uniquement les profils concernés au début du tour suivant, même si aucun pseudo n’a pu être lu. Si la session est absente, reconnecte le compte. Au démarrage, si aucun compte ne correspond au menu et qu’aucune détection n’est en attente, le bilan indique « Aucun compte Instagram disponible. »

Dans **🔐 Authentification**, les comptes connectés apparaissent un par ligne, comme dans **📊 Mon statut**. Touche le bouton d’un compte pour ouvrir son profil Chromium sur cet appareil. Reconnecte-toi si Instagram redirige vers une page de connexion ou de vérification, puis ferme Chromium pour enregistrer la session. Le statut Telegram sera actualisé après ce contrôle.

Pour chaque compte supplémentaire, touche **➕ Ajouter un compte Instagram** dans **🔐 Authentification**. Le compagnon prépare un dossier de session distinct et ajoute le profil à `data/config.json` après la première connexion confirmée. Si la fenêtre se ferme ou expire avant la confirmation, aucun nouveau profil n’est enregistré. Laisse `SMM_ACCOUNT_USERNAME` vide pour utiliser plusieurs profils. Plusieurs comptes mémorisés dans le même profil Chromium ne donnent qu’un seul compte actif au compagnon.

**Appareil simulé en vue mobile**

À la création d’un profil Instagram, le compagnon tire un modèle au hasard et privilégie ceux qui ne sont pas encore attribués. Il conserve le champ `mobile_device` du profil après connexion, changement de pseudo et redémarrage. Les nouveaux profils annoncent Android 17 avec l’un des sept libellés simulés (Xiaomi 18 Pro Max, Vivo X500 Pro Max, Oppo Find X10 Pro Max, Motorola Signature 27, Samsung Galaxy S26 Ultra, Google Pixel 10 Pro XL ou OnePlus 15).

Les anciens profils sans ce champ gardent le Pixel 7 sous Android 13. Pour tous les profils mobiles, la version de Chrome annoncée dans le User-Agent suit le Chromium réellement lancé. Le compagnon ne met pas à jour le navigateur lui-même. En vue bureau, Chromium conserve son identification native.

**Retirer un profil Instagram**

1. Garde le compagnon en ligne, arrête les tâches et ferme la fenêtre Chromium de connexion.
2. Dans **🔐 Authentification → 🗑 Retirer un compte Instagram**, choisis le pseudo. Vérifie l’appareil indiqué, puis touche **🗑 Confirmer le retrait** dans les deux minutes ou **Annuler**.
3. Attends la réponse du compagnon et vérifie **📊 Mon statut**. Si le bouton manque malgré un profil enregistré, vérifie que le bot et le compagnon sont à jour.

Le retrait efface l’entrée de `data/config.json`, le dossier Chromium du profil, ses cookies, ses restrictions, ses pauses individuelles et les preuves qui lui sont rattachées. Les autres profils, la session Telegram, les statistiques globales et les anciennes captures impossibles à attribuer restent en place. Ton compte Instagram et ses connexions sur d’autres appareils sont conservés. Si tu avais fixé ce pseudo dans `SMM_ACCOUNT_USERNAME`, mets ce réglage à jour avant la prochaine série.

**Rotation des comptes**

À chaque tour, le compagnon mélange les comptes disponibles et les essaie une fois chacun. Si SMM Kingdom annonce qu’un compte est en vérification 🟡, le compagnon passe directement au pseudo suivant et ignore ce compte jusqu’au prochain démarrage de l’automatisation. Un compte sans tâche reste disponible au tour suivant.

Avant de démarrer une série, ouvre **🤖 Automatisation SMM → 🔢 Tâches par compte** dans Telegram. Choisis **2**, **5**, **10** ou envoie un entier de 0 à 10 000. Avec **2**, le bot change de compte après deux tâches validées dans le tour. Les tâches ignorées ne comptent pas. L’objectif global de la série reste prioritaire.

Choisis **♾ Illimité** ou envoie `0` pour rétablir le réglage par défaut. La valeur s’enregistre sous `instagram_tasks_per_account` dans le fichier `data/config.json` de l’appareil qui exécute les tâches. Elle s’applique dès la prochaine série, sans redémarrage.

Si le plafond est atteint et que SMM Kingdom propose une autre tâche, le compagnon revient au menu avec **🔙Back** sans accepter ni ignorer la tâche. Il reprend ensuite par **📝Tasks📝 → Instagram** pour sélectionner le prochain compte.

Le délai avant l’action inclut le chargement de la page. Le compagnon tire au hasard une durée de **2 à 4 s** pour un Like, **3 à 5 s** pour un Follow et **5 à 10 s** pour un commentaire. Il n’ajoute aucune pause entre deux tâches ou deux comptes par défaut.

Pour une Story, le compagnon vérifie le compte affiché dans « View as » ou « Voir en tant que » avant de toucher « View story » ou « Voir la story ». Si le compte ne correspond pas, il met le profil en pause et te prévient. Le décompte de **5 secondes** commence après la fermeture de cette demande, dès que le premier média apparaît. Si aucun média ne s’affiche dans le délai, le compagnon signale l’échec et passe la tâche.

Une fois le tour terminé, le compagnon attend entre **20 et 60 secondes** avant de mélanger à nouveau les comptes. Avec un seul compte, il attend aussi entre deux passages et reprend directement ce compte. **Stop** interrompt la pause. La progression est conservée et la recherche se termine dès que l’objectif est atteint.

**Interventions manuelles**

- Une fois le problème réglé, touche `/fix_pseudo` dans l’alerte privée de DemondraBot. Pour certains pseudos, le raccourci prend la forme `/fixid_123`. Ce clic remet uniquement le profil concerné dans la rotation et n’envoie rien à SMM Kingdom.
- Si tu envoies toi-même `/fix_pseudo` dans SMM Kingdom après le signalement, le compagnon réintègre aussi ce profil dès qu’il détecte la commande. Un nouveau signalement le remet en pause.
- Un CAPTCHA détecté ou une image isolée reçue en réponse au menu met les échanges automatiques avec SMM Kingdom en pause. Ouvre sa conversation dans Telegram et résous la vérification. La série reprend après confirmation reconnue. **Stop** reste disponible.
- Si Instagram affiche une demande de vérification ou une restriction reconnue, seul ce profil est suspendu. Arrête la série, reconnecte ce compte dans **🔐 Authentification**, puis relance la série.

Les pauses SMM Kingdom restent enregistrées après redémarrage. Si la réponse de SMM Kingdom est ambiguë ou absente, la pause reste active. La table `instagram_restrictions` de `data/smm_tasks.db` conserve le profil, le motif et la date UTC de chaque suspension Instagram.

Ouvre **🤖 Automatisation SMM → Commencer l’automatisation**. Indique un nombre de 1 à 10 000 ou `0` pour une série sans limite. Dès que tu envoies ce nombre, la série démarre en mode **Tout** et prend en charge les likes, les follows, les commentaires et les stories. Pendant la série, **⏹ Stop** remplace **🤖 Automatisation SMM**. La tâche en cours peut se terminer avant le bilan.

Le compagnon regroupe les réussites dans le bilan final. Il affiche le total de la série, puis le détail par pseudo sur l’ensemble des tours. Les stories apparaissent si le compte en a validé. Les alertes et demandes d’intervention restent actives.

Pour **Like**, **Story** et **Commentaire**, si le navigateur se ferme après confirmation de l’action, le compagnon signale l’incident et envoie **Completed**. Si le contenu a disparu, si Instagram redirige vers une autre publication ou si l’action reste incertaine, il signale le problème et choisit **Skip**. Une tâche ignorée ne compte pas dans l’objectif.

Pour chaque nouvelle tâche **Like**, dès la première, le compagnon tire au sort un Like réel (50 %) ou une visite sans clic avec un seul défilement de 800 px (50 %). Chaque tirage est indépendant du précédent, même après un changement de compte ou une autre action. Plusieurs résultats identiques peuvent se suivre.

À la reprise, la vérification d’un Like interrompu se fait sans nouveau tirage ni nouveau clic. La tâche Like suivante a de nouveau une chance sur deux d’être une visite sans clic.

Quand la tâche aboutit, le compagnon envoie **Completed** dans les deux cas. La console distingue le Like de la visite. Le total des tâches **Like** inclut donc les visites sans clic.

Si Instagram demande une reconnexion ou une vérification, le compagnon suspend le profil concerné. Vérifie le compte dans **🔐 Authentification** avant de réessayer.

Si SMM Kingdom attribue à nouveau une tâche, le compagnon vérifie l’état affiché par Instagram pour le compte sélectionné. Un **Like** déjà présent est validé sans recliquer sur le cœur. Pour **Follow the profile**, si Instagram affiche déjà **Abonné(e)** ou **Following**, le compagnon prend une nouvelle capture du profil sans modifier l’abonnement. Une demande d’abonnement en attente ne suffit pas.

Après chaque validation, la console affiche une confirmation courte pour le Like, le Follow, le commentaire ou la Story. Seul un Follow réussi nécessite une capture. Le compagnon l’envoie à SMM Kingdom et attend son accusé avant d’envoyer **✅Completed**.

Les captures sont enregistrées en JPEG dans `data/screenshots/`. En vue mobile (automatique sous Termux), les preuves Follow utilisent une qualité de 50 sur 100 et un pixel par pixel CSS pour réduire le volume envoyé. Les captures sur PC en vue bureau et les captures de diagnostic gardent une qualité de 75 sur 100. Après confirmation de la preuve par SMM Kingdom et envoi de **✅Completed**, seule la capture de cet abonnement est supprimée. Les preuves non confirmées et les captures de diagnostic restent sur l’appareil.

Si la capture échoue ou disparaît avant l’envoi, le compagnon vérifie à nouveau l’abonnement et tente une nouvelle capture. Après une interruption, il peut retrouver le Follow en attente dans les messages récents grâce au compte, au lien et au message enregistrés localement. Il ne renvoie pas automatiquement une preuve dont l’envoi est incertain.

Si une image masque la dernière tâche, le compagnon consulte les messages précédents pour retrouver le profil demandé et le compte choisi. Il ne lit pas le texte des images. Une image seule déclenche une nouvelle lecture. Si aucun compte connecté ne correspond au rappel, le compagnon ignore la tâche sans envoyer de capture.

Une tâche entre dans le bilan quand sa validation a été envoyée. Le compagnon attend la prochaine tâche du distributeur. Le reçu de crédit ne déclenche aucune tâche.

Pour les commentaires, le compagnon reprend le texte fourni par SMM Kingdom. Sur mobile, il ouvre au besoin le volet des commentaires de la même publication. Si la vérification après le clic échoue, il peut rouvrir la publication une fois pour vérifier le texte et son auteur, sans republier. Si le commentaire du profil est retrouvé, il te prévient et envoie **Completed**. Le compagnon garde une trace de la tentative par publication et profil, sans capture de commentaire.

Le compagnon démarre en mode réel. Pour repasser en lecture seule (détection et rapports, aucune exécution), pose `SMM_DRY_RUN=true` dans `data/.env` (ou `smm/data/.env` depuis son dossier parent) avant de le lancer. Garde privés les fichiers de `data/` et les profils navigateur dans `sessions/`.
