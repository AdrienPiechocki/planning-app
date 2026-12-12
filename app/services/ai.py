"""
Appels à Ollama, et rédaction de l'idée de projet dev.

Deux modèles sont possibles : `OLLAMA_MODEL` lit (message, CV), et
`OLLAMA_WRITER_MODEL`, s'il est défini, rédige (voir `writing`).

La réponse est contrainte par un schéma JSON (« structured outputs »), Ollama
garantit donc sa forme.
"""
import json
import logging
import random
from contextlib import contextmanager
from contextvars import ContextVar

import httpx

from app import models
from app.config import settings
from app.services.title_match import plain

logger = logging.getLogger(__name__)

IDEAS = 3  # nombre d'idées de projet proposées au choix

_IDEA = {
    "type": "object",
    "properties": {
        "titre": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["titre", "description"],
}
PROJECT_SCHEMA = {
    "type": "object",
    "properties": {"idees": {"type": "array", "items": _IDEA, "minItems": IDEAS, "maxItems": IDEAS}},
    "required": ["idees"],
}

DEV_SYSTEM_PROMPT = """Tu proposes TROIS idées de projet de développement, nettement différentes les \
unes des autres, avec le(s) sujet(s) technique(s) indiqués par l'utilisateur. \
Si plusieurs sujets sont donnés, chaque idée les combine.

Chaque idée doit être un outil que l'utilisateur aurait vraiment envie d'utiliser, en lien avec ses \
centres d'intérêt, et qui résout un problème précis. Évite les exercices d'école : liste de tâches, \
flashcards, calculatrice, application météo, carnet ou gestionnaire où l'on saisit des fiches à la main.

Si le message utilisateur contient une idée précise, les trois propositions DOIVENT réaliser cette idée, \
chacune d'une manière différente.

Adapte l'ampleur au niveau :
- Débutant : une première version réalisable en quelques séances, mais déjà utile
- Intermédiaire : un projet complet qui approfondit le sujet
- Avancé : un projet complexe qui met les compétences au défi

Réponds avec un objet JSON {"idees": [...]} contenant trois objets avec :
- "titre" : nom court du projet.
- "description" : 2 à 3 phrases concrètes : ce que fait l'outil et à quoi il te sert.
Écris en français, en tutoyant l'utilisateur.
"""

ATTEMPTS = 3
# Les mots qu'on retrouve dans n'importe quel titre : ils ne rendent pas deux idées semblables.
COMMON_WORDS = set("""
    application appli assistant gestionnaire gestion generateur systeme outil interface client
    serveur projet plateforme service module tableau bord suivi analyse analyseur
    intelligent intelligente personnalise personnalisee personnalises personnalisees simple local locale
    avec pour dans base basee utilisant ligne commande
""".split())


def single_idea_schema() -> dict:
    ideas = {**PROJECT_SCHEMA["properties"]["idees"], "minItems": 1, "maxItems": 1}
    return {**PROJECT_SCHEMA, "properties": {"idees": ideas}}


class OllamaError(Exception):
    """Levée quand Ollama est injoignable ou renvoie une réponse inexploitable."""


_writing: ContextVar[bool] = ContextVar("writing", default=False)


@contextmanager
def writing():
    """Les appels faits dans ce bloc utilisent le modèle de rédaction."""
    token = _writing.set(True)
    try:
        yield
    finally:
        _writing.reset(token)


def current_model() -> str:
    return (_writing.get() and settings.ollama_writer_model) or settings.ollama_model


def build_dev_prompt(
    skills: list["models.SkillGoal"], notes_libres: str = "", deja_proposes: list[str] = (),
    interets: list[str] = (),
) -> str:
    lines = []
    if len(skills) == 1:
        s = skills[0]
        lines.append(f"Thème/sujet de projet dev imposé: {s.nom}")
        lines.append(f"Niveau de compétence sur ce sujet: {s.niveau_actuel or 'non précisé'}")
    else:
        lines.append("Sujets de projet dev imposés (à combiner en UNE seule idée):")
        for s in skills:
            lines.append(f"- {s.nom} (niveau: {s.niveau_actuel or 'non précisé'})")
    if notes_libres.strip():
        lines.append(
            f"Idée précise donnée par l'utilisateur pour cette semaine, à respecter en priorité "
            f"si elle est cohérente avec le(s) thème(s) ci-dessus: {notes_libres.strip()}"
        )
    if deja_proposes:
        lines.append("Projets déjà proposés, à ne pas reproposer (même sous un autre nom) :")
        lines.extend(f"- {titre}" for titre in deja_proposes)
    if interets:
        lines.append("Centres d'intérêt de l'utilisateur :")
        # Mélangés, pour que ce ne soit pas toujours le premier qui inspire.
        lines.extend(f"- {i}" for i in random.sample(list(interets), len(interets)))
    lines.append("Propose trois idées de projet concrètes, chacune liée à un centre d'intérêt différent."
                 if interets else "Propose trois idées de projet concrètes.")
    return "\n".join(lines)


def call_ollama(system_prompt: str, user_prompt: str, schema: dict = PROJECT_SCHEMA) -> str:
    """Appelle l'API chat d'Ollama avec une sortie contrainte, retourne le contenu brut."""
    url = f"{settings.ollama_base_url}/api/chat"
    payload = {
        "model": current_model(),
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "format": schema,
        "stream": False,
        # Certains modèles "réfléchissent" par défaut, ce qui consommerait num_predict avant le JSON.
        "think": False,
        "options": {
            "temperature": 0.7,
            "num_predict": 2048,
            "num_ctx": 8192,  # le message est accompagné du contenu de la bibliothèque
        },
    }
    try:
        response = httpx.post(url, json=payload, timeout=settings.ollama_timeout_seconds)
        response.raise_for_status()
    except httpx.TimeoutException as exc:
        raise OllamaError(f"Ollama n'a pas répondu en {settings.ollama_timeout_seconds} s.") from exc
    except httpx.HTTPStatusError as exc:
        raise OllamaError(f"Ollama a répondu une erreur HTTP {exc.response.status_code}: {exc.response.text}") from exc
    except httpx.HTTPError as exc:
        raise OllamaError(
            f"Impossible de joindre Ollama sur {settings.ollama_base_url}. "
            "Vérifie qu'Ollama tourne bien (`ollama serve`) et que l'URL est correcte."
        ) from exc

    data = response.json()
    content = data.get("message", {}).get("content", "")
    if not content:
        raise OllamaError(f"Réponse Ollama vide ou inattendue: {data}")
    return content


def parse_project(raw_content: str) -> dict:
    """Valide la réponse d'Ollama et retourne {"titre", "description"}."""
    try:
        parsed = json.loads(raw_content)
    except json.JSONDecodeError as exc:
        raise OllamaError(f"Réponse d'Ollama non-JSON ou tronquée: {raw_content[:500]}") from exc
    if not isinstance(parsed, dict) or not str(parsed.get("titre") or "").strip():
        raise OllamaError(f"Réponse Ollama incomplète (titre manquant): {parsed}")
    return {
        "titre": str(parsed["titre"]).strip()[:300],
        "description": str(parsed.get("description") or "").strip(),
    }


def parse_projects(raw_content: str) -> list[dict]:
    """Les idées exploitables de la réponse d'Ollama."""
    try:
        ideas = json.loads(raw_content)["idees"]
    except (json.JSONDecodeError, KeyError, TypeError):
        return [parse_project(raw_content)]  # une seule idée, ou une réponse à signaler
    found = [parse_project(json.dumps(i)) for i in ideas if isinstance(i, dict) and str(i.get("titre") or "").strip()]
    if not found:
        raise OllamaError(f"Réponse Ollama sans idée de projet: {raw_content[:500]}")
    return found[:IDEAS]


def is_similar(title: str, previous: list[str], ignored: str = "") -> bool:
    """Le titre reprend-il un mot marquant d'un titre déjà proposé ?"""
    def keywords(text):
        # Sans la marque du pluriel, pour que "cadeau" et "cadeaux" se rejoignent.
        return {w.rstrip("sx") for w in plain(text).split() if len(w) >= 4 and w not in COMMON_WORDS}

    found = keywords(title) - keywords(ignored)
    return any(found & keywords(other) for other in previous)


def generate_projects(
    skills: list["models.SkillGoal"], notes_libres: str = "", deja_proposes: list[str] = (),
    interets: list[str] = (), exiger_nouveau: bool = False,
) -> list[dict]:
    """
    Retourne jusqu'à trois idées de projet, ou une liste vide si Ollama échoue :
    on ne fait pas planter la génération de la semaine pour autant.

    Sans idée imposée par l'utilisateur, les propositions proches d'une
    précédente sont écartées, et redemandées s'il n'en reste aucune. Après
    plusieurs essais, liste vide avec `exiger_nouveau`, sinon les dernières.
    """
    imposed = bool(notes_libres.strip())
    # Les technos et les centres d'intérêt reviennent forcément d'une idée à l'autre.
    expected = " ".join([*(s.nom for s in skills), *interets])
    ideas: list[dict] = []
    for _attempt in range(ATTEMPTS):
        prompt = build_dev_prompt(skills, notes_libres, deja_proposes, () if imposed else interets)
        try:
            with writing():
                ideas = parse_projects(call_ollama(DEV_SYSTEM_PROMPT, prompt))
        except OllamaError as exc:
            logger.warning("Génération du projet dev échouée: %s", exc)
            return []
        if imposed:
            return ideas
        new: list[dict] = []
        for idea in ideas:
            if not is_similar(idea["titre"], [*deja_proposes, *(i["titre"] for i in new)], expected):
                new.append(idea)
        if new:
            return new
        logger.info("Idées trop proches des précédentes, nouvel essai")
    return [] if exiger_nouveau else ideas
