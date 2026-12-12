"""Idées d'amélioration de tes dépôts GitHub, rédigées par l'IA."""
import json
import logging
import random

from app import models
from app.services import ai, github
from app.services.title_match import plain

logger = logging.getLogger(__name__)

REPOS = 2  # nombre de dépôts améliorés parmi les idées proposées
RECENT = 15  # le tirage se fait parmi les dépôts modifiés le plus récemment

SYSTEM_PROMPT = """Tu proposes des améliorations d'un projet de développement que l'utilisateur a déjà. \
Tu reçois sa description, son README, ses fichiers et ses issues ouvertes.

Chaque amélioration est une fonctionnalité ou un travail précis, faisable en quelques séances, qui n'existe \
pas encore d'après le README. Une issue ouverte est une bonne source. Reste dans les technologies du projet, \
et n'utilise le sujet à travailler que s'il y a vraiment sa place. Évite les généralités : « améliorer \
l'interface », « ajouter des tests », « compléter la documentation ».

Réponds avec un objet JSON {"idees": [...]} dont chaque objet contient :
- "titre" : nom court de l'amélioration, sans le nom du projet.
- "description" : 2 à 3 phrases concrètes : ce qu'il faut ajouter et ce que ça t'apporte.
Écris en français, en tutoyant l'utilisateur.
"""


def schema(count: int) -> dict:
    ideas = {**ai.PROJECT_SCHEMA["properties"]["idees"], "minItems": count, "maxItems": count}
    return {**ai.PROJECT_SCHEMA, "properties": {"idees": ideas}}


def named_repos(repos: list[dict], text: str) -> list[dict]:
    """Les dépôts cités par leur nom dans le texte."""
    said = f" {plain(text)} "
    return [r for r in repos if len(plain(r["nom"])) >= 4 and f" {plain(r['nom'])} " in said]


def pick_repos(repos: list[dict], skills: list["models.SkillGoal"]) -> list[dict]:
    """Au hasard parmi les récents, ceux dans un langage à travailler d'abord."""
    recent = random.sample(repos[:RECENT], len(repos[:RECENT]))
    wanted = {s.nom.casefold() for s in skills}
    recent.sort(key=lambda r: r["langage"].casefold() not in wanted)
    return recent[:REPOS]


def build_prompt(
    repo: dict, skills: list["models.SkillGoal"], demande: str, deja_proposes: list[str], count: int,
) -> str:
    lines = [f"Projet : {repo['nom']}", f"Description : {repo['description'] or 'aucune'}",
             f"Langage principal : {repo['langage'] or 'non précisé'}",
             "Fichiers à la racine : " + ", ".join(repo["fichiers"])]
    if repo["issues"]:
        lines.append("Issues ouvertes :")
        lines.extend(f"- {title}" for title in repo["issues"])
    lines.append("README :")
    lines.append(repo["readme"] or "(aucun)")
    if skills:
        lines.append("Sujet(s) à travailler cette semaine : " + ", ".join(s.nom for s in skills))
    if demande.strip():
        lines.append(f"Demande de l'utilisateur, à respecter en priorité : {demande.strip()}")
    if deja_proposes:
        lines.append("Améliorations déjà proposées, à ne pas reproposer :")
        lines.extend(f"- {title}" for title in deja_proposes)
    lines.append(f"Propose {count} amélioration(s) de ce projet.")
    return "\n".join(lines)


def improve(
    repo: dict, skills: list["models.SkillGoal"], demande: str, history: list[str], count: int,
) -> list[dict]:
    """
    Jusqu'à `count` améliorations du dépôt, nouvelles par rapport à l'historique
    (sauf demande précise) ; liste vide si Ollama échoue.
    """
    prefix = f"{repo['nom']} : "
    previous = [title.removeprefix(prefix) for title in history if title.startswith(prefix)]
    prompt = build_prompt(github.details(repo), skills, demande, previous, count)
    for _attempt in range(ai.ATTEMPTS):
        try:
            with ai.writing():
                ideas = ai.parse_projects(ai.call_ollama(SYSTEM_PROMPT, prompt, schema(count)))
        except ai.OllamaError as exc:
            logger.warning("Amélioration de %s échouée: %s", repo["nom"], exc)
            return []
        new: list[dict] = []
        for idea in ideas[:count]:
            title = idea["titre"].removeprefix(prefix)
            if demande.strip() or not ai.is_similar(title, [*previous, *(i["sujet"] for i in new)], repo["nom"]):
                new.append({**idea, "sujet": title, "titre": f"{prefix}{title}"[:300], "url": repo["url"]})
        if new:
            return new
    return []
