"""
Agenda open data « Que faire à Paris ? » (Ville de Paris).

https://opendata.paris.fr/explore/dataset/que-faire-a-paris-/
Aucune clé n'est nécessaire, et rien de personnel n'est envoyé : seulement les
dates et les filtres de recherche.
"""
import re
from datetime import date, datetime, timedelta

import httpx

from app import models

API_URL = "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/que-faire-a-paris-/records"
FIELDS = (
    "id,title,lead_text,url,date_start,date_end,occurrences,address_name,address_city,"
    "address_zipcode,qfap_tags,price_type,price_detail"
)
PAGE_SIZE = 20
# Filtres proposés sur la page : libellé -> mots-clés de l'agenda
CATEGORIES = {
    "exposition": ("Expo", "Art contemporain", "Photo", "Peinture"),
    "balade": ("Balade urbaine", "Nature"),
    "spectacle": ("Concert", "Théâtre", "Cirque", "Danse", "Spectacle musical", "Humour"),
}


class AgendaError(Exception):
    """L'agenda est injoignable ou répond une erreur."""


def _quote(text: str) -> str:
    """Une chaîne sûre dans une requête ODSQL."""
    return '"' + re.sub(r'["\\]', " ", text).strip() + '"'


def _query(params: dict) -> dict:
    try:
        response = httpx.get(API_URL, params={"select": FIELDS, **params}, timeout=20)
        response.raise_for_status()
        return response.json()
    except (httpx.HTTPError, ValueError) as exc:
        raise AgendaError(f"Agenda « Que faire à Paris » indisponible : {exc}") from exc


def _day(value) -> date | None:
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def to_event(record: dict) -> dict | None:
    """Un événement exploitable, ou None s'il n'est pas situé en Île-de-France."""
    departement = str(record.get("address_zipcode") or "")[:2]
    if departement not in models.IDF_DEPARTMENTS or not record.get("title"):
        return None
    tags = [t for t in str(record.get("qfap_tags") or "").split(";") if t]
    kind = next((k for k, words in CATEGORIES.items() if set(words) & set(tags)), "autre")
    if kind == "autre" and "musée" in str(record.get("address_name") or "").lower():
        kind = "musee"
    url = str(record.get("url") or "")
    return {
        "id": str(record.get("id")),
        "nom": record["title"][:200],
        "resume": record.get("lead_text") or "",
        "url": url if url.startswith("https://") else "",
        "type": kind,
        "tags": tags,
        "departement": departement,
        "lieu": ", ".join(filter(None, [record.get("address_name"), record.get("address_city")]))[:200],
        "date_debut": _day(record.get("date_start")),
        "date_fin": _day(record.get("date_end")),
        "horaires": record.get("occurrences") or "",
        "prix": record.get("price_type") or "",
    }


def parse_occurrences(raw: str) -> list[tuple[datetime, datetime]]:
    """ "début_fin;début_fin;..." en heures locales (le décalage horaire fourni est ignoré)."""
    slots = []
    for chunk in (raw or "").split(";"):
        try:
            start, end = (datetime.fromisoformat(part[:19]) for part in chunk.split("_"))
        except ValueError:
            continue
        if end <= start:  # se termine à minuit ou après : on s'arrête en fin de journée
            end = start.replace(hour=23, minute=59, second=0)
        slots.append((start, end))
    return slots


def search(week_start: date, text: str = "", category: str = "", free_only: bool = False, page: int = 1) -> dict:
    """Les événements d'Île-de-France qui ont lieu pendant la semaine."""
    monday = week_start - timedelta(days=week_start.weekday())
    zipcodes = " or ".join(f'startswith(address_zipcode, "{code}")' for code in models.IDF_DEPARTMENTS)
    where = [
        f"date_end >= date'{monday.isoformat()}'",
        f"date_start < date'{(monday + timedelta(days=7)).isoformat()}'",
        f"({zipcodes})",
    ]
    if text.strip():
        where.append(f"search(*, {_quote(text)})")
    if category in CATEGORIES:
        where.append("(" + " or ".join(f"qfap_tags like {_quote(w)}" for w in CATEGORIES[category]) + ")")
    if free_only:
        where.append('price_type="gratuit"')
    data = _query({
        "where": " and ".join(where),
        "order_by": "date_end",  # ce qui se termine bientôt d'abord
        "limit": PAGE_SIZE,
        "offset": (max(page, 1) - 1) * PAGE_SIZE,
    })

    sunday = monday + timedelta(days=6)
    events = []
    for event in filter(None, map(to_event, data.get("results", []))):
        slots = parse_occurrences(event["horaires"])
        # Certains événements couvrent la semaine sans avoir de séance pendant celle-ci.
        if not slots or any(monday <= start.date() <= sunday for start, _ in slots):
            events.append(event)
    total = data.get("total_count", 0)
    return {"events": events, "total": total, "has_next": page * PAGE_SIZE < total}


def get_event(event_id: str) -> dict | None:
    results = _query({"where": f"id={_quote(event_id)}", "limit": 1}).get("results", [])
    return to_event(results[0]) if results else None
