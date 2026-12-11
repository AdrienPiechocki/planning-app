"""
Appels à Ollama, et rédaction de l'idée de projet dev.

La réponse est contrainte par un schéma JSON (« structured outputs »), Ollama
garantit donc sa forme.
"""
import json
import logging
import random

import httpx

from app import models
from app.config import settings
from app.services.title_match import plain

logger = logging.getLogger(__name__)

PROJECT_SCHEMA = {
    "type": "object",
    "properties": {
        "titre": {"type": "string"},
        "description": {"type": "string"},
    },
    "required": ["titre", "description"],
}

DEV_SYSTEM_PROMPT = """Tu proposes UNE idée de projet de développement original et concret, \
adaptée au(x) sujet(s) et niveau(x) indiqués par l'utilisateur. \
Si plusieurs sujets sont donnés, propose UNE SEULE idée de projet qui les combine ou \
les articule ensemble, plutôt qu'une idée par sujet.

Si le message utilisateur contient une idée précise donnée par l'utilisateur, tu DOIS reprendre \
cette idée telle quelle (reformulée en titre/description), et NE PAS proposer autre chose à la place. \
Ne propose une idée de ton cru que si aucune idée précise n'est donnée.

Voici comment tu dois considérer les différents niveaux :
- Débutant : propose un projet simple pour apprendre la techno du sujet
- Intermédiaire : propose un projet complet permettant d'approfondir les connaissances sur le sujet
- Avancé : propose un projet complexe qui met au défi les compétences sur le sujet

Réponds avec un objet JSON contenant :
- "titre" : nom court du projet (ex: "Rust - petit client TUI").
- "description" : 2 à 3 phrases décrivant concrètement le projet.

Ne donne jamais de description de projet trop générique. Sois précis.
Exemple pour du Rust, niveau débutant :
{"titre": "Rust - petit client TUI", "description": "Développer une application avec une interface dans le terminal en Rust pour consulter la météo avec l'API Open-Meteo."}
"""


# Un petit modèle retombe toujours sur les mêmes idées : on lui impose un univers.
DOMAINS = [
    "la musique", "la cuisine", "le sport", "les jeux de société", "la photo", "l'astronomie",
    "le jardinage", "la lecture", "les transports", "la météo", "le budget personnel",
    "la domotique", "la cartographie", "l'apprentissage des langues", "le dessin",
    "la sauvegarde de fichiers", "la surveillance d'un serveur", "la randonnée",
    "les films et séries", "les jeux vidéo rétro",
]
ATTEMPTS = 3
# Les mots qu'on retrouve dans n'importe quel titre : ils ne rendent pas deux idées semblables.
COMMON_WORDS = set("""
    application appli assistant gestionnaire gestion generateur systeme outil interface client
    serveur projet plateforme service module tableau bord suivi analyse analyseur
    intelligent intelligente personnalise personnalisee personnalises personnalisees simple local locale
    avec pour dans base basee utilisant ligne commande
""".split())


class OllamaError(Exception):
    """Levée quand Ollama est injoignable ou renvoie une réponse inexploitable."""


def build_dev_prompt(
    skills: list["models.SkillGoal"], notes_libres: str = "", deja_proposes: list[str] = (), domaine: str = "",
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
    if domaine:
        lines.append(f"Le projet doit porter sur ce thème : {domaine}.")
    lines.append("Propose une idée de projet concret et réalisable à ce niveau.")
    return "\n".join(lines)


def call_ollama(system_prompt: str, user_prompt: str, schema: dict = PROJECT_SCHEMA) -> str:
    """Appelle l'API chat d'Ollama avec une sortie contrainte, retourne le contenu brut."""
    url = f"{settings.ollama_base_url}/api/chat"
    payload = {
        "model": settings.ollama_model,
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


def is_similar(title: str, previous: list[str], ignored: str = "") -> bool:
    """Le titre reprend-il un mot marquant d'un titre déjà proposé ?"""
    def keywords(text):
        # Sans la marque du pluriel, pour que "cadeau" et "cadeaux" se rejoignent.
        return {w.rstrip("sx") for w in plain(text).split() if len(w) >= 4 and w not in COMMON_WORDS}

    found = keywords(title) - keywords(ignored)
    return any(found & keywords(other) for other in previous)


def generate_project(
    skills: list["models.SkillGoal"], notes_libres: str = "", deja_proposes: list[str] = (),
    exiger_nouveau: bool = False,
) -> dict | None:
    """
    Retourne une idée de projet, ou None si Ollama échoue : on ne fait pas
    planter la génération de la semaine pour autant.

    Sans idée imposée par l'utilisateur, une proposition proche d'une précédente
    est refusée et redemandée sur un autre thème. Si aucune n'est assez
    différente, retourne None avec `exiger_nouveau`, la dernière sinon.
    """
    imposed = bool(notes_libres.strip())
    names = " ".join(s.nom for s in skills)
    project = None
    for domaine in random.sample(DOMAINS, ATTEMPTS):
        prompt = build_dev_prompt(skills, notes_libres, deja_proposes, "" if imposed else domaine)
        try:
            project = parse_project(call_ollama(DEV_SYSTEM_PROMPT, prompt))
        except OllamaError as exc:
            logger.warning("Génération du projet dev échouée: %s", exc)
            return None
        if imposed or not is_similar(project["titre"], deja_proposes, names):
            return project
        logger.info("Idée trop proche d'une précédente, nouvel essai: %s", project["titre"])
    return None if exiger_nouveau else project
