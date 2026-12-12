"""Réécrit une idée de projet d'après la remarque de l'utilisateur."""
import logging

from app import models
from app.services import ai, github

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """L'utilisateur réagit à une idée de projet de développement que tu lui as proposée. \
Réécris cette idée en tenant compte de sa remarque : sa remarque l'emporte, et ce qu'elle ne remet pas en \
cause est conservé.

Réponds avec un objet JSON {"idees": [...]} contenant un seul objet avec :
- "titre" : nom court du projet ; garde l'actuel s'il convient encore.
- "description" : 2 à 4 phrases concrètes décrivant le projet tel qu'il est maintenant, avec les précisions \
données par l'utilisateur. Décris le projet, pas ce que tu as changé.
Écris en français, en tutoyant l'utilisateur.
"""


def build_prompt(idea: "models.ProjectIdea", title: str, remark: str) -> str:
    lines = [f"Idée actuelle : {title}", idea.description]
    if idea.url:
        repo = github.details({"chemin": idea.url.removeprefix("https://github.com/")})
        lines.append("C'est une amélioration d'un projet existant. README :")
        lines.append(repo["readme"] or "(aucun)")
    elif idea.sujets:
        lines.append(f"Sujet(s) technique(s) : {idea.sujets}")
    lines.append(f"Remarque de l'utilisateur : {remark}")
    return "\n".join(lines)


def refine(idea: "models.ProjectIdea", remark: str) -> dict | None:
    """{"titre", "description"} de l'idée retravaillée, ou None si Ollama échoue."""
    # Une amélioration garde le nom du dépôt en tête de son titre.
    repo_name, separator, title = idea.titre.partition(" : ")
    prefix = repo_name + separator if idea.url and separator else ""
    if not prefix:
        title = idea.titre
    try:
        with ai.writing():
            raw = ai.call_ollama(SYSTEM_PROMPT, build_prompt(idea, title, remark), ai.single_idea_schema())
        refined = ai.parse_projects(raw)[0]
    except ai.OllamaError as exc:
        logger.warning("Affinage de l'idée échoué: %s", exc)
        return None
    refined["titre"] = f"{prefix}{refined['titre'].removeprefix(prefix)}"[:300]
    return refined
