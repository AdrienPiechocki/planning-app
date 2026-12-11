# Planning App

Génère un planning hebdomadaire à partir de tes impératifs, de ta bibliothèque
(jeux, films, séries) et de tes envies d'apprentissage, puis le synchronise avec
un agenda Nextcloud. Une IA locale (Ollama) propose l'idée de projet de
développement de la semaine ; tout le reste est calculé par des algorithmes.

## Démarrage rapide

```bash
./start.sh                 # crée le venv, installe, crée .env et lance l'app
./start.sh --dev           # avec rechargement automatique
./start.sh --port 8080     # changer le port (défaut : 8000)
./start.sh --host 0.0.0.0  # écouter sur toutes les interfaces
```

Ou manuellement :

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env       # puis éditer .env
uvicorn app.main:app --reload
```

L'interface est sur http://127.0.0.1:8000/semaine, la documentation de l'API sur
http://127.0.0.1:8000/docs.

## Utilisation

| Page | Rôle |
|---|---|
| `/semaine` | Formulaire de préparation : impératifs, envies, projet dev, week-end en option |
| `/planning/{id}` | Grille de la semaine, modifiable tant que le planning n'est pas validé |
| `/media` | Bibliothèque de jeux, films et séries |
| `/skills` | Compétences et envies d'apprentissage |
| `/projets` | Historique des projets proposés et leur statut |
| `/constraints` | Impératifs récurrents |

Sur un planning en brouillon :

- **Tout régénérer** : nouveau tirage des loisirs et nouvelle idée de projet. Les
  impératifs ne bougent pas.
- **Autre idée de projet** : remplace seulement le projet dev, sur les mêmes
  compétences et les mêmes créneaux.
- **Valider et synchroniser** : verrouille le planning et l'envoie vers Nextcloud.

Sur un planning validé :

- **Resynchroniser** : renvoie les événements, sans créer de doublons.
- **Supprimer** : supprime aussi les événements Nextcloud. S'ils ne peuvent pas
  être supprimés, le planning est conservé et une suppression forcée est proposée.

## Comment un planning est construit

1. **Impératifs** : les impératifs récurrents cochés et les exceptionnels sont
   placés tels quels. Un impératif récurrent sans jour précis s'applique du lundi
   au vendredi ; un impératif fixé au samedi ou au dimanche n'apparaît que si le
   week-end est inclus.
2. **Sujets** (`selection.py`) : pour les jeux et les films/séries, soit une
   sélection priorisée (« en cours » avant « à faire »), soit un tirage parmi
   ceux que tu coches. Pour le projet, une compétence au hasard (envies
   d'apprentissage d'abord) ou ta propre sélection.
3. **Idée de projet** (`ai.py`) : Ollama rédige un titre et une description, en
   évitant les 20 derniers projets proposés.
4. **Assemblage** (`assembly.py`) : les activités sont réparties en alternance sur
   les créneaux libres entre `DAY_START_TIME` et `DAY_END_TIME`, hors pauses. Un
   film n'est programmé qu'une fois ; le nombre de séances restantes d'une série
   ou d'un jeu est respecté.

Si Ollama est indisponible, le planning est quand même créé, sans projet dev, avec
un avertissement.

## Configuration (`.env`)

| Variable | Défaut | Rôle |
|---|---|---|
| `AUTH_USERNAME`, `AUTH_PASSWORD` | vides | Authentification HTTP Basic (obligatoire avec Docker) |
| `DATABASE_URL` | `sqlite:///./planning.db` | Base de données |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Serveur Ollama |
| `OLLAMA_MODEL` | `qwen4:35b-a3b` | Modèle utilisé |
| `OLLAMA_TIMEOUT_SECONDS` | `600` | Délai maximal d'une génération |
| `NEXTCLOUD_URL`, `NEXTCLOUD_USERNAME`, `NEXTCLOUD_APP_PASSWORD` | vides | Accès Nextcloud |
| `NEXTCLOUD_CALENDAR_NAME` | `planning` | Agenda cible (créé s'il n'existe pas) |
| `DAY_START_TIME`, `DAY_END_TIME` | `10:00`, `22:30` | Plage horaire à remplir |
| `PAUSE_TIMES` | `12:30,16:00,20:00` | Début des pauses |
| `PAUSE_DURATION_MINUTES` | `30` | Durée des pauses |

Le mot de passe d'application Nextcloud se génère dans Paramètres → Sécurité.
Sans configuration Nextcloud, la validation reste possible mais rien n'est
synchronisé.

### Modèle

`qwen4:35b-a3b` pèse environ 36 Go : il faut une machine avec beaucoup de mémoire
(idéalement un GPU de 24 Go). Sur une machine plus modeste, choisir un modèle plus
petit avec `OLLAMA_MODEL`. La forme de la réponse est imposée par un schéma JSON
(sorties structurées d'Ollama) et le mode « thinking » est désactivé.

Vérifications : `GET /api/ollama/health` et `GET /api/nextcloud/health`.

## Docker (derrière Traefik)

Ollama tourne aussi en conteneur, et n'est joignable que par l'application.

```bash
cp .env.example .env   # AUTH_USERNAME, AUTH_PASSWORD et identifiants Nextcloud
docker compose up -d --build
docker compose logs -f ollama-pull   # suivre le téléchargement du modèle
```

`docker-compose.yml` suppose un réseau Docker externe nommé `proxy`, un resolver
Traefik nommé `letsencrypt` et le domaine `planning.adrien-dev.fr`. Adapte ces
valeurs si besoin.

Les données sont conservées dans `./data/` (base SQLite) et `./ollama-data/`
(modèles). Ollama utilise le CPU tant qu'aucun GPU n'est déclaré sur son service.

### PostgreSQL (facultatif)

Définir `POSTGRES_PASSWORD` dans `.env`, puis :

```bash
docker compose -f docker-compose.yml -f docker-compose.postgres.yml up -d --build
```

La base PostgreSQL démarre vide : les données SQLite ne sont pas migrées.

## Authentification

Dès que `AUTH_USERNAME` et `AUTH_PASSWORD` sont définis, les pages, l'API et
`/docs` sont protégés. Seul `/api/health` reste public. Les écritures déclenchées
depuis un autre site sont refusées.

## Développement

```bash
pip install -r requirements-dev.txt
pytest
```

Les tests n'appellent ni Ollama ni Nextcloud. Pour les lancer sur PostgreSQL,
définir `TEST_DATABASE_URL` vers une base **dédiée aux tests** (elle est vidée à
chaque test). La CI les exécute sur SQLite et PostgreSQL, puis construit l'image
Docker.

### Modifier la base de données

Les migrations Alembic sont appliquées au démarrage de l'application, y compris
sur une base créée avant leur mise en place. Après avoir modifié `app/models.py` :

```bash
alembic revision --autogenerate -m "description du changement"
```

Relire le fichier généré dans `app/migrations/versions/` avant de le commiter.

### Structure

```
app/
├── main.py                  # point d'entrée FastAPI
├── config.py                # variables d'environnement
├── models.py, schemas.py    # tables et validation de l'API
├── database.py, migrate.py  # connexion et migrations
├── migrations/              # révisions Alembic
├── routers/
│   ├── web.py               # pages HTML (Jinja2 + HTMX + Alpine.js)
│   └── *.py                 # API JSON
├── services/
│   ├── planning_service.py  # orchestration de la génération
│   ├── selection.py         # choix des sujets de la semaine
│   ├── ai.py                # idée de projet via Ollama
│   ├── assembly.py          # répartition sur les créneaux libres
│   └── nextcloud_service.py # synchronisation CalDAV
├── templates/
└── static/
```
