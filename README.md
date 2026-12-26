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

Le compagnon démarre en mode réel. Pour repasser en lecture seule (détection et rapports, aucune exécution), pose `SMM_DRY_RUN=true` dans `.env` (ou `smm/.env` depuis son dossier parent) avant de le lancer. Garde privés ton `.env`, ton fichier de session Telegram et tes profils navigateur.
