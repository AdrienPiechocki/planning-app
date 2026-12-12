"""
Assemblage déterministe du planning : répartition des activités sur les
créneaux libres de la semaine. Aucun accès à la base ni à l'IA.
"""
from datetime import date, datetime, time as time_cls, timedelta
from typing import Optional

from app.config import settings

CATEGORIES = ("jeu", "film_serie", "projet_dev")
MEALS = (("petit_dejeuner", "Petit-déjeuner"), ("dejeuner", "Déjeuner"), ("gouter", "Goûter"), ("diner", "Dîner"))
WEEKDAY_NAMES = ("lundi", "mardi", "mercredi", "jeudi", "vendredi", "samedi", "dimanche")
# Moment d'un créneau libre, d'après son heure de début : [début, fin[
MOMENTS = {
    "matin": (time_cls(0, 0), time_cls(12, 30)),
    "apres_midi": (time_cls(12, 30), time_cls(18, 0)),
    "soir": (time_cls(18, 0), time_cls(23, 59)),
}

# Durée cible et durée minimale d'un bloc d'activité lors de l'assemblage.
BLOCK_TARGET_MINUTES = 90
BLOCK_MIN_MINUTES = 30


def default_pauses() -> dict[str, list[str]]:
    """Les pauses de la configuration, rangées par repas d'après leur heure."""
    pauses = {}
    duration = timedelta(minutes=settings.pause_duration_minutes)
    for raw_time in settings.pause_times.split(","):
        raw_start, _, raw_end = raw_time.partition("-")
        start = parse_time(raw_start.strip())
        if start is None:
            continue
        meal = ("petit_dejeuner" if start.hour < 11 else "dejeuner" if start.hour < 15
                else "gouter" if start.hour < 18 else "diner")
        end = parse_time(raw_end.strip()) or datetime.combine(date.today(), start) + duration
        pauses[meal] = [start.strftime("%H:%M"), end.strftime("%H:%M")]
    return pauses


def compute_pause_slots(weekdays: list[date], pauses: Optional[dict] = None) -> list[dict]:
    """
    Les créneaux de pause (repas/coupures) de chaque jour : ceux de `pauses`
    ({repas: [début, fin]}), sinon ceux de la configuration. Ils ne sont PAS créés
    comme PlanningBlock (ce n'est pas une "activité"), mais servent de créneaux
    occupés à ne jamais utiliser lors de l'assemblage.
    """
    pauses = default_pauses() if pauses is None else pauses
    return [
        {"jour": jour.isoformat(), "heure_debut": start, "heure_fin": end, "titre": "Pause (repas/coupure)"}
        for start, end in sorted(pauses.values())
        for jour in weekdays
    ]


def parse_time(value: Optional[str]) -> Optional[time_cls]:
    if not value:
        return None
    try:
        h, m = value.split(":")
        return time_cls(hour=int(h), minute=int(m))
    except (ValueError, AttributeError):
        return None


def day_bounds(lever: Optional[str] = None, coucher: Optional[str] = None) -> tuple[time_cls, time_cls]:
    """
    Début et fin de journée, avec les valeurs de la configuration par défaut.
    Un coucher après minuit (ou avant le lever) arrête la journée à 23:59.
    """
    start = parse_time(lever) or parse_time(settings.day_start_time) or time_cls(9, 0)
    end = parse_time(coucher) or parse_time(settings.day_end_time) or time_cls(22, 0)
    return start, end if end > start else time_cls(23, 59)


def _compute_free_intervals(
    jour: date, occupied_by_day: dict[str, list[tuple[time_cls, time_cls]]],
    bounds: Optional[tuple[time_cls, time_cls]] = None,
) -> list[tuple[time_cls, time_cls]]:
    """
    Calcule les créneaux libres d'une journée (entre le lever et le coucher),
    en retirant les plages déjà occupées (impératifs + pauses).
    """
    day_start, day_end = bounds or day_bounds()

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


def _minutes(start: time_cls, end: time_cls) -> float:
    anchor = date.today()
    return (datetime.combine(anchor, end) - datetime.combine(anchor, start)).total_seconds() / 60


def _free_slots(
    weekdays: list[date], occupied: list[dict], bounds: Optional[tuple[time_cls, time_cls]] = None,
) -> list[tuple[date, time_cls, time_cls]]:
    """Tous les créneaux libres exploitables de la semaine, dans l'ordre chronologique."""
    occupied_by_day: dict[str, list[tuple[time_cls, time_cls]]] = {}
    for o in occupied:
        start, end = parse_time(o.get("heure_debut")), parse_time(o.get("heure_fin"))
        if start is not None and end is not None:
            occupied_by_day.setdefault(o["jour"], []).append((start, end))
    return [
        (jour, start, end)
        for jour in weekdays
        for start, end in _compute_free_intervals(jour, occupied_by_day, bounds)
        if _minutes(start, end) >= BLOCK_MIN_MINUTES
    ]


def _preferred_category(jour: date, start: time_cls, preferences: list[dict]) -> Optional[str]:
    """La catégorie demandée pour ce créneau. Une demande précise l'emporte sur une vague."""
    best, best_score = None, -1
    for pref in preferences:
        day, moment = pref.get("jour"), pref.get("moment")
        if day in WEEKDAY_NAMES and WEEKDAY_NAMES[jour.weekday()] != day:
            continue
        if moment in MOMENTS and not MOMENTS[moment][0] <= start < MOMENTS[moment][1]:
            continue
        score = (day in WEEKDAY_NAMES) + (moment in MOMENTS)
        if score > best_score:
            best, best_score = pref.get("activite"), score
    return best


def _has_sessions_left(activities: list[dict], session_counts: dict[str, int]) -> bool:
    return any(
        a.get("max_sessions") is None or session_counts.get(a["titre"], 0) < a["max_sessions"]
        for a in activities
    )


def place_tasks(
    weekdays: list[date], occupied: list[dict], tasks: list[dict],
    bounds: Optional[tuple[time_cls, time_cls]] = None,
) -> list[tuple[dict, date, Optional[time_cls], Optional[time_cls]]]:
    """
    Donne à chaque tâche le premier créneau libre assez long, au jour et au moment
    demandés si possible. Retourne (tâche, jour, début, fin) ; sans heures si rien
    n'est libre, pour que la tâche reste visible.
    """
    occupied = list(occupied)
    placed = []
    for task in tasks:
        days = weekdays
        if task.get("avant") in WEEKDAY_NAMES:
            days = [d for d in weekdays if d.weekday() < WEEKDAY_NAMES.index(task["avant"])] or weekdays[:1]
        wanted = [d for d in days if WEEKDAY_NAMES[d.weekday()] == task.get("jour")] or days
        length = timedelta(minutes=task["duree"])
        moment = MOMENTS.get(task.get("moment"))

        candidates = []
        for jour, start, end in _free_slots(wanted, occupied, bounds):
            earliest = max(start, moment[0]) if moment else start
            begin = datetime.combine(jour, earliest)
            if begin + length <= datetime.combine(jour, end):
                in_moment = not moment or earliest < moment[1]
                candidates.append((not in_moment, jour, earliest, (begin + length).time()))
        if not candidates:
            placed.append((task, wanted[0], None, None))
            continue
        _, jour, start, end = min(candidates)
        placed.append((task, jour, start, end))
        occupied.append({"jour": jour.isoformat(), "heure_debut": start.strftime("%H:%M"),
                         "heure_fin": end.strftime("%H:%M")})
    return placed


def _fits(activity: dict, remaining: float, slot_started: bool) -> bool:
    """
    Un épisode ou un film n'est écourté que s'il n'entre dans le créneau d'aucune
    façon : on n'en case pas un bout dans ce qui reste après une autre séance.
    """
    return not (slot_started and activity.get("entier") and (activity.get("duree_minutes") or 0) > remaining)


def _day_left(activity: dict, jour: date, used: dict) -> float:
    """
    Les minutes encore permises ce jour-là. `activity["limites"]` liste des
    (clé, minutes par jour), une clé pouvant être partagée par plusieurs titres.
    """
    return min(
        (maximum - used.get((key, jour), 0) for key, maximum in activity.get("limites", ())),
        default=float("inf"),
    )


def _allowed(activity: dict, jour: date, used: dict) -> bool:
    """Reste-t-il de quoi faire une séance aujourd'hui ? Un épisode ou un film doit tenir en entier."""
    left = _day_left(activity, jour, used)
    if left == float("inf"):
        return True
    if activity.get("entier"):
        return (activity.get("duree_minutes") or BLOCK_TARGET_MINUTES) <= left
    return left >= min(BLOCK_MIN_MINUTES, *(maximum for _, maximum in activity["limites"]))


def assemble_weekly_blocks(
    weekdays: list[date],
    occupied: list[dict],
    activities: dict,
    shares: Optional[dict] = None,
    preferences: Optional[list[dict]] = None,
    bounds: Optional[tuple[time_cls, time_cls]] = None,
) -> list[dict]:
    """
    Répartit les activités de la semaine sur les créneaux libres.

    - Chaque créneau est rempli par une seule activité, dont les séances
      consécutives sont fusionnées en un bloc. Si elle atteint son plafond
      ("max_sessions"), une autre prend le reste du créneau.
    - Sans `shares` ni `preferences`, les activités alternent d'un créneau à l'autre.
    - `shares` ({"jeu": 50, "film_serie": 20, "projet_dev": 30}) fixe la part de
      temps visée par catégorie : chaque créneau va à la catégorie la plus en
      retard sur sa part. Une catégorie à 0 n'est pas programmée.
    - `preferences` ([{"activite", "jour", "moment"}]) réserve des créneaux à une
      catégorie ; ils sont servis en premier et comptent dans sa part.
    - Une activité avec des "limites" ne les dépasse sur aucune journée.
    - Un projet dev qui revient est numéroté ("Étape N").

    Ne touche pas à la base : retourne des dicts prêts à devenir des PlanningBlock.
    """
    preferences = preferences or []
    weighted = bool(shares or preferences)
    weights = {c: (shares or {}).get(c, 0) if shares else 1 for c in CATEGORIES}
    groups = {c: [a for a in activities.get(c, []) if a] for c in CATEGORIES}
    groups = {c: group for c, group in groups.items() if group and weights[c] > 0}
    if not groups:
        return []
    everything = [a for group in groups.values() for a in group]

    slots = _free_slots(weekdays, occupied, bounds)
    preferred = {}
    for jour, start, _end in slots:
        category = _preferred_category(jour, start, preferences)
        if category in groups:
            preferred[(jour, start)] = category
    slots.sort(key=lambda slot: (slot[0], slot[1]) not in preferred)  # tri stable

    result: list[dict] = []
    session_counts: dict[str, int] = {}
    used: dict[tuple[str, date], float] = {}  # minutes par (clé de limite, jour)
    rotations = {c: 0 for c in groups}
    assigned = {c: 0.0 for c in groups}
    rotation = 0
    anchor = date.today()

    for jour, interval_start, interval_end in slots:
        cursor = datetime.combine(anchor, interval_start)
        end_dt = datetime.combine(anchor, interval_end)

        while (end_dt - cursor).total_seconds() / 60 >= BLOCK_MIN_MINUTES:
            remaining = (end_dt - cursor).total_seconds() / 60
            started = cursor.time() != interval_start
            usable = {
                c: [a for a in group if _fits(a, remaining, started) and _allowed(a, jour, used)]
                for c, group in groups.items()
            }
            if weighted:
                available = [c for c in groups if _has_sessions_left(usable[c], session_counts)]
                if not available:
                    break
                category = preferred.get((jour, interval_start))
                if category not in available:
                    total_weight = sum(weights[c] for c in available)
                    total_time = sum(assigned[c] for c in available) + remaining
                    category = max(available, key=lambda c: weights[c] / total_weight * total_time - assigned[c])
                activity, rotations[category] = _pick_next_available(
                    usable[category], rotations[category], session_counts, remaining,
                )
            else:
                category = None
                candidates = [a for a in everything if _fits(a, remaining, started) and _allowed(a, jour, used)]
                if not candidates:
                    break
                activity, rotation = _pick_next_available(candidates, rotation, session_counts, remaining)
            if activity is None:
                break  # toutes les activités ont atteint leur plafond

            target = activity.get("duree_minutes") or BLOCK_TARGET_MINUTES
            titre = activity["titre"]
            cap = activity.get("max_sessions")

            # Enchaîne les séances consécutives de cette activité en un seul bloc.
            run_start = cursor
            while (end_dt - cursor).total_seconds() / 60 >= BLOCK_MIN_MINUTES and (
                cap is None or session_counts.get(titre, 0) < cap
            ):
                left = (end_dt - cursor).total_seconds() / 60
                if cursor > run_start and not _fits(activity, left, True):
                    break
                if not _allowed(activity, jour, used):
                    break
                whole = activity.get("entier") or cap == 1
                length = _next_block_length(left, target, allow_absorb=not whole)
                if not activity.get("entier"):
                    length = min(length, _day_left(activity, jour, used))
                cursor += timedelta(minutes=length)
                for key, _maximum in activity.get("limites", ()):
                    used[(key, jour)] = used.get((key, jour), 0) + length
                session_counts[titre] = session_counts.get(titre, 0) + 1

            if cursor == run_start:
                break  # sécurité
            if category:
                assigned[category] += (cursor - run_start).total_seconds() / 60

            result.append({
                "jour": jour.isoformat(),
                "heure_debut": run_start.time().strftime("%H:%M"),
                "heure_fin": cursor.time().strftime("%H:%M"),
                "titre": titre,
                "description": activity["description"],
                "categorie": activity["categorie"],
            })

    result.sort(key=lambda b: (b["jour"], b["heure_debut"]))
    steps: dict[str, int] = {}
    for block in result:
        if block["categorie"] == "projet_dev":
            steps[block["titre"]] = steps.get(block["titre"], 0) + 1
            block["description"] = step_description(block["description"], steps[block["titre"]])
    return result
