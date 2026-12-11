"""
Sorties (musée, balade...) : choix et placement dans la semaine.

Contrairement aux loisirs à la maison, une sortie ne suit pas la répartition du
temps : on en programme un nombre donné, chacune d'un seul tenant, en journée,
au plus une par jour. Elle peut chevaucher les pauses (on mange dehors), jamais
les impératifs.
"""
import random
from datetime import date, datetime, time as time_cls, timedelta

from sqlalchemy.orm import Session

from app import models
from app.services.assembly import MOMENTS, WEEKDAY_NAMES, parse_time

OUTING_START = time_cls(10, 0)  # une sortie ne commence pas avant
OUTING_END = time_cls(20, 0)  # une sortie se termine au plus tard à cette heure
# Heure de départ visée selon le moment demandé
PREFERRED_START = {"matin": time_cls(10, 0), "apres_midi": time_cls(14, 0), "soir": time_cls(18, 0)}
DEFAULT_START = time_cls(14, 0)


def select_outings(db: Session, requested_ids: list[int], count: int) -> list[models.Outing]:
    """Les sorties demandées d'abord, complétées au hasard parmi celles pas encore faites."""
    if count <= 0:
        return []
    requested = db.query(models.Outing).filter(models.Outing.id.in_(requested_ids)).all()
    others = (
        db.query(models.Outing)
        .filter(models.Outing.faite.is_(False), models.Outing.id.notin_(requested_ids))
        .all()
    )
    random.shuffle(others)
    return (requested + others)[:count]


def _at(value: time_cls) -> datetime:
    return datetime.combine(date(2000, 1, 1), value)


def _find_start(jour: date, duration: timedelta, occupied: list[dict], moment: str | None) -> datetime | None:
    """Le départ possible le plus proche de l'heure visée, ou None si la journée est trop remplie."""
    opening = _at(OUTING_START)
    closing = _at(MOMENTS["soir"][1] if moment == "soir" else OUTING_END)
    busy = [
        (_at(parse_time(o["heure_debut"])), _at(parse_time(o["heure_fin"])))
        for o in occupied if o["jour"] == jour.isoformat()
    ]
    target = _at(PREFERRED_START.get(moment, DEFAULT_START))
    if moment == "soir":
        opening = target
    # Départs candidats : l'heure visée, l'ouverture, ou juste avant/après un impératif.
    candidates = [target, opening, closing - duration]
    for start, end in busy:
        candidates += [end, start - duration]
    possible = [
        c for c in candidates
        if c >= opening and c + duration <= closing
        and all(c + duration <= start or c >= end for start, end in busy)
    ]
    return min(possible, key=lambda c: abs(c - target)) if possible else None


def place_outings(
    days: list[date], occupied: list[dict], outings: list[models.Outing], preferences: list[dict],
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
        order = random.sample(days, len(days))
        order.sort(key=lambda d: (WEEKDAY_NAMES[d.weekday()] != wish.get("jour"), d.weekday() < 5))
        duration = timedelta(minutes=outing.duree_minutes)

        for jour in order:
            if jour in used_days:
                continue
            start = _find_start(jour, duration, occupied, wish.get("moment"))
            if start is None:
                continue
            place = ", ".join(filter(None, [outing.lieu, models.IDF_DEPARTMENTS.get(outing.departement)]))
            blocks.append({
                "jour": jour.isoformat(),
                "heure_debut": start.strftime("%H:%M"),
                "heure_fin": (start + duration).strftime("%H:%M"),
                "titre": f"Sortie : {outing.nom}"[:300],
                "description": " — ".join(filter(None, [place, outing.notes])),
                "categorie": "sortie",
            })
            used_days.add(jour)
            break
        else:
            unplaced.append(outing)
    return blocks, unplaced
