# Compagnon SMM

Le compagnon tourne sur l’appareil où tu l’installes. Tu peux ensuite le piloter depuis DemondraBot avec le même compte Telegram sur ton téléphone.

## Installation

Décompresse l’archive et ouvre un terminal dans le dossier extrait. Utilise Python 3.10 ou une version plus récente.

La commande `python -m smm` fonctionne depuis le dossier qui contient `smm/` ou directement depuis `smm/`. Depuis le dossier parent, indique `smm/requirements.txt` ou `smm/requirements-termux.txt` à `pip` ; depuis `smm/`, indique `requirements.txt` ou `requirements-termux.txt`.

### Sur ordinateur

```sh
python -m pip install -r requirements.txt
python -m playwright install chromium
```

### Sous Termux

```sh
pkg install python nodejs chromium
python -m pip install -r requirements-termux.txt
```

Sous Termux/Android, la vue mobile est détectée automatiquement (`"mobile": null` dans le modèle livré) ; copie `config.example.json` vers `config.json` depuis `smm/`, ou ajoute le préfixe `smm/` depuis son dossier parent, et ne force `"mobile": true/false` que si besoin.

## Connexion

1. Aucun `.env` à remplir : les identifiants d’application Telegram sont intégrés au code. Copie `.env.example` vers `.env` uniquement si tu veux régler une variable facultative (`SMM_DRY_RUN`, `SMM_ACCOUNT_USERNAME`…).
2. Dans ton chat privé avec [DemondraBot](https://t.me/DemondraBot), envoie `/start`, demande un PIN, puis saisis les huit chiffres reçus.
3. Lance `python -m smm`. À la première connexion, saisis ton numéro et le code Telegram dans le terminal du compagnon. La session est réutilisée aux lancements suivants.
4. Dans DemondraBot, ouvre **Mon statut** pour vérifier la connexion, puis **Authentification** pour connecter un réseau social sur ton appareil.

Pour retirer le compte enregistré, laisse le compagnon tourner et touche **Automatisation SMM → Retirer mon compte local**. Le bot revient à **Connecter mon Telegram**. Le terminal confirme la suppression de la session ; tu peux ensuite relancer `python -m smm` quand tu souhaites connecter un compte.

## Automatisation Instagram

En lançant l’automatisation, le compagnon relève le pseudo du compte connecté dans le profil navigateur local. Ce même pseudo doit être enregistré chez [SMM Kingdom](https://t.me/SmmKingdomTasksBot). Si le distributeur attend déjà un compte, le compagnon reprend à cet écran. Pour un libellé personnalisé, renseigne `distributor_label` dans le profil ou utilise `SMM_ACCOUNT_USERNAME` pour épingler un compte.

Pour tourner sur plusieurs comptes Instagram, ajoute dans `config.json` un profil par compte, avec un `account` et un `user_data_dir` distincts. Connecte chacun une fois via **Authentification** ou `python -m smm --login instagram.com:<account>`. Plusieurs comptes mémorisés dans le même profil Chromium ne donnent qu’un seul compte actif au compagnon.

Si SMM Kingdom annonce qu’un compte est en vérification 🟡 ou sans tâche, le compagnon tire au sort un des profils encore disponibles pour ce tour. Quand tous les profils ont été essayés, un nouveau tour commence avec la progression déjà acquise. La recherche continue jusqu’à l’objectif ou jusqu’à **⏹ Arrêter l’automatisation**.

Pour un **Like**, le compagnon clique sur **✅Completed** après avoir vérifié l’action dans le navigateur. Pour **Follow the profile**, il envoie d’abord la capture et attend la confirmation de son enregistrement. Une tâche entre dans le bilan quand sa validation a été envoyée. Le compagnon attend la prochaine tâche du distributeur et l’enchaîne sans délai aléatoire par défaut. Le reçu de crédit ne déclenche aucune tâche.

Pour publier des commentaires, choisis **💬 Commentaires Instagram** ou **Follow + Like + commentaires** au démarrage d’une boucle. Le compagnon reprend le texte fourni par SMM Kingdom. Il vérifie que le commentaire est visible après rechargement avant de le valider auprès du distributeur et garde une trace de la tentative par publication et profil. Si le texte ou la publication reste incertain, vérifie la tâche manuellement.

Le compagnon démarre en mode réel. Pour repasser en lecture seule (détection et rapports, aucune exécution), pose `SMM_DRY_RUN=true` dans `.env` (ou `smm/.env` depuis son dossier parent) avant de le lancer. Garde privés ton `.env`, ton fichier de session Telegram et tes profils navigateur.
