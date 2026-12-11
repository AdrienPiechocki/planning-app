"""
Orchestration de la génération d'un planning.

Principe de conception :
- Les impératifs sont insérés de façon DÉTERMINISTE : ce sont des faits exacts
  (dates/heures) qu'on ne laisse pas une IA déplacer ou halluciner.
- Le choix des sujets de la semaine est un algorithme (`selection.py`).
- L'IA comprend le message de l'utilisateur (`briefing.py`) et rédige l'idée de
  projet dev (`ai.py`).
- La répartition sur les créneaux libres est un algorithme (`assembly.py`).
"""
import json
import logging
from datetime import date

from sqlalchemy.orm import Session

from app import models
from app.services import ai, interests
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


def _project_activity(project: dict) -> dict:
    return {**project, "categorie": "projet_dev", "duree_minutes": BLOCK_TARGET_MINUTES, "max_sessions": None}


def _propose_projects(
    db: Session, weekly_input: models.WeeklyInput, skills: list, autre_idee: bool = False,
) -> list[dict]:
    """
    Demande des idées à l'IA, en lui signalant les projets déjà proposés. Pour
    d'« autres idées », celle du message n'est plus imposée.
    """
    previous = (
        db.query(models.ProjectIdea.titre)
        .order_by(models.ProjectIdea.id.desc())
        .limit(HISTORY_SIZE)
        .all()
    )
    notes = "" if autre_idee else weekly_input.notes_projet_dev or ""
    return ai.generate_projects(
        skills, notes, [titre for (titre,) in previous], interests.get_list(db), exiger_nouveau=autre_idee,
    )


def _record_projects(planning: models.GeneratedPlanning, skills: list, ideas: list[dict]) -> None:
    """
    Enregistre les nouvelles idées : la première est mise au planning, les autres
    restent au choix. Les précédentes restées sans suite sont écartées.
    """
    open_statuses = (models.ProjectStatus.PROPOSE.value, models.ProjectStatus.ALTERNATIVE.value)
    for idea in planning.project_ideas:
        if idea.statut in open_statuses:
            idea.statut = models.ProjectStatus.ECARTE.value
    for index, idea in enumerate(ideas):
        planning.project_ideas.append(models.ProjectIdea(
            titre=idea["titre"],
            description=idea["description"],
            sujets=" + ".join(s.nom for s in skills),
            skill_ids=json.dumps([s.id for s in skills if s.id is not None]),
            statut=open_statuses[0 if index == 0 else 1],
        ))


def _dev_blocks(planning: models.GeneratedPlanning) -> list[models.PlanningBlock]:
    return sorted(
        (b for b in planning.blocks if b.categorie == models.ActivityCategory.PROJET_DEV),
        key=lambda b: (b.jour, b.heure_debut is not None, b.heure_debut),
    )


def _rename_dev_blocks(planning: models.GeneratedPlanning, title: str, description: str) -> None:
    for step, block in enumerate(_dev_blocks(planning), start=1):
        block.titre = title
        block.description = step_description(description, step)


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
    _rename_dev_blocks(planning, chosen.titre, chosen.description)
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
    outings = select_outings(db, json.loads(weekly_input.sortie_ids or "[]"), weekly_input.nombre_sorties, days)
    bounds = day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher)
    outing_blocks, unplaced = place_outings(days, imperatives, outings, preferences, bounds)
    occupied = imperatives + outing_blocks + _pause_slots(weekly_input)

    subjects = select_weekly_subjects(db, weekly_input)
    shares = json.loads(weekly_input.repartition) if weekly_input.repartition else None
    wants_project = not shares or shares["projet_dev"] > 0
    skills = subjects["projet_dev_skills"] if wants_project else []
    ideas = _propose_projects(db, weekly_input, skills) if skills else []
    project = ideas[0] if ideas else None

    activities = {
        "jeu": [build_loisir_activity(m, weekly_input.notes_jeu or "") for m in subjects["jeux"]],
        "film_serie": [build_loisir_activity(m, weekly_input.notes_film_serie or "") for m in subjects["films_series"]],
        "projet_dev": [_project_activity(project)] if project else [],
    }
    blocks = outing_blocks + assemble_weekly_blocks(
        days, occupied, activities, shares=shares, preferences=preferences, bounds=bounds,
    )
    _add_blocks(db, planning, blocks)
    if project:
        _record_projects(planning, skills, ideas)
    db.commit()
    db.refresh(planning)

    warnings = []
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
    if weekly_input.nombre_sorties > len(outings):
        warnings.append("Pas assez de sorties à faire dans ta liste.")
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

    ideas = _propose_projects(db, weekly_input, skills, autre_idee=True)
    project = ideas[0] if ideas else None
    if not project:
        planning.generation_warning = (
            "Pas de nouvelle idée de projet : Ollama est indisponible, ou n'a rien proposé "
            "d'assez différent. Réessaie."
        )
        return planning

    if _dev_blocks(planning):
        _rename_dev_blocks(planning, project["titre"], project["description"])
    else:
        # Aucun créneau dev (échec précédent) : on utilise le temps encore libre.
        days = _days(weekly_input)
        occupied = _occupied_by_blocks(planning.blocks) + _pause_slots(weekly_input)
        blocks = assemble_weekly_blocks(
            days, occupied, {"projet_dev": [_project_activity(project)]},
            bounds=day_bounds(weekly_input.heure_lever, weekly_input.heure_coucher),
        )
        if not blocks:
            planning.generation_warning = "Aucun créneau libre pour placer le projet dev."
            return planning
        _add_blocks(db, planning, blocks)

    _record_projects(planning, skills, ideas)
    db.commit()
    db.refresh(planning)
    return planning
