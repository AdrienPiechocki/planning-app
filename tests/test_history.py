"""Vider l'historique des propositions de l'IA."""
from datetime import date, timedelta

from app import models
from app.database import SessionLocal

THIS_WEEK = date.today() - timedelta(days=date.today().weekday())


def make_planning(db, monday):
    planning = models.GeneratedPlanning(weekly_input=models.WeeklyInput(semaine_du=monday))
    db.add(planning)
    db.flush()
    return planning.id


def fill(db, model, **fields):
    past = make_planning(db, THIS_WEEK - timedelta(days=7))
    current = make_planning(db, THIS_WEEK)
    for name, planning_id, statut in (
        ("ancienne", past, "propose"),
        ("au planning", current, "propose"),
        ("au choix", current, "alternative"),
        ("en cours", past, "en_cours"),
        ("orpheline", None, "termine"),
    ):
        db.add(model(planning_id=planning_id, statut=statut, **{k: v(name) for k, v in fields.items()}))
    db.commit()


def test_clear_project_history(client):
    with SessionLocal() as db:
        fill(db, models.ProjectIdea, titre=str)

    assert client.post("/projets/vider").status_code == 200

    with SessionLocal() as db:
        assert {i.titre for i in db.query(models.ProjectIdea)} == {"au planning", "en cours"}


def test_clear_outing_history(client):
    with SessionLocal() as db:
        fill(db, models.OutingIdea, nom=str, source_id=str, evenement=lambda _name: "{}")
    assert "/sorties/propositions/vider" in client.get("/sorties").text

    assert client.post("/sorties/propositions/vider").status_code == 200

    with SessionLocal() as db:
        assert {i.nom for i in db.query(models.OutingIdea)} == {"au planning", "en cours"}
