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

Pour utiliser le format mobile, copie `config.example.json` vers `config.json` depuis `smm/`, ou ajoute le préfixe `smm/` depuis son dossier parent, puis règle `"mobile": true`.

## Connexion

1. Copie `.env.example` vers `.env` depuis `smm/`, ou `smm/.env.example` vers `smm/.env` depuis son dossier parent. Renseigne `TELEGRAM_API_ID` et `TELEGRAM_API_HASH` issus de ton application Telegram. [Créer une application Telegram](https://my.telegram.org/apps)
2. Dans ton chat privé avec [DemondraBot](https://t.me/DemondraBot), envoie `/start`, demande un PIN, puis saisis les huit chiffres reçus.
3. Lance `python -m smm`. À la première connexion, saisis ton numéro et le code Telegram dans le terminal du compagnon. La session est réutilisée aux lancements suivants.
4. Dans DemondraBot, ouvre **Mon statut** pour vérifier la connexion, puis **Authentification** pour connecter un réseau social sur ton appareil.

Le compagnon démarre en mode test. Le réglage `SMM_DRY_RUN` de `.env` (ou `smm/.env` depuis son dossier parent) est lu à chaque lancement. Garde privés ton `.env`, ton fichier de session Telegram et tes profils navigateur.
