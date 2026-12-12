"""Pauses repas réglées dans le formulaire."""
from datetime import time

from app import models
from app.database import SessionLocal


def submit(client, **fields):
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": "", **fields})


def test_nothing_is_scheduled_during_meals(client):
    client.post("/api/media/", json={"titre": "Jeu", "type": "jeu_video"})
    submit(client, pause_dejeuner_debut="12:00", pause_dejeuner_fin="13:30",
           pause_diner_debut="19:00", pause_diner_fin="20:15",
           pause_gouter_debut="", pause_gouter_fin="")

    with SessionLocal() as db:
        blocks = db.query(models.PlanningBlock).all()
    assert blocks
    for start, end in ((time(12), time(13, 30)), (time(19), time(20, 15))):
        assert all(b.heure_fin <= start or b.heure_debut >= end for b in blocks)
    # Le goûter, vidé, ne coupe plus l'après-midi.
    assert any(b.heure_debut < time(16) and b.heure_fin > time(16, 30) for b in blocks)

    page = client.get("/semaine").text  # la semaine suivante repart des valeurs par défaut
    assert 'value="20:15"' not in page and 'value="16:00"' in page


def test_default_pauses_are_offered(client):
    page = client.get("/semaine").text
    for value in ("12:30", "13:30", "16:00", "16:30", "20:00", "21:00"):
        assert f'value="{value}"' in page
    assert 'name="pause_petit_dejeuner_debut" value=""' in page
    assert 'name="nombre_sorties" value="0"' in page
