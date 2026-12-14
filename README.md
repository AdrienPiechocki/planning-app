# Planning App

Génère un planning hebdomadaire à partir de tes impératifs, de ta bibliothèque
(jeux, films, séries) et de tes envies d'apprentissage, puis le synchronise avec
un agenda Nextcloud. Tu décris ta semaine en quelques phrases ; une IA locale
(Ollama) les comprend et propose l'idée de projet de développement. Le placement
dans l'agenda est calculé par un algorithme.

## Idées de projet

À chaque planning, l'IA propose trois idées : la première est placée, les deux
autres se choisissent en un clic. Elles partent de tes centres d'intérêt, à
renseigner sur la page « Projets ».

Avec ton compte GitHub (page « Projets »), l'IA propose aussi des améliorations
de tes dépôts, à partir de leur README, de leurs fichiers et de leurs issues
ouvertes : deux améliorations de deux dépôts récents, la première placée, et un
nouveau projet. Cite un dépôt dans ton message pour que les trois idées portent
sur lui. `GITHUB_TOKEN` (facultatif, voir `.env.example`) ajoute tes dépôts
privés.

Le projet retenu est découpé en autant d'étapes qu'il a de séances dans la
semaine : chacune a son objectif et repart de la précédente. Le programme complet
est affiché au-dessus de la grille.

`OLLAMA_MODEL` lit ton message et ton CV. `OLLAMA_WRITER_MODEL` (facultatif)
rédige les projets, les séances et les sorties : `gemma4` y réussit mieux que
`gemma3n`, mais comprend moins bien le message.

Sur un brouillon, tu peux **affiner** une idée en disant ce que tu changerais :
le projet et ses séances sont réécrits, et la version précédente reste au choix.

Ton message peut limiter le temps par jour d'un titre ou d'un type d'activité
(« Lain, mais pas plus d'une heure par jour », « 2h de jeu maximum par jour »,
« un épisode par soir au maximum »).

## Idées de sorties

Quand la semaine compte une sortie, l'IA en propose trois, choisies dans
l'agenda « Que faire à Paris » d'après les mêmes centres d'intérêt : la première
est placée, les deux autres se choisissent en un clic. Les sorties demandées
dans le message passent avant ; au-delà d'une, les suivantes viennent de ta liste.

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
| `/semaine` | Ton message pour la semaine et la répartition du temps |
| `/planning/{id}` | Grille de la semaine, modifiable tant que le planning n'est pas validé |
| `/media` | Bibliothèque de jeux, films et séries |
| `/sorties` | Musées, balades, expos... en Île-de-France |
| `/skills` | Compétences et envies d'apprentissage |
| `/projets` | Historique des projets proposés et leur statut |
| `/import` | Import des jeux (Ludodex), films et séries (Nextcloud) et compétences (CV) |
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

1. **Ton message** (`briefing.py`), par exemple : « J'ai un entretien mardi à 14h.
   Je veux surtout avancer sur Rust, finir Outer Wilds, et regarder un film
   vendredi soir. » L'IA reçoit ta bibliothèque, tes compétences et tes
   impératifs récurrents, et en tire : les titres et compétences demandés, les
   rendez-vous, les impératifs récurrents annulés, les moments souhaités, la
   répartition et le week-end. Elle ne modifie pas ta bibliothèque. Les titres
   que tu cites sont aussi reconnus par le code, en entier ou par un mot qui
   n'appartient qu'à eux (« Lain »), ainsi que les genres de jeux importés de
   Ludodex (« un platformer 3D »). Ce que tu demandes ainsi remplace les choix du
   modèle. Tu peux aussi nommer une compétence absente de ta liste (« apprendre
   Rust ») : elle sert pour la semaine, sans être enregistrée. Une chose à faire
   (« je dois emballer les cadeaux ») reçoit un créneau d'une heure ; précise un
   jour ou une durée si besoin (« samedi matin », « pendant 2h »). Un résumé de
   ce qu'elle a compris s'affiche sur le planning.
2. **Impératifs** : les rendez-vous et les impératifs récurrents sont placés tels
   quels. Un impératif récurrent sans jour précis s'applique du lundi au vendredi.
3. **Sujets** (`selection.py`) : ce que tu n'as pas précisé est choisi
   automatiquement (« en cours » avant « à faire » ; une compétence au hasard,
   envies d'apprentissage d'abord).
4. **Idée de projet** (`ai.py`) : Ollama rédige un titre et une description, en
   évitant les 20 derniers projets proposés.
5. **Assemblage** (`assembly.py`) : les créneaux libres entre ton lever et ton
   coucher, hors pauses repas (tous réglés dans le formulaire de la semaine), sont remplis selon la répartition. Les moments
   demandés sont servis en premier. Un film n'est programmé qu'une fois, et le
   nombre de séances restantes d'une série ou d'un jeu est respecté : la
   répartition obtenue peut donc s'écarter de la cible.

### Sorties

Tu les ajoutes sur `/sorties`, avec leur département (Île-de-France uniquement) et
leur durée, trajet compris. Chaque semaine, tu choisis combien en programmer, ou
tu le dis dans ton message (« je veux aller au musée d'Orsay samedi »). Une sortie
est placée d'un seul tenant entre 10:00 et 20:00 (plus tard si tu la demandes le
soir), au plus une par jour, de préférence le week-end s'il est inclus. Elle peut
chevaucher les pauses, jamais les impératifs. Une sortie cochée « déjà faite »
n'est plus proposée, sauf si tu la demandes.

La répartition (jeux, films/séries, projet dev, en %) se règle sous le message ;
la dernière utilisée est proposée la fois suivante. Une demande dans le message
(« plus de dev, pas de film ») l'emporte.

Si Ollama est indisponible, le message ne peut pas être lu : rien n'est
enregistré. Avec un message vide, le planning est généré avec les réglages
automatiques.

## Imports

Réimporter met à jour sans créer de doublons.

La durée de session est renseignée à l'import : durée réelle pour un film, durée
d'un épisode pour une série (avec son nombre d'épisodes, pour ne pas programmer
plus que ce qu'il y a à regarder) (lue dans les en-têtes des vidéos, sans les
télécharger), durée de session de Ludodex pour un jeu. Une durée que tu as
modifiée à la main n'est pas écrasée, sauf par une valeur que tu as réglée dans
Ludodex.

- **Jeux (Ludodex)** : envoie `games.db`, ou, si l'application tourne sur la même
  machine, importe-le directement. Par défaut seuls les jeux installés, en cours
  ou favoris sont pris ; les jeux masqués et abandonnés sont ignorés.
  Sur la même machine, la synchronisation est automatique (`LUDODEX_SYNC`) : à
  l'ouverture de `/semaine` ou `/media`, les changements de Ludodex sont repris,
  et les jeux masqués, abandonnés ou retirés quittent la bibliothèque.
- **Films et séries (Nextcloud)** : un dossier pour les films, un autre pour les
  séries. Donne son adresse (copiée depuis le navigateur), un lien de partage de
  ton serveur ou son chemin. Toute l'arborescence est lue : une vidéo à la racine
  donne un titre ; des vidéos dans un sous-dossier donnent un seul titre, au nom
  de ce dossier. Les dossiers de saison ou de bonus sont rattachés au dossier du
  dessus. Chaque titre garde un lien vers Nextcloud, repris dans le planning et
  l'agenda.
- **Compétences (CV)** : PDF ou texte, lu par Ollama. Tu valides la liste avant
  qu'elle soit enregistrée, et le fichier n'est pas conservé.

## Que faire à Paris

Sur `/sorties/agenda`, cherche dans
[l'agenda open data de la Ville de Paris](https://opendata.paris.fr/explore/dataset/que-faire-a-paris-/)
par semaine, mot-clé, catégorie ou gratuité. Un événement ajouté rejoint tes
sorties ; il n'est planifié qu'à ses dates, et un spectacle garde son horaire.

## Configuration (`.env`)

| Variable | Défaut | Rôle |
|---|---|---|
| `ALLOWED_HOSTS` | domaine, adresse Tailscale, `localhost` | Noms et adresses acceptés dans l'URL |
| `DATABASE_URL` | `sqlite:///./planning.db` | Base de données |
| `OLLAMA_BASE_URL` | `http://localhost:11434` | Serveur Ollama |
| `OLLAMA_MODEL` | `gemma3n` | Modèle utilisé |
| `OLLAMA_TIMEOUT_SECONDS` | `600` | Délai maximal d'une génération |
| `NEXTCLOUD_URL`, `NEXTCLOUD_USERNAME`, `NEXTCLOUD_APP_PASSWORD` | vides | Accès Nextcloud |
| `NEXTCLOUD_CALENDAR_NAME` | `planning` | Agenda cible (créé s'il n'existe pas) |
| `LUDODEX_DB_PATH` | `~/.local/share/ludodex/games.db` | Base Ludodex locale |
| `LUDODEX_SYNC` | `true` | Synchronise la bibliothèque à chaque changement de cette base |
| `DAY_START_TIME`, `DAY_END_TIME` | `10:00`, `22:30` | Lever et coucher proposés pour chaque semaine |
| `PAUSE_TIMES` | `12:30-13:30,16:00-16:30,20:00-21:00` | Pauses proposées pour chaque semaine |
| `PAUSE_DURATION_MINUTES` | `30` | Durée d'une pause indiquée sans heure de fin |

Le mot de passe d'application Nextcloud se génère dans Paramètres → Sécurité.
Sans configuration Nextcloud, la validation reste possible mais rien n'est
synchronisé.

### Modèle

`gemma3n` par défaut (`ollama pull gemma3n`), assez léger pour une machine
ordinaire. Un autre modèle peut être choisi avec `OLLAMA_MODEL`. La forme de la
réponse est imposée par un schéma JSON (sorties structurées d'Ollama) et le mode
« thinking » est désactivé.

Vérifications : `GET /api/ollama/health` et `GET /api/nextcloud/health`.

## Docker (derrière Traefik)

Ollama tourne aussi en conteneur, et n'est joignable que par l'application.

```bash
cp .env.example .env   # identifiants Nextcloud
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

## Sur le Raspberry Pi, avec Ollama sur le PC

C'est l'installation en service pour `planning.adrien-dev.fr`. Le Pi fait tourner
l'application (`docker-compose.pi.yml`) et garde la base ; le PC ne fournit
qu'Ollama, partagé sur Tailscale (`tailscale serve --bg --tcp 11434
tcp://127.0.0.1:11434`). PC éteint, le site reste consultable, mais aucun message
ne peut être lu.

Sur le Pi, `.env` contient `COMPOSE_FILE=docker-compose.pi.yml`. Mise à jour,
après un `git push` :

```bash
cd /mnt/ssd/containers/planning-app && git pull && docker compose up -d --build
```

La base Ludodex reste sur le PC, qui en envoie une copie au Pi à chaque
changement :

```bash
cp deploy/ludodex-vers-pi.{service,path} ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ludodex-vers-pi.path ludodex-vers-pi.service
```

## Sécurité

L'application n'a pas de mot de passe : quiconque la joint peut tout lire et
tout modifier. Elle doit rester sur le réseau local ou Tailscale (le filtre
`ipallowlist` de `docker-compose.yml`), jamais sur Internet. Les écritures
déclenchées depuis un autre site et les noms d'hôte inconnus sont refusés.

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
│   ├── briefing.py          # compréhension du message
│   ├── outings.py           # choix et placement des sorties
│   ├── paris_events.py      # agenda « Que faire à Paris »
│   ├── ludodex.py, nextcloud_media.py, cv.py  # imports
│   ├── video_duration.py    # durée d'une vidéo distante
│   ├── selection.py         # choix des sujets de la semaine
│   ├── ai.py                # idée de projet via Ollama
│   ├── assembly.py          # répartition sur les créneaux libres
│   └── nextcloud_service.py # synchronisation CalDAV
├── templates/
└── static/
```
