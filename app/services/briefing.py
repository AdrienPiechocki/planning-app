"""
Traduit le message libre de l'utilisateur en réglages pour la semaine.

L'IA reçoit le contenu utile de la base (bibliothèque, compétences, impératifs)
et répond selon un schéma JSON. Elle ne modifie rien elle-même : sa réponse est
vérifiée ici (identifiants existants, jours et heures valides), puis devient une
`WeeklyInput` que les algorithmes de planification exécutent.
"""
import json
import re
import unicodedata
from datetime import date

from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.services import ai, genre_match, limit_match, skill_match, task_match, title_match
from app.services.assembly import (
    CATEGORIES, MOMENTS, WEEKDAY_NAMES, default_pauses, parse_time,
)
from app.utils import week_dates

DEFAULT_SHARES = {"jeu": 35, "film_serie": 25, "projet_dev": 40}
# Une bibliothèque importée peut compter des centaines de titres : au-delà, l'IA
# ne reçoit que les plus pertinents pour le message.
MAX_ITEMS = 60
# Mots (sans accents) qui montrent que le message parle de sorties
OUTING_WORDS = re.compile(
    r"\b(sorties?|sortir|sors|musees?|expos?|expositions?|bal+ades?|promenades?|promener|"
    r"visites?|visiter|concerts?|spectacles?|theatre)\b"
)


def _object(properties: dict) -> dict:
    return {"type": "object", "properties": properties, "required": list(properties)}


def _array(items: dict) -> dict:
    return {"type": "array", "items": items}


_STRING = {"type": "string"}
_IDS = _array({"type": "integer"})
_DAY = {"type": "string", "enum": [*WEEKDAY_NAMES, "tous"]}

SCHEMA = _object({
    "sorties": _IDS,
    "nombre_sorties": {"type": "integer"},
    "jeux": _IDS,
    "films_series": _IDS,
    "competences": _IDS,
    "nouvelles_competences": _array(_STRING),
    "idee_projet": _STRING,
    "repartition": _object({c: {"type": "integer"} for c in CATEGORIES}),
    "preferences": _array(_object({
        "activite": {"type": "string", "enum": [*CATEGORIES, "sortie"]},
        "jour": _DAY,
        "moment": {"type": "string", "enum": [*MOMENTS, "tous"]},
    })),
    "imperatifs_exceptionnels": _array(_object({
        "nom": _STRING, "jour": {"type": "string", "enum": list(WEEKDAY_NAMES)},
        "heure_debut": _STRING, "heure_fin": _STRING,
    })),
    "imperatifs_recurrents_annules": _IDS,
    "inclure_weekend": {"type": "boolean"},
    "resume": _STRING,
})

SYSTEM_PROMPT = """Tu prépares le planning hebdomadaire de l'utilisateur à partir de son message.
Tu reçois sa bibliothèque, ses compétences et ses impératifs, avec leurs identifiants.
Réponds avec un objet JSON :
- "jeux", "films_series", "competences" : identifiants de ce que l'utilisateur demande pour cette semaine. \
Liste vide s'il n'a rien demandé de précis (le choix sera alors automatique). N'invente jamais d'identifiant.
- "nouvelles_competences" : noms des compétences que l'utilisateur veut travailler et qui ne sont pas \
dans sa liste, écrits comme dans son message. Liste vide sinon.
- "sorties" : identifiants des sorties de sa liste que l'utilisateur demande. Liste vide s'il n'en nomme aucune.
- "nombre_sorties" : nombre de sorties cette semaine. Reprends le nombre actuel, sauf si le message demande autre chose.
- "idee_projet" : l'idée de projet de développement formulée par l'utilisateur, sinon "".
- "repartition" : part du temps libre, en pourcentage, pour "jeu", "film_serie" et "projet_dev". \
Reprends la répartition actuelle, sauf si le message demande de la changer. 0 = rien de cette catégorie cette semaine.
- "preferences" : seulement les moments explicitement demandés (ex: "un film vendredi soir" donne \
{"activite": "film_serie", "jour": "vendredi", "moment": "soir"}). "tous" si le jour ou le moment n'est pas précisé.
- "imperatifs_exceptionnels" : rendez-vous et obligations ponctuels mentionnés, avec les heures au format "HH:MM" \
("" si inconnues). Si la fin n'est pas précisée, compte une heure.
- "imperatifs_recurrents_annules" : identifiants des impératifs récurrents que l'utilisateur annule cette semaine.
- "inclure_weekend" : true seulement si l'utilisateur parle de planifier le samedi ou le dimanche.
- "resume" : une à trois phrases, adressées à l'utilisateur en le tutoyant, disant ce que tu as retenu \
et ce que tu n'as pas pu prendre en compte (ex: un titre absent de sa bibliothèque)."""


def default_shares(db: Session) -> dict:
    """La répartition utilisée la dernière fois, sinon la répartition par défaut."""
    last = (
        db.query(models.WeeklyInput)
        .filter(models.WeeklyInput.repartition.isnot(None))
        .order_by(models.WeeklyInput.id.desc())
        .first()
    )
    return json.loads(last.repartition) if last else dict(DEFAULT_SHARES)


def default_hours(db: Session) -> tuple[str, str]:
    """(lever, coucher) utilisés la dernière fois, sinon ceux de la configuration."""
    last = (
        db.query(models.WeeklyInput)
        .filter(models.WeeklyInput.heure_lever.isnot(None))
        .order_by(models.WeeklyInput.id.desc())
        .first()
    )
    return (last.heure_lever, last.heure_coucher) if last else (settings.day_start_time, settings.day_end_time)


def last_pauses(db: Session) -> dict:
    """Les pauses utilisées la dernière fois, sinon celles de la configuration."""
    last = (
        db.query(models.WeeklyInput)
        .filter(models.WeeklyInput.pauses.isnot(None))
        .order_by(models.WeeklyInput.id.desc())
        .first()
    )
    return json.loads(last.pauses) if last else default_pauses()


def clean_shares(raw, fallback: dict) -> dict:
    """Des entiers entre 0 et 100 ; `fallback` si c'est inexploitable ou tout à zéro."""
    try:
        shares = {c: min(100, max(0, int(raw[c]))) for c in CATEGORIES}
    except (KeyError, TypeError, ValueError):
        return dict(fallback)
    return shares if any(shares.values()) else dict(fallback)


def default_outing_count(db: Session) -> int:
    """Le nombre choisi la dernière fois ; sinon une sortie, que l'IA sait proposer."""
    last = (
        db.query(models.WeeklyInput)
        .filter(models.WeeklyInput.repartition.isnot(None))
        .order_by(models.WeeklyInput.id.desc())
        .first()
    )
    return last.nombre_sorties if last else 1


def _words(text: str) -> str:
    """Minuscules, sans accents ni ponctuation."""
    plain = unicodedata.normalize("NFKD", text.casefold()).encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", plain))


def _most_relevant(items: list, title, message: str, started=lambda item: False) -> list:
    """Les titres cités dans le message d'abord, puis ceux en cours, dans la limite de MAX_ITEMS."""
    text = f" {_words(message)} "
    said = set(text.split())

    def score(item) -> float:
        name = _words(title(item))
        long_words = [w for w in name.split() if len(w) >= 4]
        partial = sum(w in said for w in long_words) / len(long_words) if long_words else 0
        return 3 * bool(name and f" {name} " in text) + 2 * partial + started(item)

    return sorted(items, key=score, reverse=True)[:MAX_ITEMS]


# Mots (sans accents) qui montrent que le message décrit un projet de développement
PROJECT_WORDS = re.compile(
    r"\b(projets?|appli|applications?|coder|code|developper|programmer|programme|scripts?|"
    r"bot|logiciel|outil|site|plugin|api)\b"
)


def _talks_about_outings(db: Session, message: str) -> bool:
    """Le message évoque-t-il une sortie, en général ou par le nom d'une des tiennes ?"""
    text = _words(message)
    said = set(text.split())
    return bool(OUTING_WORDS.search(text)) or any(
        said & {w for w in _words(o.nom).split() if len(w) >= 4} for o in db.query(models.Outing)
    )


def build_context(db: Session, message: str = "") -> str:
    """Le contenu de la base utile pour comprendre le message."""
    media = db.query(models.MediaItem).filter(models.MediaItem.statut != models.MediaStatus.TERMINE).all()

    def relevant(items):
        return _most_relevant(items, lambda m: m.titre, message,
                              lambda m: m.statut == models.MediaStatus.EN_COURS)

    games = relevant([m for m in media if m.type == models.MediaType.JEU_VIDEO])
    films = relevant([m for m in media if m.type != models.MediaType.JEU_VIDEO])
    outings = _most_relevant(db.query(models.Outing).all(), lambda o: o.nom, message, lambda o: not o.faite)
    data = {
        "jeux": [{"id": m.id, "titre": m.titre, "statut": m.statut.value} for m in games],
        "films_series": [{"id": m.id, "titre": m.titre, "type": m.type.value, "statut": m.statut.value}
                         for m in films],
        "sorties": [{"id": o.id, "nom": o.nom, "type": o.type, "lieu": o.lieu,
                     "departement": models.IDF_DEPARTMENTS.get(o.departement), "deja_faite": o.faite,
                     **({"jusqu_au": o.date_fin.isoformat()} if o.date_fin else {})}
                    for o in outings],
        "competences": [{"id": s.id, "nom": s.nom, "niveau": s.niveau_actuel,
                         "envie_apprentissage": s.est_envie_apprentissage}
                        for s in db.query(models.SkillGoal)],
        "imperatifs_recurrents": [
            {"id": r.id, "nom": r.nom, "jour": r.jour_prefere or "lundi au vendredi",
             "debut": r.heure_debut.strftime("%H:%M") if r.heure_debut else None,
             "fin": r.heure_fin.strftime("%H:%M") if r.heure_fin else None}
            for r in db.query(models.RecurringConstraint).filter_by(actif=True)
        ],
    }
    return json.dumps(data, ensure_ascii=False)


def interpret(db: Session, message: str, shares: dict, outing_count: int) -> dict:
    """Demande à l'IA de lire le message. Lève `ai.OllamaError` en cas d'échec."""
    user_prompt = (
        f"Base de données :\n{build_context(db, message)}\n\n"
        f"Répartition actuelle : {json.dumps(shares)}\n"
        f"Nombre de sorties actuel : {outing_count}\n\n"
        f"Message de l'utilisateur :\n{message}"
    )
    raw = ai.call_ollama(SYSTEM_PROMPT, user_prompt, SCHEMA)
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ai.OllamaError(f"Réponse d'Ollama non-JSON ou tronquée: {raw[:500]}") from exc
    if not isinstance(parsed, dict):
        raise ai.OllamaError("Réponse d'Ollama inattendue (objet attendu).")
    return parsed


def _list(value) -> list:
    return value if isinstance(value, list) else []


def create_week(
    db: Session, semaine_du: date, message: str, shares: dict, outing_count: int = 0,
    hours: tuple[str, str] | None = None, pauses: dict | None = None,
) -> models.WeeklyInput:
    """
    Enregistre la semaine à planifier. Sans message, aucun appel à l'IA : tous les
    impératifs récurrents s'appliquent et les sujets sont choisis automatiquement.
    """
    message = message.strip()
    lever, coucher = hours or default_hours(db)
    pauses = last_pauses(db) if pauses is None else pauses
    understood = interpret(db, message, shares, outing_count) if message else {}
    shares = clean_shares(understood.get("repartition"), shares)
    resume = str(understood.get("resume") or "").strip()

    def known(key: str, query) -> list[int]:
        """Les identifiants proposés par l'IA qui existent vraiment."""
        valid = {row.id for row in query}
        return list(dict.fromkeys(i for i in _list(understood.get(key)) if isinstance(i, int) and i in valid))

    media = db.query(models.MediaItem)
    games = known("jeux", media.filter(models.MediaItem.type == models.MediaType.JEU_VIDEO))
    films = known("films_series", media.filter(models.MediaItem.type != models.MediaType.JEU_VIDEO))
    skills = known("competences", db.query(models.SkillGoal))
    # Une compétence nommée dans le message l'emporte sur les choix du modèle, et
    # n'a pas besoin d'être enregistrée.
    asked_skills, new_skills = skill_match.requested_skills(
        message, _list(understood.get("nouvelles_competences")), db.query(models.SkillGoal).all(),
        excluded=[m.titre for m in media.all()],
    )
    if asked_skills or new_skills:
        skills = asked_skills
        shares["projet_dev"] = shares["projet_dev"] or 10

    # Ce que le message demande explicitement, repéré par le code, remplace les
    # choix du modèle : un petit modèle en oublie, et en ajoute de son cru.
    said = limit_match.without_limits(message)
    cited = title_match.mentioned(said, media.all())
    # Une saga sans titre précis : l'épisode en cours, s'il n'y en a qu'un.
    series_notes = []
    for label, members in title_match.series_mentioned(said, media.all()):
        if any(m in cited for m in members):
            continue
        started = [m for m in members if m.statut == models.MediaStatus.EN_COURS]
        if len(started) == 1:
            cited.append(started[0])
            series_notes.append(f"Pour « {label} », j'ai pris « {started[0].titre} », que tu as en cours.")
        else:
            titles = ", ".join(f"« {m.titre} »" for m in members)
            series_notes.append(f"« {label} » désigne plusieurs titres ({titles}) : précise lequel.")
    cited_games = [m.id for m in cited if m.type == models.MediaType.JEU_VIDEO]
    cited_films = [m.id for m in cited if m.type != models.MediaType.JEU_VIDEO]
    playable = media.filter(
        models.MediaItem.type == models.MediaType.JEU_VIDEO,
        models.MediaItem.statut != models.MediaStatus.TERMINE,
    ).all()
    genres = [] if cited_games else genre_match.requested_genres(message, playable)
    of_genre = [g.id for g in genre_match.games_matching(playable, genres)] if genres else []

    overridden = (cited_films and set(films) != set(cited_films)) or (cited_games and set(games) != set(cited_games))
    games = cited_games or of_genre or games
    films = cited_films or films
    # Plusieurs jeux du genre demandé : un seul est tiré au sort parmi eux.
    game_count = 1 if of_genre else (len(games) or 1)
    if cited_games or of_genre:
        shares["jeu"] = shares["jeu"] or 10
    if cited_films:
        shares["film_serie"] = shares["film_serie"] or 10
    if overridden or genres:
        # Le résumé du modèle ne correspond plus à ce qui est retenu.
        notes = []
        if cited:
            notes.append("Titres reconnus dans ta bibliothèque : " + ", ".join(m.titre for m in cited) + ".")
        if of_genre:
            names = [g.titre for g in playable if g.id in of_genre]
            listed = ", ".join(names[:5]) + ("…" if len(names) > 5 else "")
            notes.append(f"Jeu « {', '.join(genres)} » tiré au sort parmi : {listed}.")
        elif genres:
            notes.append(f"Aucun jeu ne réunit les genres « {', '.join(genres)} ».")
        resume = " ".join(notes)
    resume = " ".join(filter(None, [resume, *series_notes]))
    if new_skills:
        resume = f"{resume} Projet de la semaine sur : {', '.join(new_skills)} (sans l'ajouter à tes compétences).".strip()

    # Un petit modèle invente volontiers des sorties : ce qu'il en dit n'est pris
    # en compte que si le message en parle. Sinon le réglage du formulaire fait foi.
    outings_mentioned = _talks_about_outings(db, message)
    if not outings_mentioned:
        understood.pop("sorties", None)
    outings = known("sorties", db.query(models.Outing))
    asked_count = understood.get("nombre_sorties") if outings_mentioned else None
    if isinstance(asked_count, int):
        outing_count = min(7, max(0, asked_count))
    outing_count = max(outing_count, len(outings))

    recurring = db.query(models.RecurringConstraint).filter_by(actif=True).all()
    cancelled = set(known("imperatifs_recurrents_annules", recurring))

    preferences = [
        p for p in _list(understood.get("preferences"))
        if isinstance(p, dict) and p.get("activite") in (*CATEGORIES, "sortie")
        and (p["activite"] != "sortie" or outings_mentioned)
        # "tous les jours, à toute heure" n'est pas un moment demandé, et
        # réserverait tous les créneaux au détriment de la répartition.
        and (p["activite"] == "sortie" or p.get("jour") in WEEKDAY_NAMES or p.get("moment") in MOMENTS)
    ]
    # Demander un moment pour une activité implique de la programmer.
    for p in preferences:
        if p["activite"] == "sortie":
            outing_count = outing_count or 1
        else:
            shares[p["activite"]] = shares[p["activite"]] or 10

    exceptions = [
        e for e in _list(understood.get("imperatifs_exceptionnels"))
        if isinstance(e, dict) and e.get("nom") and e.get("jour") in WEEKDAY_NAMES
    ]
    # Les choses à faire sont repérées par le code ; si le modèle en a aussi fait
    # un rendez-vous, c'est un doublon.
    library = media.all()
    tasks = task_match.requested_tasks(message, lambda text: bool(title_match.mentioned(text, library)))

    def long_words(text):
        return {w for w in _words(str(text)).split() if len(w) >= 4}

    exceptions = [e for e in exceptions if not any(long_words(e["nom"]) & long_words(t["nom"]) for t in tasks)]
    if tasks:
        resume = f"{resume} À faire : {', '.join(t['nom'] for t in tasks)}.".strip()
    limits = limit_match.requested_limits(message, library)
    names = {m.id: m.titre for m in library}
    labels = {"jeu": "les jeux", "film_serie": "les films et séries", "projet_dev": "le projet"}
    for limit in limits:
        what = names.get(limit.get("media_id")) or labels[limit["activite"]]
        amount = (f"{limit['episodes']} épisode(s)" if "episodes" in limit
                  else "%d h %02d" % divmod(limit["minutes"], 60) if limit["minutes"] >= 60
                  else f"{limit['minutes']} min")
        resume = f"{resume} Pas plus de {amount} par jour pour {what}.".strip()
    weekend_days = WEEKDAY_NAMES[5:]
    include_weekend = understood.get("inclure_weekend") is True or any(
        item.get("jour") in weekend_days for item in preferences + exceptions + tasks
    )
    days = week_dates(semaine_du, include_weekend=True)

    weekly_input = models.WeeklyInput(
        semaine_du=days[0],
        message=message,
        resume=resume,
        taches=json.dumps(tasks, ensure_ascii=False),
        limites=json.dumps(limits),
        heure_lever=lever,
        heure_coucher=coucher,
        pauses=json.dumps(pauses),
        repartition=json.dumps(shares),
        preferences=json.dumps(preferences),
        inclure_weekend=include_weekend,
        nombre_sorties=outing_count,
        sortie_ids=json.dumps(outings),
        recurring_constraints_actives=json.dumps([r.id for r in recurring if r.id not in cancelled]),
        # Des titres demandés sont pris tels quels ; sinon un choix automatique.
        jeu_mode="aleatoire" if games else "priorise",
        nombre_jeux=game_count if shares["jeu"] else 0,
        loisir_jeu_media_ids=json.dumps(games),
        film_serie_mode="aleatoire" if films else "priorise",
        nombre_films_series=(len(films) or 1) if shares["film_serie"] else 0,
        loisir_film_serie_media_ids=json.dumps(films),
        dev_mode="manuel" if skills or new_skills else "aleatoire",
        projet_dev_skill_ids=json.dumps(skills),
        competences_libres=json.dumps(new_skills, ensure_ascii=False),
        # Sinon le modèle transforme n'importe quelle tâche ("emballer les
        # cadeaux") en idée de projet, qui s'impose ensuite à l'IA.
        notes_projet_dev=(
            str(understood.get("idee_projet") or "").strip() if PROJECT_WORDS.search(_words(message)) else ""
        ),
    )
    for e in exceptions:
        weekly_input.exceptional_constraints.append(models.ExceptionalConstraint(
            nom=str(e["nom"])[:200],
            jour=days[WEEKDAY_NAMES.index(e["jour"])],
            heure_debut=parse_time(e.get("heure_debut")),
            heure_fin=parse_time(e.get("heure_fin")),
        ))
    db.add(weekly_input)
    db.commit()
    db.refresh(weekly_input)
    return weekly_input
