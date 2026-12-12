"""Le message en langage naturel et la répartition des activités."""
import json
from datetime import date, time

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai, assembly, briefing

MONDAY = date(2027, 1, 4)


def activity(titre, categorie="loisir"):
    return {"titre": titre, "description": "", "categorie": categorie, "duree_minutes": 60, "max_sessions": None}


ACTIVITIES = {
    "jeu": [activity("Jeu")],
    "film_serie": [activity("Série")],
    "projet_dev": [activity("Projet", "projet_dev")],
}


def week_minutes(blocks):
    totals = {}
    for b in blocks:
        start, end = assembly.parse_time(b["heure_debut"]), assembly.parse_time(b["heure_fin"])
        totals[b["titre"]] = totals.get(b["titre"], 0) + (end.hour - start.hour) * 60 + end.minute - start.minute
    return totals


def full_week(**options):
    days = [date(2027, 1, 4 + i) for i in range(5)]
    return assembly.assemble_weekly_blocks(days, assembly.compute_pause_slots(days), ACTIVITIES, **options)


def test_time_follows_the_requested_shares():
    totals = week_minutes(full_week(shares={"jeu": 60, "film_serie": 10, "projet_dev": 30}))
    total = sum(totals.values())

    for titre, share in (("Jeu", 0.6), ("Série", 0.1), ("Projet", 0.3)):
        assert totals[titre] / total == pytest.approx(share, abs=0.08)


def test_zero_share_excludes_the_activity():
    totals = week_minutes(full_week(shares={"jeu": 50, "film_serie": 0, "projet_dev": 50}))
    assert set(totals) == {"Jeu", "Projet"}


def test_requested_moment_is_honoured():
    blocks = full_week(
        shares={"jeu": 80, "film_serie": 5, "projet_dev": 15},
        preferences=[{"activite": "film_serie", "jour": "vendredi", "moment": "soir"}],
    )
    friday_evening = [b for b in blocks if b["jour"] == "2027-01-08" and b["heure_debut"] >= "18:00"]

    assert friday_evening and {b["titre"] for b in friday_evening} == {"Série"}
    assert blocks == sorted(blocks, key=lambda b: (b["jour"], b["heure_debut"]))


@pytest.fixture
def library(client):
    game = client.post("/api/media/", json={"titre": "Outer Wilds", "type": "jeu_video"}).json()
    client.post("/api/media/", json={"titre": "Hades", "type": "jeu_video", "statut": "en_cours"})
    skill = client.post("/api/skills/", json={"nom": "Rust"}).json()
    job = client.post("/api/recurring-constraints/", json={
        "nom": "Recherche d'emploi", "heure_debut": "10:00", "heure_fin": "11:00",
    }).json()
    return {"game": game["id"], "skill": skill["id"], "job": job["id"]}


def fake_ollama(monkeypatch, understood):
    """L'IA répond `understood` au message, puis propose un projet."""
    prompts = []

    def answer(_system, user, schema=ai.PROJECT_SCHEMA):
        prompts.append(user)
        if schema is briefing.SCHEMA:
            return json.dumps(understood)
        return json.dumps({"titre": "Mini shell", "description": "Un shell en Rust."})

    monkeypatch.setattr(ai, "call_ollama", answer)
    return prompts


def send(client, message, **shares):
    return client.post("/semaine", data={"semaine_du": MONDAY.isoformat(), "message": message, **shares},
                       follow_redirects=False)


def test_message_drives_the_planning(client, library, monkeypatch):
    prompts = fake_ollama(monkeypatch, {
        "jeux": [library["game"], 999],  # 999 n'existe pas : ignoré
        "competences": [library["skill"]],
        "repartition": {"jeu": 50, "film_serie": 0, "projet_dev": 50},
        "imperatifs_exceptionnels": [{"nom": "Entretien", "jour": "mardi", "heure_debut": "14:00", "heure_fin": "15:00"}],
        "imperatifs_recurrents_annules": [library["job"]],
        "resume": "Entretien mardi, et Outer Wilds.",
    })

    response = send(client, "Entretien mardi 14h, je veux finir Outer Wilds, pas de recherche d'emploi")

    assert response.status_code == 303, response.text
    assert "Outer Wilds" in prompts[0] and "Recherche d'emploi" in prompts[0]  # l'IA voit la base
    with SessionLocal() as db:
        blocks = db.query(models.PlanningBlock).all()
        titles = {b.titre for b in blocks}
        assert titles == {"Entretien", "Jouer à Outer Wilds", "Mini shell"}
        interview = next(b for b in blocks if b.titre == "Entretien")
        assert (interview.jour, interview.heure_debut) == (date(2027, 1, 5), time(14, 0))
    assert "Entretien mardi, et Outer Wilds." in client.get(response.headers["location"]).text


def test_weekend_request_enables_the_weekend(client, library, monkeypatch):
    fake_ollama(monkeypatch, {"preferences": [{"activite": "jeu", "jour": "samedi", "moment": "tous"}]})
    send(client, "je veux jouer samedi")

    with SessionLocal() as db:
        assert db.query(models.WeeklyInput).one().inclure_weekend is True


def test_unreadable_message_saves_nothing_and_keeps_the_text(client):
    response = send(client, "Entretien mardi")  # Ollama indisponible (fixture)

    assert response.status_code == 503
    assert "Entretien mardi" in response.text
    with SessionLocal() as db:
        assert db.query(models.WeeklyInput).count() == 0


def test_form_shares_apply_to_that_week_only(client, library):
    send(client, "", part_jeu="70", part_film_serie="0", part_projet_dev="30")

    with SessionLocal() as db:
        shares = json.loads(db.query(models.WeeklyInput).one().repartition)
    assert shares == {"jeu": 70, "film_serie": 0, "projet_dev": 30}
    assert 'value="70"' not in client.get("/semaine").text


def test_preference_without_day_or_moment_is_ignored(client, library, monkeypatch):
    fake_ollama(monkeypatch, {"preferences": [
        {"activite": "jeu", "jour": "tous", "moment": "tous"},
        {"activite": "film_serie", "jour": "vendredi", "moment": "soir"},
    ]})
    send(client, "je veux jouer, et un film vendredi soir")

    with SessionLocal() as db:
        saved = json.loads(db.query(models.WeeklyInput).one().preferences)
        assert [p["activite"] for p in saved] == ["film_serie"]


@pytest.mark.parametrize("message, expected", [
    ("Je dois emballer les cadeaux avant le week-end.", False),
    ("Je ne veux rien ce week-end.", False),
    ("Je garde samedi et dimanche libres.", False),
    ("Une semaine tranquille.", False),
    ("Ce week-end je veux jouer.", True),
    ("Entretien samedi à 10h", True),
])
def test_weekend_stays_off_unless_asked(client, library, monkeypatch, message, expected):
    fake_ollama(monkeypatch, {"inclure_weekend": True, "preferences": [
        {"activite": "jeu", "jour": "samedi", "moment": "tous"},
    ]})
    send(client, message)

    with SessionLocal() as db:
        assert db.query(models.WeeklyInput).one().inclure_weekend is expected
        weekend = [b for b in db.query(models.PlanningBlock) if b.jour.weekday() >= 5]
        assert bool(weekend) is expected
