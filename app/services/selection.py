"""
Sélection déterministe (sans IA) des sujets de la semaine : jeux, films/séries
et compétence(s) du projet dev.
"""
import json
import random

from sqlalchemy.orm import Session

from app import models


def _pick_prioritized(items: list["models.MediaItem"], n: int) -> list["models.MediaItem"]:
    """
    Sélectionne jusqu'à `n` éléments dans `items`, en priorisant les "en_cours"
    (ils sortent en premier, mélangés aléatoirement entre eux), puis complète
    avec des "à_faire" (mélangés aléatoirement) si `n` n'est pas atteint.
    """
    if n <= 0 or not items:
        return []
    en_cours = [m for m in items if m.statut == models.MediaStatus.EN_COURS]
    autres = [m for m in items if m.statut != models.MediaStatus.EN_COURS]
    random.shuffle(en_cours)
    random.shuffle(autres)
    return (en_cours + autres)[:n]


def _pick_random(items: list["models.MediaItem"], n: int) -> list["models.MediaItem"]:
    """Sélectionne jusqu'à `n` éléments au hasard dans `items`, sans priorité."""
    if n <= 0 or not items:
        return []
    return random.sample(items, min(n, len(items)))


def _select_media_subjects(
    db: Session, media_types: list["models.MediaType"], mode: str, nombre: int, candidate_ids: list[int],
) -> list["models.MediaItem"]:
    """
    Sélectionne les MediaItem d'un type donné (jeu, ou film/série) pour la
    semaine, selon l'un des deux algorithmes déterministes :
    - "priorise" : dans toute la bibliothèque (hors "terminé"), en priorisant
      les éléments "en_cours" sur les "à_faire".
    - "aleatoire" : tirage sans priorité, uniquement parmi les IDs cochés par
      l'utilisateur (`candidate_ids`). Si l'utilisateur n'a rien coché, replie
      sur toute la bibliothèque (hors "terminé") pour ne pas bloquer la
      génération.
    """
    if mode == "aleatoire" and candidate_ids:
        pool = db.query(models.MediaItem).filter(models.MediaItem.id.in_(candidate_ids)).all()
        return _pick_random(pool, nombre)

    pool = (
        db.query(models.MediaItem)
        .filter(
            models.MediaItem.type.in_(media_types),
            models.MediaItem.statut != models.MediaStatus.TERMINE,
        )
        .all()
    )
    if mode == "aleatoire":
        return _pick_random(pool, nombre)
    return _pick_prioritized(pool, nombre)


def select_project_skills(db: Session, weekly_input: models.WeeklyInput) -> list["models.SkillGoal"]:
    """
    "manuel" : la sélection de l'utilisateur, telle quelle (1 ou plusieurs sujets),
    y compris les compétences nommées dans son message sans être enregistrées.
    "aleatoire" : un seul sujet au hasard, en priorité parmi les envies d'apprentissage.
    """
    projet_dev_ids = json.loads(weekly_input.projet_dev_skill_ids or "[]")
    # Objets temporaires, jamais ajoutés à la base
    unsaved = [
        models.SkillGoal(nom=name, niveau_actuel="débutant")
        for name in json.loads(weekly_input.competences_libres or "[]")
    ]
    if weekly_input.dev_mode == "manuel" and (projet_dev_ids or unsaved):
        return db.query(models.SkillGoal).filter(models.SkillGoal.id.in_(projet_dev_ids)).all() + unsaved
    skill_goals = db.query(models.SkillGoal).all()
    envies = [s for s in skill_goals if s.est_envie_apprentissage]
    pool = envies or skill_goals
    return [random.choice(pool)] if pool else []


def select_weekly_subjects(db: Session, weekly_input: models.WeeklyInput) -> dict:
    """
    Détermine les sujets de la semaine : jusqu'à `nombre_jeux` jeux, jusqu'à
    `nombre_films_series` films/séries, et un ou plusieurs sujets de projet dev
    (combinés en une seule idée de projet par l'IA).

    Aucune IA n'intervient dans cette sélection : c'est un algorithme
    déterministe en Python, avec deux stratégies au choix par catégorie (cf.
    `_select_media_subjects` pour jeu/film-série, et ci-dessous pour le dev).
    """
    jeu_ids = json.loads(weekly_input.loisir_jeu_media_ids or "[]")
    jeux = _select_media_subjects(
        db, [models.MediaType.JEU_VIDEO], weekly_input.jeu_mode or "priorise",
        weekly_input.nombre_jeux if weekly_input.nombre_jeux is not None else 1, jeu_ids,
    )

    film_serie_ids = json.loads(weekly_input.loisir_film_serie_media_ids or "[]")
    films_series = _select_media_subjects(
        db, [models.MediaType.FILM, models.MediaType.SERIE], weekly_input.film_serie_mode or "priorise",
        weekly_input.nombre_films_series if weekly_input.nombre_films_series is not None else 1, film_serie_ids,
    )

    return {
        "jeux": jeux,
        "films_series": films_series,
        "projet_dev_skills": select_project_skills(db, weekly_input),
    }
