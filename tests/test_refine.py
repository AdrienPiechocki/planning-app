"""Rebondir sur une idée de projet pour l'affiner."""
import json

from app import models
from app.database import SessionLocal
from app.services import ai


def fake_model(monkeypatch, fail=False):
    prompts = []

    def answer(_system, user, schema=ai.PROJECT_SCHEMA):
        if "idees" not in schema["properties"] or (fail and "Remarque" in user):
            raise ai.OllamaError("coupé")
        prompts.append(user)
        if "Remarque" in user:
            return json.dumps({"idees": [{"titre": "Radar en console", "description": "Sans interface web."}]})
        titles = ["Radar de promos", "Veilleur", "Sauvegarde"]
        return json.dumps({"idees": [{"titre": t, "description": "D."} for t in titles]})

    monkeypatch.setattr(ai, "call_ollama", answer)
    return prompts


def create_week(client):
    client.post("/api/skills/", json={"nom": "Python"})
    client.post("/semaine", data={"semaine_du": "2027-01-04"})
    with SessionLocal() as db:
        return db.query(models.GeneratedPlanning).one().id


def statuses():
    with SessionLocal() as db:
        return {i.titre: i.statut for i in db.query(models.ProjectIdea)}


def idea_id(title):
    with SessionLocal() as db:
        return db.query(models.ProjectIdea).filter_by(titre=title).one().id


def dev_titles():
    with SessionLocal() as db:
        return {b.titre for b in db.query(models.PlanningBlock).filter_by(
            categorie=models.ActivityCategory.PROJET_DEV)}


def refine(client, planning_id, title, remark="Plutôt en ligne de commande"):
    return client.post(f"/planning/{planning_id}/projet/{idea_id(title)}/affiner", data={"remarque": remark})


def test_refined_idea_takes_the_slots_and_the_old_one_remains(client, monkeypatch):
    prompts = fake_model(monkeypatch)
    planning_id = create_week(client)
    assert "Affiner" in client.get(f"/planning/{planning_id}").text

    page = refine(client, planning_id, "Radar de promos")

    assert "Radar de promos" in prompts[-1] and "Plutôt en ligne de commande" in prompts[-1]
    assert dev_titles() == {"Radar en console"}
    assert "Sans interface web." in page.text
    assert statuses()["Radar en console"] == "propose"
    assert statuses()["Radar de promos"] == "alternative"

    client.post(f"/planning/{planning_id}/projet/{idea_id('Radar de promos')}")
    assert dev_titles() == {"Radar de promos"}


def test_nothing_changes_when_the_model_fails(client, monkeypatch):
    fake_model(monkeypatch, fail=True)
    planning_id = create_week(client)

    page = refine(client, planning_id, "Radar de promos")

    assert "pas pu être affinée" in page.text
    assert dev_titles() == {"Radar de promos"} and len(statuses()) == 3
