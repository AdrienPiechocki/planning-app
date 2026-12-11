"""Les sorties : région parisienne, placement et demandes par message."""
import json
from datetime import date

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai, briefing, outings

MONDAY = date(2027, 1, 4)
SATURDAY = date(2027, 1, 9)


def outing(nom="Musée d'Orsay", duree=180, **extra):
    return models.Outing(nom=nom, departement="75", duree_minutes=duree, lieu="Paris 7e", notes="", **extra)


def busy(debut, fin, jour=MONDAY):
    return {"jour": jour.isoformat(), "heure_debut": debut, "heure_fin": fin}


def test_outing_starts_in_the_afternoon():
    blocks, unplaced = outings.place_outings([MONDAY], [], [outing()], [])

    assert unplaced == []
    assert (blocks[0]["heure_debut"], blocks[0]["heure_fin"]) == ("14:00", "17:00")
    assert "Paris 7e" in blocks[0]["description"]


def test_outing_avoids_imperatives():
    blocks, _ = outings.place_outings([MONDAY], [busy("14:00", "15:00")], [outing()], [])
    assert (blocks[0]["heure_debut"], blocks[0]["heure_fin"]) == ("15:00", "18:00")


def test_outing_that_does_not_fit_is_reported():
    blocks, unplaced = outings.place_outings([MONDAY], [busy("12:00", "18:00")], [outing()], [])
    assert blocks == [] and len(unplaced) == 1


def test_weekend_is_preferred_and_one_outing_per_day():
    days = [date(2027, 1, 4 + i) for i in range(7)]
    blocks, _ = outings.place_outings(days, [], [outing("A"), outing("B")], [])
    assert {b["jour"] for b in blocks} == {"2027-01-09", "2027-01-10"}


def test_requested_day_and_moment():
    days = [date(2027, 1, 4 + i) for i in range(7)]
    wish = [{"activite": "sortie", "jour": "mercredi", "moment": "matin"}]
    blocks, _ = outings.place_outings(days, [], [outing()], wish)
    assert (blocks[0]["jour"], blocks[0]["heure_debut"]) == ("2027-01-06", "10:00")


@pytest.mark.parametrize("departement", ["69", "13", ""])
def test_only_paris_region_is_accepted(client, departement):
    data = {"nom": "Ailleurs", "departement": departement}
    assert client.post("/api/outings/", json=data).status_code == 422
    assert client.post("/sorties", data=data).status_code == 422
    assert client.get("/api/outings/").json() == []


def test_web_create_and_edit(client):
    form = {"nom": "Forêt de Fontainebleau", "type": "balade", "departement": "77", "duree_minutes": "240"}
    assert client.post("/sorties", data=form, follow_redirects=False).status_code == 303
    outing_id = client.get("/api/outings/").json()[0]["id"]

    assert "Seine-et-Marne" in client.get("/sorties").text
    assert client.get(f"/sorties/{outing_id}/edit").status_code == 200
    client.patch(f"/sorties/{outing_id}", data={**form, "faite": "on"})
    assert client.get("/api/outings/").json()[0]["faite"] is True


def test_planning_includes_outing_without_overlap(client):
    client.post("/api/outings/", json={"nom": "Louvre", "departement": "75"})
    client.post("/api/media/", json={"titre": "Hades", "type": "jeu_video"})

    response = client.post("/semaine", data={"semaine_du": MONDAY.isoformat(), "nombre_sorties": "1"})

    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        blocks = db.query(models.PlanningBlock).all()
        trip = next(b for b in blocks if b.categorie == models.ActivityCategory.SORTIE)
        assert trip.titre == "Sortie : Louvre"
        for other in blocks:
            if other.id != trip.id and other.jour == trip.jour:
                assert other.heure_fin <= trip.heure_debut or other.heure_debut >= trip.heure_fin

        planning_id = trip.planning_id
    client.post(f"/planning/{planning_id}/regenerate")
    with SessionLocal() as db:
        assert db.query(models.PlanningBlock).filter_by(categorie=models.ActivityCategory.SORTIE).count() == 1


def test_message_can_request_an_outing(client, monkeypatch):
    louvre = client.post("/api/outings/", json={"nom": "Louvre", "departement": "75"}).json()
    prompts = []

    def answer(_system, user, schema=None):
        prompts.append(user)
        return json.dumps({
            "sorties": [louvre["id"]],
            "preferences": [{"activite": "sortie", "jour": "samedi", "moment": "apres_midi"}],
        })

    monkeypatch.setattr(ai, "call_ollama", answer)
    client.post("/semaine", data={"semaine_du": MONDAY.isoformat(), "message": "Le Louvre samedi après-midi"})

    assert "Louvre" in prompts[0]
    with SessionLocal() as db:
        trip = db.query(models.PlanningBlock).filter_by(categorie=models.ActivityCategory.SORTIE).one()
        assert (trip.jour, trip.heure_debut.hour) == (SATURDAY, 14)
        assert briefing.default_outing_count(db) == 1


@pytest.mark.parametrize("message, expected", [
    ("Je dois emballer les cadeaux et regarder Lain", 0),  # l'IA invente une sortie
    ("J'aimerais aller au musée", 1),
    ("Le Louvre me tente", 1),
])
def test_ai_cannot_invent_outings(client, monkeypatch, message, expected):
    client.post("/api/outings/", json={"nom": "Louvre", "departement": "75"})
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: json.dumps({
        "nombre_sorties": 1,
        "preferences": [{"activite": "sortie", "jour": "tous", "moment": "tous"}],
    }))

    client.post("/semaine", data={"semaine_du": MONDAY.isoformat(), "message": message, "nombre_sorties": "0"})

    with SessionLocal() as db:
        assert db.query(models.WeeklyInput).one().nombre_sorties == expected
