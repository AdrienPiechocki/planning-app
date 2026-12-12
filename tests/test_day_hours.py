"""Horaires de lever et de coucher."""
from datetime import time

from app import models
from app.database import SessionLocal
from app.services import assembly, outings


def test_bedtime_after_midnight_stops_at_midnight():
    assert assembly.day_bounds("08:00", "01:00") == (time(8, 0), time(23, 59))


def submit(client, **hours):
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": "", **hours})


def test_activities_stay_between_wake_up_and_bedtime(client):
    client.post("/api/media/", json={"titre": "Jeu", "type": "jeu_video"})
    submit(client, heure_lever="07:00", heure_coucher="19:00")

    with SessionLocal() as db:
        blocks = db.query(models.PlanningBlock).all()
        assert min(b.heure_debut for b in blocks) == time(7, 0)
        assert max(b.heure_fin for b in blocks) == time(19, 0)

    page = client.get("/semaine").text  # la semaine suivante repart des valeurs par défaut
    assert 'value="10:00"' in page and 'value="22:30"' in page


def test_outing_waits_for_wake_up():
    from datetime import date
    outing = models.Outing(nom="Musée", departement="75", duree_minutes=120)

    blocks, _ = outings.place_outings(
        [date(2027, 1, 4)], [], [outing], [{"activite": "sortie", "moment": "matin"}],
        assembly.day_bounds("13:00", "23:00"),
    )

    assert blocks[0]["heure_debut"] >= "13:00"
