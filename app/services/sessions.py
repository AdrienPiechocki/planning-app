"""
Le déroulé d'un projet sur ses séances de la semaine, rédigé par l'IA en une
seule fois pour que chaque séance reparte de la précédente.
"""
import json
import logging

from app.services import ai, github

logger = logging.getLogger(__name__)

ATTEMPTS = 2

SYSTEM_PROMPT = """Tu découpes un projet de développement en séances de travail qui s'enchaînent.

Tu reçois le projet et la durée de chaque séance, dans l'ordre. Écris une étape par séance :
- chaque étape reprend ce que la précédente a produit et prépare la suivante ;
- la première met en place le minimum qui tourne, la dernière finit, vérifie et livre ce qui est utile ;
- pour un projet existant, pars du code en place (la première séance le lit et repère où intervenir) ;
- la quantité de travail suit la durée de la séance.

Réponds avec un objet JSON {"etapes": [...]}, avec exactement une entrée par séance :
- "objectif" : quelques mots, ce que la séance doit produire.
- "details" : deux phrases courtes au plus, 35 mots en tout : quoi faire, et à quoi on voit que c'est fini.
Écris en français, à l'impératif et au tutoiement (« Crée…, puis vérifie… »), jamais « je ». N'écris ni \
numéro de séance, ni formule vague comme « continuer le développement ».
"""


def schema(count: int) -> dict:
    step = {
        "type": "object",
        "properties": {"objectif": {"type": "string"}, "details": {"type": "string"}},
        "required": ["objectif", "details"],
    }
    return {
        "type": "object",
        "properties": {"etapes": {"type": "array", "items": step, "minItems": count, "maxItems": count}},
        "required": ["etapes"],
    }


def build_prompt(title: str, description: str, url: str | None, durations: list[int]) -> str:
    lines = [f"Projet : {title}", f"Ce qu'il faut réaliser : {description}"]
    if url and url.startswith("https://github.com/"):
        repo = github.details({"chemin": url.removeprefix("https://github.com/")})
        lines.append("Projet existant. Fichiers à la racine : " + ", ".join(repo["fichiers"]))
        lines.append("README :")
        lines.append(repo["readme"] or "(aucun)")
    lines.append("Séances :")
    lines.extend(f"{n}. {minutes} minutes" for n, minutes in enumerate(durations, start=1))
    return "\n".join(lines)


def plan(title: str, description: str, url: str | None, durations: list[int]) -> list[str]:
    """Le texte de chaque séance ; liste vide si Ollama n'en donne pas assez."""
    prompt = build_prompt(title, description, url, durations)
    for _attempt in range(ATTEMPTS):
        try:
            with ai.writing():
                raw = ai.call_ollama(SYSTEM_PROMPT, prompt, schema(len(durations)))
            steps = [
                (" ".join(str(s["objectif"]).split()), " ".join(str(s["details"]).split())) for s in json.loads(raw)["etapes"]
            ]
        except (ai.OllamaError, json.JSONDecodeError, KeyError, TypeError) as exc:
            logger.warning("Découpage en séances échoué: %s", exc)
            continue
        if len(steps) >= len(durations) and all(goal and details for goal, details in steps):
            return [f"{goal.rstrip('.')}. {details}" for goal, details in steps[:len(durations)]]
    return []
