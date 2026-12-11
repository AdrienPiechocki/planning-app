"""Compétences nommées dans le message sans être enregistrées."""
import json

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai
from app.services.skill_match import named_skills, requested_skills


@pytest.mark.parametrize("message, expected", [
    ("J'aimerais apprendre Rust.", ["Rust"]),
    ("je veux apprendre le rust cette semaine", ["rust"]),
    ("Un projet en Go, et du ménage", ["Go"]),
    ("Je veux me mettre à Unreal Engine", ["Unreal Engine"]),
    ("apprendre Rust et Zig", ["Rust", "Zig"]),
    ("pratiquer Node.js. Puis dormir.", ["Node.js"]),
    ("coder en C++ ce week-end", ["C++"]),
    ("Je ne veux pas apprendre Rust", []),
    ("Je veux apprendre à cuisiner", []),
    ("apprendre un nouveau langage", []),
    ("Je dois emballer les cadeaux de Noël", []),
])
def test_named_skills(message, expected):
    assert named_skills(message) == expected


def test_suggestions_of_the_model_are_checked_against_the_message():
    known = [models.SkillGoal(id=1, nom="C"), models.SkillGoal(id=2, nom="Python")]

    assert requested_skills("coder en C++ et regarder Lain", ["Lain", "Haskell"], known, ["Lain"]) == ([], ["C++"])
    assert requested_skills("apprendre le machine learning en Python", ["machine learning"], known) == (
        [2], ["machine learning"])


def test_unsaved_skill_drives_the_project(client, monkeypatch):
    client.post("/api/skills/", json={"nom": "Ollama"})
    prompts = []

    def answer(_system, user, schema=ai.PROJECT_SCHEMA):
        if schema is not ai.PROJECT_SCHEMA:
            return json.dumps({"competences": [1]})  # le modèle choisit autre chose
        prompts.append(user)
        return json.dumps({"titre": f"Projet numéro{len(prompts)} {'abcd' * len(prompts)}", "description": "D."})

    monkeypatch.setattr(ai, "call_ollama", answer)
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": "J'aimerais apprendre Rust."})
    with SessionLocal() as db:
        planning_id = db.query(models.GeneratedPlanning).one().id
    client.post(f"/planning/{planning_id}/regenerate-project")

    assert len(prompts) == 2
    assert all("Rust" in p and "Ollama" not in p for p in prompts)
    with SessionLocal() as db:
        assert [s.nom for s in db.query(models.SkillGoal)] == ["Ollama"]  # rien d'ajouté
        assert {i.sujets for i in db.query(models.ProjectIdea)} == {"Rust"}
