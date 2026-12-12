"""
Idées de sorties : l'IA en choisit trois dans l'agenda « Que faire à Paris »,
d'après les centres d'intérêt. Elle ne désigne que des événements réels de la
semaine : le lieu, les dates et les horaires viennent de l'agenda, jamais d'elle.
"""
import json
import logging
import random
from datetime import date, time as time_cls

from app import models
from app.services import ai, paris_events
from app.services.outings import place_outings

logger = logging.getLogger(__name__)

# Au-delà, un petit modèle se perd et la réponse tarde.
CANDIDATES = 30
SUMMARY_LENGTH = 160
# Trajet compris, comme la durée par défaut d'une sortie saisie à la main.
DURATION_MINUTES = 180

SCHEMA = {
    "type": "object",
    "properties": {"sorties": {
        "type": "array", "minItems": ai.IDEAS, "maxItems": ai.IDEAS,
        "items": {
            "type": "object",
            "properties": {"numero": {"type": "integer"}, "pourquoi": {"type": "string"}},
            "required": ["numero", "pourquoi"],
        },
    }},
    "required": ["sorties"],
}

SYSTEM_PROMPT = """Tu proposes TROIS sorties à l'utilisateur, choisies dans la liste numérotée \
d'événements qu'il te donne, et nettement différentes les unes des autres.

Choisis celles qui rejoignent le mieux ses centres d'intérêt ; à défaut de lien, les plus originales. \
Évite les ateliers et spectacles pour enfants.

Réponds avec un objet JSON {"sorties": [...]} contenant trois objets avec :
- "numero" : le numéro de l'événement dans la liste.
- "pourquoi" : une phrase en français, en tutoyant l'utilisateur, qui dit ce qu'il y verra et pourquoi \
ça peut lui plaire. N'invente rien qui ne soit pas dans la description, et ne force pas un lien avec ses \
centres d'intérêt quand il n'y en a pas.
"""


def candidates(
    days: list[date], occupied: list[dict], excluded_ids: set[str],
    bounds: tuple[time_cls, time_cls] | None = None,
) -> list[dict]:
    """
    Des événements de la semaine, de toutes les catégories, qui trouvent un
    créneau. Lève `paris_events.AgendaError`.
    """
    found: dict[str, dict] = {}
    for category in paris_events.CATEGORIES:
        for event in paris_events.search(days[0], category=category)["events"]:
            if event["id"] not in excluded_ids:
                found[event["id"]] = event
    events = random.sample(list(found.values()), len(found))
    fitting = (e for e in events if place_outings(days, occupied, [to_outing(e)], [], bounds)[0])
    return [event for event, _ in zip(fitting, range(CANDIDATES))]


def to_outing(event: dict) -> models.Outing:
    """La sortie correspondant à un événement de l'agenda (non enregistrée)."""
    return models.Outing(
        source_id=event["id"], nom=event["nom"], type=event["type"],
        departement=event["departement"], lieu=event["lieu"], url=event["url"],
        date_debut=event["date_debut"], date_fin=event["date_fin"], horaires=event["horaires"],
        duree_minutes=DURATION_MINUTES,
        notes=paris_events.UNKNOWN_HOURS if paris_events.unknown_hours(event) else "",
    )


def dump(event: dict) -> str:
    return json.dumps(event, ensure_ascii=False, default=date.isoformat)


def load(raw: str) -> dict:
    event = json.loads(raw)
    for key in ("date_debut", "date_fin"):
        event[key] = date.fromisoformat(event[key]) if event[key] else None
    return event


def build_prompt(events: list[dict], interets: list[str]) -> str:
    lines = []
    if interets:
        lines.append("Centres d'intérêt de l'utilisateur :")
        lines.extend(f"- {i}" for i in random.sample(interets, len(interets)))
    lines.append("Événements de la semaine :")
    for number, event in enumerate(events, start=1):
        details = [event["nom"], ", ".join(event["tags"]), event["lieu"], event["resume"][:SUMMARY_LENGTH]]
        lines.append(f"{number}. " + " — ".join(filter(None, details)))
    lines.append("Propose trois sorties de cette liste.")
    return "\n".join(lines)


def choose(events: list[dict], interets: list[str]) -> list[dict]:
    """
    Jusqu'à trois événements choisis par l'IA, avec leur "pourquoi" ; liste vide
    si Ollama échoue ou ne désigne rien de la liste.
    """
    if not events:
        return []
    try:
        with ai.writing():
            raw = ai.call_ollama(SYSTEM_PROMPT, build_prompt(events, interets), SCHEMA)
        picks = json.loads(raw)["sorties"]
    except (ai.OllamaError, json.JSONDecodeError, KeyError, TypeError) as exc:
        logger.warning("Choix des sorties échoué: %s", exc)
        return []
    chosen: dict[str, dict] = {}
    for pick in picks if isinstance(picks, list) else []:
        number = pick.get("numero") if isinstance(pick, dict) else None
        if isinstance(number, int) and 0 < number <= len(events):
            event = events[number - 1]
            chosen.setdefault(event["id"], {**event, "pourquoi": str(pick.get("pourquoi") or "").strip()})
    return list(chosen.values())[:ai.IDEAS]
