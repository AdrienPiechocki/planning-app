"""« Autre idée » doit donner une idée réellement différente."""
import json

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai

CHRISTMAS = "Ollama - Gestionnaire de cadeaux de Noël"


@pytest.mark.parametrize("title, expected", [
    ("Ollama - Assistant de planification de cadeaux de Noël", True),
    ("Ollama - Générateur de poèmes de Noël personnalisés", True),
    ("Ollama - Assistant de recettes", False),  # seuls les mots passe-partout sont communs
])
def test_similar_ideas(title, expected):
    assert ai.is_similar(title, [CHRISTMAS], "Ollama") is expected


def fake_model(monkeypatch, *titles, understood=None):
    """Répond au message de la semaine, puis propose les titres dans l'ordre (le dernier se répète)."""
    prompts, remaining = [], list(titles)

    def answer(_system, user, schema=ai.PROJECT_SCHEMA):
        if schema is not ai.PROJECT_SCHEMA:
            return json.dumps(understood or {})
        prompts.append(user)
        title = remaining.pop(0) if len(remaining) > 1 else remaining[0]
        return json.dumps({"titre": title, "description": "Description."})

    monkeypatch.setattr(ai, "call_ollama", answer)
    return prompts


def create_week(client, message):
    client.post("/api/skills/", json={"nom": "Ollama"})
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": message})
    with SessionLocal() as db:
        return db.query(models.GeneratedPlanning).one().id


def current_titles():
    with SessionLocal() as db:
        return {b.titre for b in db.query(models.PlanningBlock) if b.categorie == models.ActivityCategory.PROJET_DEV}


def test_a_chore_is_not_turned_into_a_project_idea(client, monkeypatch):
    prompts = fake_model(monkeypatch, CHRISTMAS, understood={"idee_projet": "Gérer les cadeaux de Noël"})
    create_week(client, "Je dois emballer les cadeaux de Noël. J'aimerais apprendre Rust.")

    with SessionLocal() as db:
        assert db.query(models.WeeklyInput).one().notes_projet_dev == ""
    assert "cadeaux" not in prompts[0]
    assert "thème" in prompts[0]


def test_another_idea_drops_the_first_request_and_rejects_lookalikes(client, monkeypatch):
    prompts = fake_model(monkeypatch, CHRISTMAS, understood={"idee_projet": "Gérer des cadeaux"})
    planning_id = create_week(client, "Je veux coder un projet pour gérer des cadeaux.")
    assert "Idée précise" in prompts[0]

    prompts = fake_model(monkeypatch, "Ollama - Poèmes de Noël", "Ollama - Carnet de recettes")
    client.post(f"/planning/{planning_id}/regenerate-project")

    assert len(prompts) == 2  # la première proposition, trop proche, a été refusée
    assert not any("Idée précise" in p for p in prompts)
    assert current_titles() == {"Ollama - Carnet de recettes"}


def test_planning_is_kept_when_nothing_new_comes_out(client, monkeypatch):
    fake_model(monkeypatch, CHRISTMAS)
    planning_id = create_week(client, "")

    prompts = fake_model(monkeypatch, CHRISTMAS)
    page = client.post(f"/planning/{planning_id}/regenerate-project")

    assert len(prompts) == ai.ATTEMPTS
    assert current_titles() == {CHRISTMAS}
    assert "Pas de nouvelle idée" in page.text
