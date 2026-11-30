# 🎮 PS5StockWatcher

> **📊 Tableau de bord public : [ilyes-order.github.io/PS5StockWatcher](https://ilyes-order.github.io/PS5StockWatcher/)** · [Dépôt GitHub](https://github.com/ilyes-order/PS5StockWatcher)

La console organise le suivi en huit vues : générale, surveillance, historique,
analyses, preuves, événements, diagnostic et paramètres. Sur mobile, les vues
moins fréquentes se trouvent dans « Plus ». Le thème sombre ou clair est mémorisé
par le navigateur. Les filtres de l’historique couvrent 24 h, 7, 30
ou 90 jours et toute la période; les exports CSV/JSON respectent les filtres.
L’application web progressive met à disposition sa coque hors ligne, mais ne
met jamais en cache les contrôles ni les captures. Les ressources d’interface
portent une version d’URL et le service worker revalide le réseau avant de les
mettre en cache, pour éviter de mélanger une page et un script de versions
différentes. Le flux indique l’âge de sa génération, séparément de l’âge du
dernier contrôle.

Les vues d’analyse regroupent les seules mesures réellement archivées : le prix
des contrôles avec disponibilité confirmée, les volumes, les statuts, le taux de
contrôles exploitables et les durées mesurées. Aucun temps réseau distinct ni
prédiction de stock n’est fabriqué. Une capture demeure une preuve complémentaire
liée au run Actions précis, jamais une source de détection.

Pour lancer les tests locaux :

```bash
python -m unittest discover -s tests -q
node --test tests/dashboard_app.test.cjs
```

Surveille uniquement la fiche officielle PlayStation France du pack **Console édition numérique PlayStation 5 825 Go – Fortnite Flowering Chaos** et envoie une notification Telegram lorsqu'il est disponible à 349,99 € ou moins.

## ⚡ Démarrage rapide

### 1. Prérequis

- **Python 3.10+** installé
- Un **bot Telegram** (créé via [@BotFather](https://t.me/BotFather))
- Envoyez `/start` au bot pour récupérer ensuite le Chat ID avec la commande intégrée

### 2. Installation

```bash
# Cloner ou copier le projet
cd PS5StockWatcher

# Installer les dépendances
pip install -r requirements.txt

# Configurer les secrets
cp .env.example .env
# Compléter le fichier .env local (ne jamais le partager ni le publier)
```

### 3. Configuration (.env)

Envoyez `/start` au bot, puis exécutez `python ps5_watcher.py --get-chat-id`.
Copiez le Chat ID affiché dans `.env`, puis ajoutez le token de BotFather.
`python ps5_watcher.py --test` envoie un message de test explicite. Le token
n'est jamais écrit dans les journaux. L'intervalle minimum est de 300 secondes.

### 4. Utilisation

```bash
# Tester la connexion Telegram
python ps5_watcher.py --test

# Vérification unique (dry-run, sans notification)
python ps5_watcher.py --dry-run

# Vérification unique avec notification
python ps5_watcher.py --once

# Surveillance continue (toutes les 5 minutes)
python ps5_watcher.py

# Mode debug (plus de logs)
python ps5_watcher.py --debug
```

## 📁 Structure du projet

```
PS5StockWatcher/
├── ps5_watcher.py        # Script principal
├── requirements.txt      # Dépendances Python
├── .env.example          # Template de configuration
├── .env                  # Configuration (secrets, NON versionné)
├── .gitignore            # Fichiers ignorés par Git
├── README.md             # Ce fichier
└── logs/                 # Dossier de logs (créé automatiquement)
    ├── ps5_watcher.log   # Log principal
    ├── check_history.json # Historique des vérifications
    ├── watcher_state.json # État persistant
    └── debug/            # HTML brut (mode debug uniquement)
```

## 🔍 Comment ça marche

Le watcher vérifie la page produit PlayStation.com avec plusieurs stratégies de détection :

1. DOM de la fiche produit : prix/statut et clé `data-flip-key`.
2. Bouton actif dans le conteneur CTA du produit.
3. JSON-LD : seuls les champs du `productID` Fortnite attendu sont retenus;
   les produits associés (dont ASTRO BOT) sont ignorés.
4. Une identité absente, contradictoire ou ambiguë bloque toute alerte.

Une alerte exige une confiance élevée et un prix détecté inférieur ou égal à
350 €. Une valeur `MAX_PRICE` supérieure dans `.env` est plafonnée par le code
à 350 €. Un prix absent, une erreur réseau ou des signaux contradictoires ne
déclenchent pas d'alerte. Une disponibilité déjà notifiée ne génère pas de
répétition pendant le même épisode.

### Anti-fausses alertes

- Vérifie que le prix ne dépasse pas le maximum configuré
- Pas de re-notification avant 30 minutes
- Historique complet des vérifications
- Back-off automatique en cas d'erreurs répétées

### Respect du site

- Intervalle minimum imposé de 5 minutes entre les requêtes
- Headers HTTP réalistes
- Pas de requêtes parallèles
- Pas de contournement de protections

## ☁️ GitHub Actions

Le workflow `.github/workflows/ps5-watcher.yml` accepte uniquement le déclencheur
`workflow_dispatch`. cron-job.org l'appelle toutes les cinq minutes sur la
branche `main`; aucun cron GitHub n'est activé. La requête utilise l'API GitHub
de déclenchement de workflow et un jeton Fine-grained limité à ce dépôt avec
uniquement la permission `Actions: write`. Gardez ce jeton dans l'en-tête
Authorization du cron-job.org, jamais dans le dépôt ni dans les secrets GitHub.

Le workflow utilise les secrets GitHub `TELEGRAM_BOT_TOKEN` et
`TELEGRAM_CHAT_ID`; leurs valeurs ne doivent jamais être placées dans le dépôt.
L'état et l'historique sont conservés uniquement dans la branche `watcher-state`,
séparément du code.

La persistance nécessite l'autorisation `contents: write` du `GITHUB_TOKEN` pour
le job de vérification. Configurez les deux secrets GitHub et le cron-job.org
avant la mise en service.

### Test Telegram manuel

Le workflow séparé `.github/workflows/telegram-test.yml` est déclenchable
uniquement depuis l'onglet **Actions** avec **Telegram notification test** puis
**Run workflow**. Il utilise les secrets Telegram existants, envoie un seul
message fixe et ne lance pas le watcher. Il n'a ni déclencheur planifié ni accès
en écriture à `watcher-state`; le cron-job.org continue d'appeler uniquement le
workflow de surveillance.

### Rapport quotidien Telegram

Le même workflow accepte `mode=check` (valeur par défaut, utilisée par la tâche
de surveillance toutes les cinq minutes) ou `mode=daily_report`. Le second mode
restaure les deux JSON de `watcher-state` en lecture seule, ne vérifie pas le
stock et envoie le rapport via les mêmes secrets Telegram. Il compte la fenêtre
locale `[18 h la veille, 18 h le jour du rapport)` en `Europe/Paris`; la durée
écoulée est donc de 23 ou 25 heures lors des changements d'heure. Les lacunes
d'historique, les contrôles anciens et l'absence de suivi des notifications
avant son activation sont signalés comme données partielles.

Le rapport quotidien réutilise la tâche cron-job.org existante : aucun second
cron, jeton ou service n'est nécessaire. Le déclenchement habituel de 18 h 10
(l'heure de Paris) effectue d'abord la vérification normale du stock, puis le
workflow attend 18 h 13 avant d'envoyer le rapport. Les autres déclenchements
toutes les cinq minutes ne lancent pas le rapport. Le rapport lit uniquement
l'état persistant de `watcher-state` et ne réalise pas de deuxième vérification.
Le déclenchement planifié GitHub a été retiré : l'automatisation repose sur le
déclencheur externe déjà opérationnel.
### Tableau de bord public

Le lien principal, à mettre en favori ou à ajouter à l'écran d'accueil du
téléphone, est **https://ilyes-order.github.io/PS5StockWatcher/**. Sur iPhone,
ouvrir ce lien dans Safari, toucher **Partager**, puis **Sur l'écran d'accueil**.
Sur ordinateur, Chrome et Edge proposent **Installer PS5StockWatcher** dans le
menu de la barre d'adresse. L'application reste connectée pour actualiser les
données : le flux d'historique n'est jamais conservé hors ligne.

Le workflow indépendant `.github/workflows/dashboard.yml` publie le site statique
sur GitHub Pages après chaque exécution terminée du watcher, y compris lorsqu'un
échec de vérification a été persisté. Il lit les deux JSON de
`watcher-state` sans modifier leur format de persistance ni le calendrier du
workflow de surveillance. Une archive mensuelle indépendante `dashboard-history`
est prolongée de façon idempotente après chaque exécution; ainsi l'historique du
tableau de bord continue au-delà de la limite de 1 000 enregistrements du watcher.
Les événements Telegram confirmés et les résultats d'envoi ambigus sont aussi
archivés avec uniquement leur date et leurs métadonnées non sensibles; le texte
des messages et les secrets ne sont pas exportés. Lors du premier déploiement, les anciennes vérifications encore présentes dans
la fenêtre de 1 000 éléments sont reprises. Les éventuelles vérifications déjà
retirées de `watcher-state` ne peuvent pas être reconstituées.

Les contrôles exécutés par Actions incluent leur lien d'exécution, les signaux
analysés et la durée. Les contrôles locaux antérieurs à cette évolution n'ont
pas de lien Actions ni de durée rétrospective. Les erreurs restent distinctes
des ruptures confirmées et aucune erreur réseau n'est convertie en statut de
rupture.

Après chaque exécution du workflow principal, un workflow isolé tente de prendre
une véritable capture Chromium de la fiche PlayStation. Cette seconde lecture
est complémentaire : son horodatage exact et son décalage par rapport au contrôle
sont affichés, et la capture ne détermine jamais le résultat de détection. Un
échec de capture n'annule pas le résultat du watcher. Les images sont compressées
en JPEG et conservées séparément dans `dashboard-evidence`, avec une limite de
100 captures; les captures les plus anciennes sont supprimées, l'historique des
contrôles reste conservé dans `dashboard-history`.

L'activation initiale de GitHub Pages peut nécessiter la sélection de la source
**GitHub Actions** dans les paramètres Pages du dépôt. L'interface n'a pas
besoin d'authentification; le flux publié contient les données de vérification
et les signaux du produit.

### Validation du workflow

GitHub Actions prend en charge `concurrency.queue: max` avec
`cancel-in-progress: false` depuis mai 2026. `actionlint` 1.7.12 ne connaît pas
encore cette clé et peut signaler `unexpected key "queue"`; ce diagnostic de
schéma ne signifie pas que GitHub rejette le workflow. Le fork maintenu
[`jdx/jactionlint`](https://github.com/jdx/jactionlint), version 2.6.0, prend
en charge `concurrency.queue` et constitue la méthode recommandée.

Avec `actionlint` 1.7.12, on peut ignorer uniquement ce diagnostic exact tout
en gardant ses autres contrôles actifs :

```powershell
actionlint -ignore '^unexpected key "queue" for "concurrency" section(\. expected one of "cancel-in-progress", "group")?$' .github\workflows\ps5-watcher.yml
```

Pour analyser séparément la syntaxe YAML et vérifier les valeurs de concurrence
sans interprétation YAML 1.1 de la clé `on` :

```powershell
py -m pip install --user PyYAML
py -c "import yaml; p='.github/workflows/ps5-watcher.yml'; w=yaml.load(open(p, encoding='utf-8'), Loader=yaml.BaseLoader); c=w['concurrency']; assert c['queue']=='max' and c['cancel-in-progress']=='false'; print('YAML parse et options queue vérifiés')"
```

## 🛑 Désinstallation

```bash
# Arrêter le processus
# Ctrl+C (si lancé en direct)
# ou: sudo systemctl stop ps5_watcher (si systemd)

# Supprimer le dossier
rm -rf PS5StockWatcher/

# Désinstaller les dépendances (optionnel)
pip uninstall requests beautifulsoup4 python-dotenv
```

## ⚠️ Avertissements

- **Aucun achat automatique** : Le watcher ne fait que vérifier et notifier.
- **Vérifiez manuellement** : Toujours confirmer la disponibilité avant d'acheter.
- **Usage personnel** : Respect des conditions d'utilisation de PlayStation.
- **Pas de garantie** : Le format de la page peut changer sans préavis.

## 📄 Licence

Usage personnel uniquement. Pas de redistribution commerciale.
