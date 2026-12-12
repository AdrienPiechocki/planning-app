"""
Agenda open data « Que faire à Paris ? » (Ville de Paris).

https://opendata.paris.fr/explore/dataset/que-faire-a-paris-/
Aucune clé n'est nécessaire, et rien de personnel n'est envoyé : seulement les
dates et les filtres de recherche.

L'open data perd parfois les heures (notamment quand un jour compte plusieurs
séances) et annonce "toute la journée" : elles sont alors lues sur la page de
l'événement.
"""
import html
import re
from datetime import date, datetime, time as time_cls, timedelta

import httpx

from app import models

API_URL = "https://opendata.paris.fr/api/explore/v2.1/catalog/datasets/que-faire-a-paris-/records"
FIELDS = (
    "id,title,lead_text,url,date_start,date_end,occurrences,address_name,address_city,"
    "address_zipcode,qfap_tags,price_type,price_detail"
)
PAGE_SIZE = 20
EVENT_PAGES = "https://www.paris.fr/"
UNKNOWN_HOURS = "Horaire non communiqué par l'agenda : vérifie sur le site."
_DAYS = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
_DAY = rf"(?:{'|'.join(_DAYS)})s?"
# "Le vendredi de 20 h à 21 h", "Du mardi au dimanche de 10 h à 18 h 30"
_PAGE_HOURS = re.compile(
    rf"(?P<jours>{_DAY}(?:\s*(?:,|et|au)\s*(?:les?\s+)?{_DAY})*)"
    r"\s+de\s+(\d{1,2})\s*h\s*(\d{2})?\s+à\s+(\d{1,2})\s*h\s*(\d{2})?",
    re.IGNORECASE,
)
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


def _all_day(start: datetime, end: datetime) -> bool:
    """De minuit à minuit : l'agenda ne connaît pas l'heure."""
    return (start.hour, start.minute) == (0, 0) and (end.hour, end.minute) == (23, 59)


def unknown_hours(event: dict) -> bool:
    return any(_all_day(*slot) for slot in parse_occurrences(event["horaires"]))


def _weekdays(text: str) -> set[int]:
    """ "mardi au jeudi et samedi" -> {1, 2, 3, 5}."""
    found: set[int] = set()
    previous, until = None, False
    for word in re.findall(r"\w+", text.lower()):
        if word == "au":
            until = True
        elif (name := word.removesuffix("s")) in _DAYS:
            day = _DAYS.index(name)
            found.update(range(previous, day + 1) if until and previous is not None else [day])
            previous, until = day, False
    return found


def page_hours(page: str) -> dict[int, list[tuple[time_cls, time_cls]]]:
    """Les séances annoncées sur la page : {jour de la semaine: [(début, fin), ...]}."""
    text = html.unescape(re.sub(r"(?s)<(script|style)\b.*?</\1>|<[^>]+>", "\n", page))
    # La première ligne qui donne des heures est celle de l'événement ; la suite
    # de la page parle d'autres choses.
    line = next((line for line in text.split("\n") if _PAGE_HOURS.search(line)), "")
    hours: dict[int, list[tuple[time_cls, time_cls]]] = {}
    for found in _PAGE_HOURS.finditer(line):
        try:
            start = time_cls(int(found[2]), int(found[3] or 0))
            end = time_cls(int(found[4]) % 24, int(found[5] or 0))
        except ValueError:
            continue
        if end <= start:  # jusqu'à minuit ou après
            end = time_cls(23, 59)
        for day in _weekdays(found["jours"]):
            hours.setdefault(day, []).append((start, end))
    return hours


def with_page_hours(event: dict) -> dict:
    """L'événement avec ses vraies séances, si l'agenda les a perdues et que la page les donne."""
    if not unknown_hours(event) or not event["url"].startswith(EVENT_PAGES):
        return event
    try:
        response = httpx.get(event["url"], timeout=20, follow_redirects=True)
        response.raise_for_status()
    except httpx.HTTPError:
        return event
    hours = page_hours(response.text)
    slots = []
    for start, end in parse_occurrences(event["horaires"]):
        known = hours.get(start.weekday()) if _all_day(start, end) else None
        for first, last in sorted(known or [(start.time(), end.time())]):
            slots.append(f"{datetime.combine(start.date(), first).isoformat()}_"
                         f"{datetime.combine(start.date(), last).isoformat()}")
    return {**event, "horaires": ";".join(slots)}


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
    event = to_event(results[0]) if results else None
    return with_page_hours(event) if event else None
