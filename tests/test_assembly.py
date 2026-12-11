"""L'algorithme de répartition des activités sur la semaine."""
from datetime import date, timedelta, time

import pytest

from app.services import assembly

MONDAY = date(2027, 1, 4)


@pytest.fixture(autouse=True)
def day_bounds(monkeypatch):
    monkeypatch.setattr(assembly.settings, "day_start_time", "10:00")
    monkeypatch.setattr(assembly.settings, "day_end_time", "14:00")


def activity(titre, categorie="loisir", duree=60, max_sessions=None):
    return {"titre": titre, "description": "desc", "categorie": categorie,
            "duree_minutes": duree, "max_sessions": max_sessions}


def occupied(debut, fin, jour=MONDAY):
    return {"jour": jour.isoformat(), "heure_debut": debut, "heure_fin": fin, "titre": "occupé"}


def slots(blocks):
    return [(b["titre"], b["heure_debut"], b["heure_fin"]) for b in blocks]


def test_no_activity_means_no_block():
    assert assembly.assemble_weekly_blocks([MONDAY], [], {}) == []


def test_consecutive_sessions_are_merged():
    blocks = assembly.assemble_weekly_blocks([MONDAY], [], {"jeu": [activity("Jeu")]})
    assert slots(blocks) == [("Jeu", "10:00", "14:00")]


def test_occupied_time_is_never_used():
    blocks = assembly.assemble_weekly_blocks([MONDAY], [occupied("11:00", "12:00")], {"jeu": [activity("Jeu")]})
    assert slots(blocks) == [("Jeu", "10:00", "11:00"), ("Jeu", "12:00", "14:00")]


def test_activities_alternate_between_slots():
    blocks = assembly.assemble_weekly_blocks(
        [MONDAY], [occupied("11:00", "12:00")], {"jeu": [activity("A")], "film_serie": [activity("B")]},
    )
    assert [b["titre"] for b in blocks] == ["A", "B"]


def test_film_is_scheduled_once_and_never_stretched():
    blocks = assembly.assemble_weekly_blocks(
        [MONDAY], [], {"film_serie": [activity("Film", duree=120, max_sessions=1)]},
    )
    assert slots(blocks) == [("Film", "10:00", "12:00")]


def test_next_activity_takes_over_when_cap_is_reached():
    blocks = assembly.assemble_weekly_blocks(
        [MONDAY], [], {"jeu": [activity("Série", max_sessions=2), activity("Jeu")]},
    )
    assert slots(blocks) == [("Série", "10:00", "12:00"), ("Jeu", "12:00", "14:00")]


def test_too_short_gap_is_left_empty():
    blocks = assembly.assemble_weekly_blocks([MONDAY], [occupied("10:20", "14:00")], {"jeu": [activity("Jeu")]})
    assert blocks == []


def test_project_steps_are_numbered():
    blocks = assembly.assemble_weekly_blocks(
        [MONDAY], [occupied("11:00", "12:00")], {"projet_dev": [activity("Projet", "projet_dev")]},
    )
    assert [b["description"] for b in blocks] == ["desc", "desc (Étape 2)"]


def test_pauses_follow_settings(monkeypatch):
    monkeypatch.setattr(assembly.settings, "pause_times", "12:30")
    monkeypatch.setattr(assembly.settings, "pause_duration_minutes", 30)
    assert [(p["heure_debut"], p["heure_fin"]) for p in assembly.compute_pause_slots([MONDAY])] == [("12:30", "13:00")]
    assert assembly._compute_free_intervals(MONDAY, {}) == [(time(10, 0), time(14, 0))]


def test_series_gets_whole_episodes_and_no_more_than_it_has():
    series = {**activity("Série"), "duree_minutes": 24, "max_sessions": 13, "entier": True}

    blocks = assembly.assemble_weekly_blocks([MONDAY, MONDAY + timedelta(days=1), MONDAY + timedelta(days=2)], [], {"film_serie": [series]})

    minutes = [
        (int(b["heure_fin"][:2]) - int(b["heure_debut"][:2])) * 60 + int(b["heure_fin"][3:]) - int(b["heure_debut"][3:])
        for b in blocks
    ]
    assert all(m % 24 == 0 for m in minutes)
    assert sum(minutes) == 13 * 24
