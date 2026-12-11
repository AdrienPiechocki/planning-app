"""
Sorties (musée, balade...) : choix et placement dans la semaine.

Contrairement aux loisirs à la maison, une sortie ne suit pas la répartition du
temps : on en programme un nombre donné, chacune d'un seul tenant, en journée,
au plus une par jour. Elle peut chevaucher les pauses (on mange dehors), jamais
les impératifs. Un événement daté n'est placé qu'à ses dates ; une séance (ex:
un concert à 20h) garde son horaire exact.
"""
import random
from datetime import date, datetime, time as time_cls, timedelta

from sqlalchemy.orm import Session

from app import models
from app.services.assembly import MOMENTS, WEEKDAY_NAMES, parse_time
from app.services.paris_events import parse_occurrences

OUTING_START = time_cls(10, 0)  # une sortie ne commence pas avant
OUTING_END = time_cls(20, 0)  # une sortie se termine au plus tard à cette heure
# Heure de départ visée selon le moment demandé
PREFERRED_START = {"matin": time_cls(10, 0), "apres_midi": time_cls(14, 0), "soir": time_cls(18, 0)}
DEFAULT_START = time_cls(14, 0)
# Au-delà, un horaire d'agenda est une plage d'ouverture et non une séance à heure fixe.
MAX_SHOW = timedelta(hours=5)


def available_days(outing: models.Outing, days: list[date]) -> list[date]:
    """Les jours de la semaine où la sortie est possible."""
    slots = parse_occurrences(outing.horaires)
    if slots:
        show_days = {start.date() for start, _ in slots}
        return [d for d in days if d in show_days]
    return [
        d for d in days
        if (outing.date_debut is None or d >= outing.date_debut)
        and (outing.date_fin is None or d <= outing.date_fin)
    ]


def select_outings(db: Session, requested_ids: list[int], count: int, days: list[date]) -> list[models.Outing]:
    """
    Les sorties demandées d'abord, complétées au hasard parmi celles pas encore
    faites et possibles cette semaine.
    """
    if count <= 0:
        return []
    requested = db.query(models.Outing).filter(models.Outing.id.in_(requested_ids)).all()
    others = (
        db.query(models.Outing)
        .filter(models.Outing.faite.is_(False), models.Outing.id.notin_(requested_ids))
        .all()
    )
    others = [o for o in others if available_days(o, days)]
    random.shuffle(others)
    return (requested + others)[:count]


def _at(value: time_cls) -> datetime:
    return datetime.combine(date(2000, 1, 1), value)


def _busy(jour: date, occupied: list[dict]) -> list[tuple[datetime, datetime]]:
    return [
        (_at(parse_time(o["heure_debut"])), _at(parse_time(o["heure_fin"])))
        for o in occupied if o["jour"] == jour.isoformat()
    ]


def _is_free(start: datetime, end: datetime, busy: list[tuple[datetime, datetime]]) -> bool:
    return all(end <= other_start or start >= other_end for other_start, other_end in busy)


def _find_start(
    jour: date, duration: timedelta, occupied: list[dict], moment: str | None,
    window: tuple[datetime, datetime] | None = None,
    bounds: tuple[time_cls, time_cls] | None = None,
) -> datetime | None:
    """Le départ possible le plus proche de l'heure visée, ou None si la journée est trop remplie."""
    opening = _at(OUTING_START)
    closing = _at(MOMENTS["soir"][1] if moment == "soir" else OUTING_END)
    busy = _busy(jour, occupied)
    target = _at(PREFERRED_START.get(moment, DEFAULT_START))
    if moment == "soir":
        opening = target
    if window:
        opening, closing = max(opening, window[0]), min(closing, window[1])
    if bounds:  # ni avant le lever, ni après le coucher
        opening, closing = max(opening, _at(bounds[0])), min(closing, _at(bounds[1]))
        target = max(target, opening)
    # Départs candidats : l'heure visée, l'ouverture, ou juste avant/après un impératif.
    candidates = [target, opening, closing - duration]
    for start, end in busy:
        candidates += [end, start - duration]
    possible = [
        c for c in candidates
        if c >= opening and c + duration <= closing and _is_free(c, c + duration, busy)
    ]
    return min(possible, key=lambda c: abs(c - target)) if possible else None


def _find_slot(
    outing: models.Outing, jour: date, occupied: list[dict], moment: str | None,
    bounds: tuple[time_cls, time_cls] | None = None,
) -> tuple[datetime, datetime] | None:
    """(début, fin) de la sortie ce jour-là, ou None si c'est impossible."""
    duration = timedelta(minutes=outing.duree_minutes)
    shows = [(s, e) for s, e in parse_occurrences(outing.horaires) if s.date() == jour]
    if not shows:
        start = _find_start(jour, duration, occupied, moment, bounds=bounds)
        return (start, start + duration) if start else None

    target = _at(PREFERRED_START.get(moment, DEFAULT_START))
    shows.sort(key=lambda show: abs(_at(show[0].time()) - target))
    for start, end in shows:
        if end - start <= MAX_SHOW and end.date() == jour:
            slot = (_at(start.time()), _at(end.time()))
            if _is_free(*slot, _busy(jour, occupied)):
                return slot
        else:
            closes = _at(end.time()) if end.date() == jour else _at(time_cls(23, 59))
            found = _find_start(jour, duration, occupied, moment, (_at(start.time()), closes), bounds)
            if found:
                return found, found + duration
    return None


def place_outings(
    days: list[date], occupied: list[dict], outings: list[models.Outing], preferences: list[dict],
    bounds: tuple[time_cls, time_cls] | None = None,
) -> tuple[list[dict], list[models.Outing]]:
    """
    Retourne (blocs placés, sorties qui n'ont trouvé aucun créneau).
    Les jours demandés passent en premier, puis le week-end s'il est inclus,
    puis les autres jours au hasard.
    """
    wishes = [p for p in preferences if p.get("activite") == "sortie"]
    blocks: list[dict] = []
    unplaced: list[models.Outing] = []
    used_days: set[date] = set()

    for index, outing in enumerate(outings):
        wish = wishes[index] if index < len(wishes) else {}
        possible = available_days(outing, days)
        order = random.sample(possible, len(possible))
        order.sort(key=lambda d: (WEEKDAY_NAMES[d.weekday()] != wish.get("jour"), d.weekday() < 5))

        for jour in order:
            if jour in used_days:
                continue
            slot = _find_slot(outing, jour, occupied, wish.get("moment"), bounds)
            if slot is None:
                continue
            start, end = slot
            place = ", ".join(filter(None, [outing.lieu, models.IDF_DEPARTMENTS.get(outing.departement)]))
            blocks.append({
                "jour": jour.isoformat(),
                "heure_debut": start.strftime("%H:%M"),
                "heure_fin": end.strftime("%H:%M"),
                "titre": f"Sortie : {outing.nom}"[:300],
                "description": " — ".join(filter(None, [place, outing.notes, outing.url])),
                "categorie": "sortie",
            })
            used_days.add(jour)
            break
        else:
            unplaced.append(outing)
    return blocks, unplaced
