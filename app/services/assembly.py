"""
Assemblage déterministe du planning : répartition des activités sur les
créneaux libres de la semaine. Aucun accès à la base ni à l'IA.
"""
from datetime import date, datetime, time as time_cls, timedelta
from typing import Optional

from app.config import settings

# Durée cible et durée minimale d'un bloc d'activité lors de l'assemblage.
BLOCK_TARGET_MINUTES = 90
BLOCK_MIN_MINUTES = 30


def compute_pause_slots(weekdays: list[date]) -> list[dict]:
    """
    Construit les créneaux de pause fixes (repas/coupures) pour chaque jour de la
    semaine, à partir de settings.pause_times. Ces créneaux ne sont PAS créés comme
    PlanningBlock (ce n'est pas une "activité"), mais servent de créneaux occupés
    à ne jamais utiliser lors de l'assemblage.
    """
    pauses = []
    duration = timedelta(minutes=settings.pause_duration_minutes)
    for raw_time in settings.pause_times.split(","):
        raw_time = raw_time.strip()
        if not raw_time:
            continue
        h, m = raw_time.split(":")
        start = time_cls(hour=int(h), minute=int(m))
        end_dt = datetime.combine(date.today(), start) + duration
        for jour in weekdays:
            pauses.append({
                "jour": jour.isoformat(),
                "heure_debut": start.strftime("%H:%M"),
                "heure_fin": end_dt.strftime("%H:%M"),
                "titre": "Pause (repas/coupure)",
            })
    return pauses


def parse_time(value: Optional[str]) -> Optional[time_cls]:
    if not value:
        return None
    try:
        h, m = value.split(":")
        return time_cls(hour=int(h), minute=int(m))
    except (ValueError, AttributeError):
        return None


def _compute_free_intervals(jour: date, occupied_by_day: dict[str, list[tuple[time_cls, time_cls]]]) -> list[tuple[time_cls, time_cls]]:
    """
    Calcule les créneaux libres d'une journée (entre day_start_time et
    day_end_time), en retirant les plages déjà occupées (impératifs + pauses).
    """
    day_start = parse_time(settings.day_start_time) or time_cls(9, 0)
    day_end = parse_time(settings.day_end_time) or time_cls(22, 0)

    ranges = sorted(occupied_by_day.get(jour.isoformat(), []), key=lambda r: r[0])
    free: list[tuple[time_cls, time_cls]] = []
    cursor = day_start
    for start, end in ranges:
        free_until = min(start, day_end)  # ne jamais déborder après la fin de journée
        if free_until > cursor:
            free.append((cursor, free_until))
        if end > cursor:
            cursor = end
    if cursor < day_end:
        free.append((cursor, day_end))
    return free


def _next_block_length(
    remaining_minutes: float, target_minutes: int, min_minutes: int = BLOCK_MIN_MINUTES, allow_absorb: bool = True,
) -> float:
    """
    Détermine la durée du prochain bloc à poser dans un créneau libre restant :
    la durée cible de l'activité, sauf s'il ne reste pas assez de temps après
    coup pour un autre bloc exploitable (min_minutes) — auquel cas on absorbe
    le reliquat entier plutôt que de laisser un micro-créneau inutilisé.

    `allow_absorb=False` désactive cette absorption du petit reliquat (utilisé
    pour les activités à séance unique, ex: un film, dont la durée affichée ne
    doit jamais dépasser sa durée réelle même s'il reste quelques minutes
    après coup dans le créneau).
    """
    if remaining_minutes >= target_minutes + min_minutes:
        return target_minutes
    if allow_absorb:
        return remaining_minutes
    return min(remaining_minutes, target_minutes)


def _pick_next_available(
    activity_list: list[dict],
    rotation: int,
    session_counts: dict[str, int],
    remaining_minutes: Optional[float] = None,
) -> tuple[Optional[dict], int]:
    """
    Cherche, à partir de `rotation`, la prochaine activité de `activity_list` qui
    n'a pas encore atteint son plafond de séances ("max_sessions").

    Si `remaining_minutes` est fourni (temps encore disponible dans le créneau
    en cours), priorise une activité dont la durée cible ("duree_minutes")
    tient entièrement dans ce temps restant — pour éviter de tronquer par
    exemple un film de 2h dans un reliquat de 1h30 alors qu'une autre activité
    plus courte (ou le même film à une autre heure de la semaine) y tiendrait
    mieux. Si aucune activité ne tient entièrement, on retombe sur la première
    disponible (comportement précédent : mieux vaut une séance tronquée qu'un
    créneau vide).

    Retourne (activité, nouvelle valeur de rotation à utiliser pour le
    prochain appel), ou (None, rotation) si toutes les activités sont épuisées.
    """
    n = len(activity_list)

    if remaining_minutes is not None:
        for offset in range(n):
            idx = (rotation + offset) % n
            candidate = activity_list[idx]
            cap = candidate.get("max_sessions")
            if cap is not None and session_counts.get(candidate["titre"], 0) >= cap:
                continue
            target = candidate.get("duree_minutes") or BLOCK_TARGET_MINUTES
            if target <= remaining_minutes:
                return candidate, idx + 1

    for offset in range(n):
        idx = (rotation + offset) % n
        candidate = activity_list[idx]
        cap = candidate.get("max_sessions")
        if cap is None or session_counts.get(candidate["titre"], 0) < cap:
            return candidate, idx + 1
    return None, rotation


def step_description(description: str, step: int) -> str:
    """Ajoute la mention d'étape à partir de la 2e séance d'un même projet."""
    return f"{description} (Étape {step})" if step > 1 else description


def assemble_weekly_blocks(weekdays: list[date], occupied: list[dict], activities: dict) -> list[dict]:
    """
    Répartit les (au plus 3) activités de la semaine — jeu, film/série, projet
    dev — sur tous les créneaux libres de la semaine :
    - Pour chaque créneau libre, UNE SEULE activité (celle désignée par la
      rotation) le remplit avec autant de séances consécutives que sa durée le
      permet ; ces séances contiguës sont FUSIONNÉES en un seul bloc affiché
      (ex: deux séances de 45 min à la suite -> un unique bloc de 1h30),
      plutôt que d'apparaître comme plusieurs blocs juxtaposés.
    - Si cette activité atteint son plafond de séances ("max_sessions", ex:
      nombre d'épisodes restants) avant la fin du créneau, le reste du créneau
      est proposé à l'activité suivante de la rotation (toujours groupée).
    - La rotation avance d'un créneau à l'autre (et d'un jour à l'autre), ce
      qui alterne naturellement les activités sur la semaine sans les mélanger
      au sein d'un même créneau.
    - Chaque fois qu'un même projet dev revient, sa description reçoit une
      mention d'étape ("Étape N") pour simuler une progression.
    - S'il n'y a qu'un seul sujet disponible (ou que les autres sont épuisés),
      il occupe les créneaux libres restants plutôt que de les laisser vides.

    Ne touche pas à la base de données : retourne une liste de dicts prêts à
    être transformés en PlanningBlock par l'appelant.
    """
    activity_list = [
        a for a in (
            activities.get("jeu", []) + activities.get("film_serie", []) + activities.get("projet_dev", [])
        ) if a
    ]
    if not activity_list:
        return []

    occupied_by_day: dict[str, list[tuple[time_cls, time_cls]]] = {}
    for o in occupied:
        start, end = parse_time(o.get("heure_debut")), parse_time(o.get("heure_fin"))
        if start is not None and end is not None:
            occupied_by_day.setdefault(o["jour"], []).append((start, end))

    result: list[dict] = []
    rotation = 0
    session_counts: dict[str, int] = {}
    dev_step_counts: dict[str, int] = {}

    for jour in weekdays:
        free_intervals = _compute_free_intervals(jour, occupied_by_day)

        for interval_start, interval_end in free_intervals:
            anchor = date.today()
            cursor = datetime.combine(anchor, interval_start)
            end_dt = datetime.combine(anchor, interval_end)

            # Remplit ce créneau par groupes d'activité successifs (au moins un,
            # potentiellement plusieurs si la première activité du groupe
            # atteint son plafond avant la fin du créneau).
            while (end_dt - cursor).total_seconds() / 60 >= BLOCK_MIN_MINUTES:
                remaining_in_interval = (end_dt - cursor).total_seconds() / 60
                activity, rotation = _pick_next_available(activity_list, rotation, session_counts, remaining_in_interval)
                if activity is None:
                    break  # toutes les activités ont atteint leur plafond

                target = activity.get("duree_minutes") or BLOCK_TARGET_MINUTES
                titre = activity["titre"]
                cap = activity.get("max_sessions")

                # Enchaîne les séances consécutives de CETTE activité (sans
                # créer un bloc par séance) : on avance juste le curseur et on
                # compte les séances consommées, pour ne créer QU'UN SEUL bloc
                # fusionné à la fin de tout le groupe contigu.
                run_start = cursor
                sessions_in_run = 0
                while (end_dt - cursor).total_seconds() / 60 >= BLOCK_MIN_MINUTES and (
                    cap is None or session_counts.get(titre, 0) < cap
                ):
                    remaining_minutes = (end_dt - cursor).total_seconds() / 60
                    length = _next_block_length(remaining_minutes, target, allow_absorb=(cap != 1))
                    cursor = cursor + timedelta(minutes=length)
                    session_counts[titre] = session_counts.get(titre, 0) + 1
                    sessions_in_run += 1

                if sessions_in_run == 0:
                    break  # sécurité : ne devrait pas arriver (cap déjà à 0 dès le départ)

                description = activity["description"]
                if activity["categorie"] == "projet_dev":
                    dev_step_counts[titre] = dev_step_counts.get(titre, 0) + 1
                    description = step_description(description, dev_step_counts[titre])

                result.append({
                    "jour": jour.isoformat(),
                    "heure_debut": run_start.time().strftime("%H:%M"),
                    "heure_fin": cursor.time().strftime("%H:%M"),
                    "titre": titre,
                    "description": description,
                    "categorie": activity["categorie"],
                })

    return result
