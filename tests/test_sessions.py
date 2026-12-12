"""Chaque séance d'un projet a sa propre étape, dans l'ordre."""
import json

from app import models
from app.database import SessionLocal
from app.services import ai, sessions


def fake_model(monkeypatch, steps_work=True):
    def answer(_system, user, schema=ai.PROJECT_SCHEMA):
        if "etapes" in schema["properties"]:
            if not steps_work:
                raise ai.OllamaError("coupé")
            title = user.splitlines()[0].removeprefix("Projet : ")
            count = schema["properties"]["etapes"]["minItems"]
            return json.dumps({"etapes": [
                {"objectif": f"{title} partie {n}.", "details": "Fais-le."} for n in range(1, count + 1)
            ]})
        titles = ["Radar de promos", "Veilleur de conteneurs", "Sauvegarde automatique"]
        return json.dumps({"idees": [{"titre": t, "description": "D."} for t in titles]})

    monkeypatch.setattr(ai, "call_ollama", answer)


def create_week(client):
    client.post("/api/skills/", json={"nom": "Python"})
    client.post("/semaine", data={"semaine_du": "2027-01-04"})
    with SessionLocal() as db:
        return db.query(models.GeneratedPlanning).one().id


def steps():
    with SessionLocal() as db:
        blocks = db.query(models.PlanningBlock).filter_by(categorie=models.ActivityCategory.PROJET_DEV)
        return [b.description for b in sorted(blocks, key=lambda b: (b.jour, b.heure_debut))]


def assert_follows(title):
    found = steps()
    assert len(found) > 1
    assert found == [
        f"Séance {n}/{len(found)} : {title} partie {n}. Fais-le." for n in range(1, len(found) + 1)
    ]


def test_each_session_has_its_step(client, monkeypatch):
    fake_model(monkeypatch)
    planning_id = create_week(client)

    assert_follows("Radar de promos")
    assert "Programme du projet" in client.get(f"/planning/{planning_id}").text


def test_steps_follow_the_chosen_project(client, monkeypatch):
    fake_model(monkeypatch)
    planning_id = create_week(client)
    with SessionLocal() as db:
        other = db.query(models.ProjectIdea).filter_by(titre="Veilleur de conteneurs").one().id

    client.post(f"/planning/{planning_id}/projet/{other}")

    assert_follows("Veilleur de conteneurs")


def test_project_description_is_kept_when_steps_fail(client, monkeypatch):
    fake_model(monkeypatch, steps_work=False)
    create_week(client)

    assert steps()[:2] == ["D.", "D. (Étape 2)"]


def test_too_few_steps_are_refused(monkeypatch):
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: json.dumps(
        {"etapes": [{"objectif": "A", "details": "B"}]}))
    assert sessions.plan("T", "D", None, [90, 90]) == []
