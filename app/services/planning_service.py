"""
Orchestration de la génération d'un planning.

Principe de conception :
- Les impératifs sont insérés de façon DÉTERMINISTE : ce sont des faits exacts
  (dates/heures) qu'on ne laisse pas une IA déplacer ou halluciner.
- Le choix des sujets de la semaine est un algorithme (`selection.py`).
- L'IA comprend le message de l'utilisateur (`briefing.py`), rédige l'idée de
  projet dev (`ai.py`, ou `improvements.py` pour tes dépôts GitHub) et choisit des sorties dans l'agenda (`outing_ideas.py`).
- La répartition sur les créneaux libres est un algorithme (`assembly.py`).
"""
import json
import logging
from datetime import date, timedelta

from sqlalchemy.orm import Session

from app import models
from app.services import ai, github, improvements, interests, outing_ideas, paris_events, refine, sessions
from app.services.outings import place_outings, select_outings
from app.services.assembly import (
    BLOCK_TARGET_MINUTES, assemble_weekly_blocks, compute_pause_slots, day_bounds, parse_time, place_tasks,
    step_description,
)
from app.services.selection import select_project_skills, select_weekly_subjects
from app.utils import WEEKDAY_NAMES_FR, week_dates

logger = logging.getLogger(__name__)

WEEKDAY_NAMES = [name.lower() for name in WEEKDAY_NAMES_FR]
HISTORY_SIZE = 30  # nombre de projets passés signalés à l'IA pour éviter les répétitions
# Les idées de projet comme de sorties : une au planning, les autres au choix.
OPEN_STATUSES = (models.ProjectStatus.PROPOSE.value, models.ProjectStatus.ALTERNATIVE.value)
# Ce que "Tout régénérer" remplace : tout sauf les impératifs.
GENERATED_CATEGORIES = (
    models.ActivityCategory.LOISIR, models.ActivityCategory.PROJET_DEV, models.ActivityCategory.SORTIE,
)


def _days(weekly_input: models.WeeklyInput) -> list[date]:
    return week_dates(weekly_input.semaine_du, weekly_input.inclure_weekend)


def _pause_slots(weekly_input: models.WeeklyInput) -> list[dict]:
    pauses = json.loads(weekly_input.pauses) if weekly_input.pauses else None
    return compute_pause_slots(_days(weekly_input), pauses)


def _occupied_slot(jour: date, debut, fin, titre: str) -> dict:
    return {"jour": jour.isoformat(), "heure_debut": debut.strftime("%H:%M"),
            "heure_fin": fin.strftime("%H:%M"), "titre": titre}


def _occupied_by_blocks(blocks: list[models.PlanningBlock]) -> list[dict]:
    return [_occupied_slot(b.jour, b.heure_debut, b.heure_fin, b.titre)
            for b in blocks if b.heure_debut and b.heure_fin]


# ---------------------------------------------------------------------------
# Impératifs
# ---------------------------------------------------------------------------
def insert_deterministic_blocks(
    db: Session, planning: models.GeneratedPlanning, weekly_input: models.WeeklyInput,
) -> list[dict]:
    """
    Crée les blocs des impératifs récurrents actifs et exceptionnels, puis des
    tâches à faire dans les créneaux restants.
    Un impératif récurrent sans jour précis s'applique du lundi au vendredi ;
    un impératif fixé au samedi ou dimanche n'apparaît que si le week-end est inclus.
    Retourne les créneaux occupés.
    """
    days = _days(weekly_input)
    created: list[models.PlanningBlock] = []

    active_ids = set()
    if weekly_input.recurring_constraints_actives:
        try:
            active_ids = set(json.loads(weekly_input.recurring_constraints_actives))
        except (json.JSONDecodeError, TypeError):
            logger.warning("recurring_constraints_actives illisible pour weekly_input %s", weekly_input.id)

    if active_ids:
        recurring = (
            db.query(models.RecurringConstraint)
            .filter(models.RecurringConstraint.id.in_(active_ids), models.RecurringConstraint.actif.is_(True))
            .all()
        )
        for rc in recurring:
            preferred = (rc.jour_prefere or "").lower()
            if preferred in WEEKDAY_NAMES:
                targets = [d for d in days if WEEKDAY_NAMES[d.weekday()] == preferred]
            else:
                targets = [d for d in days if d.weekday() < 5]
            for jour in targets:
                created.append(models.PlanningBlock(
                    planning_id=planning.id, jour=jour,
                    heure_debut=rc.heure_debut, heure_fin=rc.heure_fin,
                    titre=rc.nom, description=rc.description or "",
                    categorie=models.ActivityCategory.IMPERATIF_RECURRENT, ordre=0,
                ))

    for ec in weekly_input.exceptional_constraints:
        created.append(models.PlanningBlock(
            planning_id=planning.id, jour=ec.jour,
            heure_debut=ec.heure_debut, heure_fin=ec.heure_fin,
            titre=ec.nom, description=ec.description or "",
            categorie=models.ActivityCategory.IMPERATIF_EXCEPTIONNEL, ordre=0,
        ))

    tasks = place_tasks(
        days, _occupied_by_blocks(created) + _pause_slots(weekly_input),
        json.loads(weekly_input.taches or "[]"),
        day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher),
    )
    for task, jour, start, end in tasks:
        created.append(models.PlanningBlock(
            planning_id=planning.id, jour=jour, heure_debut=start, heure_fin=end,
            titre=task["nom"], description="",
            categorie=models.ActivityCategory.IMPERATIF_EXCEPTIONNEL, ordre=0,
        ))

    occupied = _occupied_by_blocks(created)
    db.add_all(created)
    db.commit()
    return occupied


# ---------------------------------------------------------------------------
# Activités
# ---------------------------------------------------------------------------
def build_loisir_activity(media_item: models.MediaItem, notes_libres: str = "") -> dict:
    """
    Activité de loisir, sans IA. Un FILM se regarde en une seule fois :
    `max_sessions` est forcé à 1. Une série ou un jeu gardent leur plafond
    (`sessions_restantes`, illimité si None).
    """
    verbe = "Jouer à" if media_item.type == models.MediaType.JEU_VIDEO else "Regarder"
    max_sessions = media_item.sessions_restantes
    if media_item.type == models.MediaType.FILM:
        max_sessions = 1 if max_sessions is None else min(max_sessions, 1)
    return {
        "titre": f"{verbe} {media_item.titre}",
        "description": " — ".join(filter(None, [notes_libres.strip(), media_item.url])),
        "categorie": "loisir",
        "duree_minutes": media_item.duree_session_minutes or BLOCK_TARGET_MINUTES,
        "max_sessions": max_sessions,
        # Un épisode ou un film ne s'étire pas pour remplir un créneau.
        "entier": media_item.type != models.MediaType.JEU_VIDEO,
    }


def _limited(weekly_input: models.WeeklyInput, activity: dict, category: str, media=None) -> dict:
    """L'activité avec les durées maximales par jour qui la concernent."""
    limits = []
    for limit in json.loads(weekly_input.limites or "[]"):
        if media is not None and limit.get("media_id") == media.id:
            key = f"media:{media.id}"
        elif limit.get("activite") == category:
            key = category
        else:
            continue
        minutes = limit.get("minutes") or limit["episodes"] * activity["duree_minutes"]
        limits.append((key, minutes))
    return {**activity, "limites": limits} if limits else activity


def _project_activity(project: dict) -> dict:
    return {**project, "description": _described(project["description"], project.get("url")),
            "categorie": "projet_dev", "duree_minutes": BLOCK_TARGET_MINUTES, "max_sessions": None}


def _described(description: str, url: str | None) -> str:
    """La description d'un bloc, avec le lien du dépôt à améliorer."""
    return " — ".join(filter(None, [description, url]))


def _propose_improvements(
    db: Session, skills: list, message: str, notes: str, history: list[str],
) -> tuple[list[dict], str, bool]:
    """
    (idées, avertissement, dépôt cité). Un dépôt cité dans la demande reçoit les
    trois idées ; sinon deux dépôts en reçoivent une chacun, et aucun si la
    demande décrit autre chose.
    """
    user = github.get_user(db)
    if not user:
        return [], "", False
    try:
        repos = github.list_repos(user)
    except github.GitHubError:
        return [], "Pas d'amélioration de tes projets : GitHub est indisponible.", False
    named = improvements.named_repos(repos, f"{message}\n{notes}")
    if named:
        return improvements.improve(named[0], skills, notes, history, ai.IDEAS), "", True
    if notes.strip():
        return [], "", False
    found = []
    for repo in improvements.pick_repos(repos, skills):
        found += improvements.improve(repo, skills, "", history, 1)
    return found, "", False


def _propose_projects(
    db: Session, weekly_input: models.WeeklyInput, skills: list, autre_idee: bool = False,
) -> tuple[list[dict], str]:
    """
    (idées, avertissement) : des améliorations de tes dépôts d'abord, complétées
    par un nouveau projet. L'IA connaît les projets déjà proposés. Pour d'« autres
    idées », celle du message n'est plus imposée.
    """
    previous = (
        db.query(models.ProjectIdea.titre)
        .order_by(models.ProjectIdea.id.desc())
        .limit(HISTORY_SIZE)
        .all()
    )
    notes = "" if autre_idee else weekly_input.notes_projet_dev or ""
    history = [titre for (titre,) in previous]
    message = "" if autre_idee else weekly_input.message or ""
    improved, warning, named = _propose_improvements(db, skills, message, notes, history)
    if named and improved:
        return improved, warning
    fresh = ai.generate_projects(skills, notes, history, interests.get_list(db), exiger_nouveau=autre_idee)
    return (improved + fresh[:1] if improved else fresh), warning


def _discard_open(ideas: list) -> None:
    for idea in ideas:
        if idea.statut in OPEN_STATUSES:
            idea.statut = models.ProjectStatus.ECARTE.value


def _record_projects(planning: models.GeneratedPlanning, skills: list, ideas: list[dict]) -> None:
    """
    Enregistre les nouvelles idées : la première est mise au planning, les autres
    restent au choix. Les précédentes restées sans suite sont écartées.
    """
    _discard_open(planning.project_ideas)
    for index, idea in enumerate(ideas):
        planning.project_ideas.append(models.ProjectIdea(
            titre=idea["titre"],
            description=idea["description"],
            sujets="GitHub" if idea.get("url") else " + ".join(s.nom for s in skills),
            url=idea.get("url"),
            skill_ids=json.dumps([s.id for s in skills if s.id is not None]),
            statut=OPEN_STATUSES[0 if index == 0 else 1],
        ))


def clear_history(db: Session, model: type[models.ProjectIdea] | type[models.OutingIdea]) -> None:
    """
    Oublie les idées proposées par l'IA (`model` : projets ou sorties). Restent
    celles au planning de la semaine en cours ou à venir, pour pouvoir encore les
    remplacer, et les projets en cours.
    """
    current = {
        planning_id for (planning_id,) in
        db.query(models.GeneratedPlanning.id)
        .join(models.WeeklyInput)
        .filter(models.WeeklyInput.semaine_du > date.today() - timedelta(days=7))
    }
    for idea in db.query(model):
        on_planning = idea.statut == models.ProjectStatus.PROPOSE.value and idea.planning_id in current
        if not on_planning and idea.statut != models.ProjectStatus.EN_COURS.value:
            db.delete(idea)
    db.commit()


def _dev_blocks(planning: models.GeneratedPlanning) -> list[models.PlanningBlock]:
    return sorted(
        (b for b in planning.blocks if b.categorie == models.ActivityCategory.PROJET_DEV),
        key=lambda b: (b.jour, b.heure_debut is not None, b.heure_debut),
    )


def _rename_dev_blocks(planning: models.GeneratedPlanning, title: str, description: str) -> None:
    for step, block in enumerate(_dev_blocks(planning), start=1):
        block.titre = title
        block.description = step_description(description, step)


def _minutes(block: models.PlanningBlock) -> int:
    return (block.heure_fin.hour - block.heure_debut.hour) * 60 + block.heure_fin.minute - block.heure_debut.minute


def _detail_sessions(planning: models.GeneratedPlanning, title: str, description: str, url: str | None) -> str:
    """
    Donne à chaque séance son étape du projet. Si l'IA échoue, les blocs gardent
    la description du projet, et on retourne un avertissement.
    """
    blocks = [b for b in _dev_blocks(planning) if b.heure_debut and b.heure_fin]
    if not blocks:
        return ""
    steps = sessions.plan(title, description, url, [_minutes(b) for b in blocks])
    if not steps:
        return "Le détail des séances du projet n'a pas pu être rédigé."
    for number, (block, step) in enumerate(zip(blocks, steps), start=1):
        block.description = _described(f"Séance {number}/{len(blocks)} : {step}", url)
    return ""


def choose_project(db: Session, planning: models.GeneratedPlanning, idea_id: int) -> None:
    """Met au planning une des autres idées proposées, sur les mêmes créneaux."""
    chosen = next((
        i for i in planning.project_ideas
        if i.id == idea_id and i.statut == models.ProjectStatus.ALTERNATIVE.value
    ), None)
    if not chosen:
        return
    for idea in planning.project_ideas:
        if idea.statut == models.ProjectStatus.PROPOSE.value:
            idea.statut = models.ProjectStatus.ALTERNATIVE.value
    chosen.statut = models.ProjectStatus.PROPOSE.value
    _rename_dev_blocks(planning, chosen.titre, _described(chosen.description, chosen.url))
    planning.generation_warning = _detail_sessions(planning, chosen.titre, chosen.description, chosen.url) or None
    db.commit()


# ---------------------------------------------------------------------------
# Idées de sorties
# ---------------------------------------------------------------------------
def _propose_outings(db: Session, days: list[date], occupied: list[dict], bounds) -> tuple[list[dict], str]:
    """
    (événements choisis par l'IA, avertissement). Ce qui a déjà été proposé ou
    figure dans la liste des sorties n'est pas reproposé.
    """
    known = {source for (source,) in db.query(models.OutingIdea.source_id)}
    known |= {source for (source,) in db.query(models.Outing.source_id) if source}
    try:
        events = outing_ideas.candidates(days, occupied, known, bounds)
    except paris_events.AgendaError:
        return [], "Pas d'idée de sortie : l'agenda « Que faire à Paris » est indisponible."
    if not events:
        return [], "Pas d'idée de sortie : rien de nouveau dans l'agenda ne tient dans ta semaine."
    found = outing_ideas.choose(events, interests.get_list(db))
    if not found:
        return [], "Pas d'idée de sortie : Ollama est indisponible ou sa réponse est invalide."
    # Les vraies heures, connues après coup, peuvent ne plus convenir à ta semaine.
    found = [paris_events.with_page_hours(e) for e in found]
    found = [e for e in found if place_outings(days, occupied, [outing_ideas.to_outing(e)], [], bounds)[0]]
    return found, "" if found else "Pas d'idée de sortie : les horaires des événements choisis ne te conviennent pas."


def _record_outings_as_choices(planning: models.GeneratedPlanning, events: list[dict]) -> None:
    for event in events:
        planning.outing_ideas.append(models.OutingIdea(
            source_id=event["id"],
            nom=event["nom"],
            pourquoi=event["pourquoi"],
            evenement=outing_ideas.dump(event),
            statut=models.ProjectStatus.ALTERNATIVE.value,
        ))


def _record_outings(planning: models.GeneratedPlanning, events: list[dict]) -> None:
    """La première est au planning, les autres au choix."""
    _discard_open(planning.outing_ideas)
    _record_outings_as_choices(planning, events)
    if events:
        next(i for i in planning.outing_ideas
             if i.statut == models.ProjectStatus.ALTERNATIVE.value
             and i.source_id == events[0]["id"]).statut = models.ProjectStatus.PROPOSE.value


def _idea_outing(event: dict) -> models.Outing:
    """La sortie à placer, avec le mot de l'IA en description."""
    outing = outing_ideas.to_outing(event)
    outing.notes = " ".join(filter(None, [event["pourquoi"], outing.notes]))
    return outing


def _idea_block(planning: models.GeneratedPlanning, idea: models.OutingIdea) -> models.PlanningBlock | None:
    title = f"Sortie : {idea.nom}"[:300]
    return next((
        b for b in planning.blocks if b.categorie == models.ActivityCategory.SORTIE and b.titre == title
    ), None)


def _make_room(planning: models.GeneratedPlanning, taken: dict) -> None:
    """Déplace (ou retire) les loisirs et le projet dev qui chevauchent la nouvelle sortie."""
    weekly_input = planning.weekly_input
    start, end = parse_time(taken["heure_debut"]), parse_time(taken["heure_fin"])
    movable = (models.ActivityCategory.LOISIR, models.ActivityCategory.PROJET_DEV)
    moved = [
        b for b in planning.blocks
        if b.categorie in movable and b.jour.isoformat() == taken["jour"]
        and b.heure_debut and b.heure_fin and b.heure_debut < end and b.heure_fin > start
    ]
    if not moved:
        return
    occupied = _occupied_by_blocks([b for b in planning.blocks if b not in moved])
    steps = [b.description for b in _dev_blocks(planning)]
    tasks = [{
        "block": b, "jour": WEEKDAY_NAMES[b.jour.weekday()],
        "duree": (b.heure_fin.hour - b.heure_debut.hour) * 60 + b.heure_fin.minute - b.heure_debut.minute,
    } for b in moved]
    placed = place_tasks(
        _days(weekly_input), occupied + [taken] + _pause_slots(weekly_input), tasks,
        day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher),
    )
    limited = json.loads(weekly_input.limites or "[]")
    for task, jour, new_start, new_end in placed:
        doubled = limited and jour != task["block"].jour and any(
            b is not task["block"] and b.jour == jour and b.categorie == task["block"].categorie
            for b in planning.blocks
        )
        if new_start is None or doubled:
            planning.blocks.remove(task["block"])  # delete-orphan : supprimé de la base
        else:
            task["block"].jour, task["block"].heure_debut, task["block"].heure_fin = jour, new_start, new_end
    for block, step in zip(_dev_blocks(planning), steps):
        block.description = step


def choose_outing(db: Session, planning: models.GeneratedPlanning, idea_id: int) -> None:
    """Met au planning une des autres sorties proposées, à la place de celle qui y est."""
    planning.generation_warning = None
    chosen = next((
        i for i in planning.outing_ideas
        if i.id == idea_id and i.statut == models.ProjectStatus.ALTERNATIVE.value
    ), None)
    if not chosen:
        return
    current = next((i for i in planning.outing_ideas if i.statut == models.ProjectStatus.PROPOSE.value), None)
    old_block = _idea_block(planning, current) if current else None

    weekly_input = planning.weekly_input
    fixed = (
        models.ActivityCategory.IMPERATIF_RECURRENT, models.ActivityCategory.IMPERATIF_EXCEPTIONNEL,
        models.ActivityCategory.SORTIE,
    )
    kept = [b for b in planning.blocks if b.categorie in fixed and b is not old_block]
    other_days = {b.jour for b in kept if b.categorie == models.ActivityCategory.SORTIE}
    blocks, _ = place_outings(
        [d for d in _days(weekly_input) if d not in other_days], _occupied_by_blocks(kept),
        [_idea_outing(outing_ideas.load(chosen.evenement))], json.loads(weekly_input.preferences or "[]"),
        day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher),
    )
    if not blocks:
        planning.generation_warning = f"Pas de créneau cette semaine pour la sortie « {chosen.nom} »."
        return

    if old_block:
        planning.blocks.remove(old_block)
    if current:
        current.statut = models.ProjectStatus.ALTERNATIVE.value
    chosen.statut = models.ProjectStatus.PROPOSE.value
    _make_room(planning, blocks[0])
    _add_blocks(db, planning, blocks)
    db.commit()
    db.refresh(planning)


def refine_project(db: Session, planning: models.GeneratedPlanning, idea_id: int, remark: str) -> None:
    """
    Retravaille une idée d'après la remarque, et la met au planning. Les versions
    précédentes restent au choix, pour pouvoir revenir en arrière.
    """
    planning.generation_warning = None
    selected = (models.ProjectStatus.PROPOSE.value, models.ProjectStatus.EN_COURS.value)
    idea = next((
        i for i in planning.project_ideas
        if i.id == idea_id and i.statut in (*selected, models.ProjectStatus.ALTERNATIVE.value)
    ), None)
    if not idea or not remark.strip():
        return
    refined = refine.refine(idea, remark.strip())
    if not refined:
        planning.generation_warning = "L'idée n'a pas pu être affinée : Ollama est indisponible. Réessaie."
        return

    for other in planning.project_ideas:
        if other.statut in selected:
            other.statut = models.ProjectStatus.ALTERNATIVE.value
    planning.project_ideas.append(models.ProjectIdea(
        titre=refined["titre"], description=refined["description"], sujets=idea.sujets,
        skill_ids=idea.skill_ids, url=idea.url, statut=models.ProjectStatus.PROPOSE.value,
    ))
    _rename_dev_blocks(planning, refined["titre"], _described(refined["description"], idea.url))
    planning.generation_warning = _detail_sessions(
        planning, refined["titre"], refined["description"], idea.url,
    ) or None
    db.commit()


def _add_blocks(db: Session, planning: models.GeneratedPlanning, blocks: list[dict]) -> None:
    for i, b in enumerate(blocks):
        db.add(models.PlanningBlock(
            planning_id=planning.id,
            ordre=i,
            jour=date.fromisoformat(b["jour"]),
            heure_debut=parse_time(b["heure_debut"]),
            heure_fin=parse_time(b["heure_fin"]),
            titre=b["titre"],
            description=b["description"],
            categorie=models.ActivityCategory(b["categorie"]),
        ))


def _run_generation(db: Session, planning: models.GeneratedPlanning, imperatives: list[dict]) -> None:
    """
    Choisit les sujets, rédige le projet dev, assemble et enregistre les blocs.
    Les soucis partiels sont signalés dans `planning.generation_warning`.
    """
    weekly_input = planning.weekly_input
    days = _days(weekly_input)
    preferences = json.loads(weekly_input.preferences or "[]")

    # Les sorties d'abord : le reste s'organise autour.
    # Les demandées, puis une idée de l'IA, puis au hasard dans la liste.
    count = weekly_input.nombre_sorties
    bounds = day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher)
    requested_ids = json.loads(weekly_input.sortie_ids or "[]")
    ideas_wanted = count > len(requested_ids)
    proposed, outing_warning = _propose_outings(db, days, imperatives, bounds) if ideas_wanted else ([], "")
    outings = select_outings(db, requested_ids, count - bool(proposed), days)
    if proposed:
        outings.insert(len(requested_ids), _idea_outing(proposed[0]))
    outing_blocks, unplaced = place_outings(days, imperatives, outings, preferences, bounds)
    occupied = imperatives + outing_blocks + _pause_slots(weekly_input)

    subjects = select_weekly_subjects(db, weekly_input)
    shares = json.loads(weekly_input.repartition) if weekly_input.repartition else None
    wants_project = not shares or shares["projet_dev"] > 0
    skills = subjects["projet_dev_skills"] if wants_project else []
    ideas, github_warning = _propose_projects(db, weekly_input, skills) if skills else ([], "")
    project = ideas[0] if ideas else None

    activities = {
        "jeu": [
            _limited(weekly_input, build_loisir_activity(m, weekly_input.notes_jeu or ""), "jeu", m)
            for m in subjects["jeux"]
        ],
        "film_serie": [
            _limited(weekly_input, build_loisir_activity(m, weekly_input.notes_film_serie or ""), "film_serie", m)
            for m in subjects["films_series"]
        ],
        "projet_dev": [_limited(weekly_input, _project_activity(project), "projet_dev")] if project else [],
    }
    blocks = outing_blocks + assemble_weekly_blocks(
        days, occupied, activities, shares=shares, preferences=preferences, bounds=bounds,
    )
    _add_blocks(db, planning, blocks)
    if project:
        _record_projects(planning, skills, ideas)
    # L'idée n'est "au planning" que si elle y a trouvé sa place.
    if proposed and any(o.source_id == proposed[0]["id"] for o in unplaced):
        _discard_open(planning.outing_ideas)
    else:
        _record_outings(planning, proposed)
    db.commit()
    db.refresh(planning)

    session_warning = ""
    if project:
        session_warning = _detail_sessions(planning, project["titre"], project["description"], project.get("url"))
        db.commit()
        db.refresh(planning)

    warnings = [w for w in (outing_warning, github_warning, session_warning) if w]
    if not blocks:
        warnings.append("Aucune activité n'a pu être placée cette semaine.")
    # 0 = l'utilisateur ne veut rien dans cette catégorie : pas d'avertissement.
    if weekly_input.nombre_jeux != 0 and not subjects["jeux"]:
        warnings.append("Aucun jeu disponible en base pour cette semaine.")
    if weekly_input.nombre_films_series != 0 and not subjects["films_series"]:
        warnings.append("Aucun film/série disponible en base pour cette semaine.")
    if wants_project and not skills:
        warnings.append("Aucun projet dev disponible en base pour cette semaine.")
    elif skills and not project:
        warnings.append("Génération IA du projet dev échouée (Ollama indisponible ou réponse invalide).")
    if count > len(outings):
        warnings.append("Pas assez de sorties à faire dans ta liste.")
    for activity in [*activities["jeu"], *activities["film_serie"]]:
        if activity["entier"] and any(maximum < activity["duree_minutes"] for _, maximum in activity.get("limites", ())):
            warnings.append(
                f"« {activity['titre']} » dure {activity['duree_minutes']} min, plus que ta limite par jour."
            )
    for outing in unplaced:
        warnings.append(f"Pas de créneau cette semaine pour la sortie « {outing.nom} ».")
    planning.generation_warning = " ".join(warnings) or None


# ---------------------------------------------------------------------------
# Points d'entrée
# ---------------------------------------------------------------------------
def generate_planning(db: Session, weekly_input: models.WeeklyInput) -> models.GeneratedPlanning:
    """
    Crée le planning complet. Si l'IA échoue, le planning est quand même créé
    (impératifs et loisirs), avec un avertissement.
    """
    planning = models.GeneratedPlanning(weekly_input_id=weekly_input.id, statut=models.PlanningStatus.BROUILLON)
    db.add(planning)
    db.commit()
    db.refresh(planning)

    imperatives = insert_deterministic_blocks(db, planning, weekly_input)
    _run_generation(db, planning, imperatives)
    return planning


def regenerate_llm_blocks(db: Session, planning: models.GeneratedPlanning) -> models.GeneratedPlanning:
    """Garde les impératifs, retire au sort les sujets et refait sorties, loisirs et projet dev."""
    for block in list(planning.blocks):
        if block.categorie in GENERATED_CATEGORIES:
            db.delete(block)
    db.commit()
    db.refresh(planning)

    _run_generation(db, planning, _occupied_by_blocks(planning.blocks))
    return planning


def regenerate_outings(db: Session, planning: models.GeneratedPlanning) -> models.GeneratedPlanning:
    """
    Propose trois autres sorties et met la première à la place de l'idée en
    cours. En cas d'échec, le planning reste tel quel.
    """
    weekly_input = planning.weekly_input
    days = _days(weekly_input)
    current = next((i for i in planning.outing_ideas if i.statut == models.ProjectStatus.PROPOSE.value), None)
    old_block = _idea_block(planning, current) if current else None
    kept = [b for b in planning.blocks if b is not old_block and b.categorie in (
        models.ActivityCategory.IMPERATIF_RECURRENT, models.ActivityCategory.IMPERATIF_EXCEPTIONNEL,
        models.ActivityCategory.SORTIE,
    )]
    other_days = {b.jour for b in kept if b.categorie == models.ActivityCategory.SORTIE}
    events, warning = _propose_outings(
        db, [d for d in days if d not in other_days] or days, _occupied_by_blocks(kept),
        day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher),
    )
    if not events:
        planning.generation_warning = warning
        return planning

    # Toutes au choix, puis la première est choisie comme le ferait un clic.
    previous = [i for i in planning.outing_ideas if i.statut == models.ProjectStatus.ALTERNATIVE.value]
    _discard_open(previous)
    _record_outings_as_choices(planning, events)
    db.commit()
    db.refresh(planning)
    first = next(i for i in planning.outing_ideas
                 if i.statut == models.ProjectStatus.ALTERNATIVE.value and i.source_id == events[0]["id"])
    choose_outing(db, planning, first.id)
    if current and current.statut != models.ProjectStatus.PROPOSE.value:
        current.statut = models.ProjectStatus.ECARTE.value
        db.commit()
    return planning


def regenerate_project(db: Session, planning: models.GeneratedPlanning) -> models.GeneratedPlanning:
    """
    Remplace uniquement l'idée de projet dev, sur les mêmes compétences et les
    mêmes créneaux. Jeux, films et impératifs ne bougent pas. Si l'IA échoue,
    le planning reste tel quel.
    """
    weekly_input = planning.weekly_input
    planning.generation_warning = None

    skills = []
    # Les compétences hors base ne sont connues que par la semaine elle-même.
    if planning.project_ideas and not json.loads(weekly_input.competences_libres or "[]"):
        previous_ids = json.loads(planning.project_ideas[-1].skill_ids or "[]")
        skills = db.query(models.SkillGoal).filter(models.SkillGoal.id.in_(previous_ids)).all()
    skills = skills or select_project_skills(db, weekly_input)
    if not skills:
        planning.generation_warning = "Aucun projet dev disponible en base pour cette semaine."
        return planning

    ideas, github_warning = _propose_projects(db, weekly_input, skills, autre_idee=True)
    project = ideas[0] if ideas else None
    if not project:
        planning.generation_warning = (
            "Pas de nouvelle idée de projet : Ollama est indisponible, ou n'a rien proposé "
            "d'assez différent. Réessaie."
        )
        return planning

    if _dev_blocks(planning):
        _rename_dev_blocks(planning, project["titre"], _described(project["description"], project.get("url")))
    else:
        # Aucun créneau dev (échec précédent) : on utilise le temps encore libre.
        days = _days(weekly_input)
        occupied = _occupied_by_blocks(planning.blocks) + _pause_slots(weekly_input)
        blocks = assemble_weekly_blocks(
            days, occupied, {"projet_dev": [_limited(weekly_input, _project_activity(project), "projet_dev")]},
            bounds=day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher),
        )
        if not blocks:
            planning.generation_warning = "Aucun créneau libre pour placer le projet dev."
            return planning
        _add_blocks(db, planning, blocks)

    _record_projects(planning, skills, ideas)
    db.commit()
    db.refresh(planning)
    session_warning = _detail_sessions(planning, project["titre"], project["description"], project.get("url"))
    db.commit()
    db.refresh(planning)
    planning.generation_warning = " ".join(filter(None, [github_warning, session_warning])) or None
    return planning
