"""Choses à faire citées dans le message."""
import json
from datetime import time

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai
from app.services.task_match import requested_tasks


@pytest.mark.parametrize("message, expected", [
    ("Je dois emballer les cadeaux de Noël. Je veux jouer.", ["Emballer les cadeaux de Noël"]),
    ("il faut que je range le garage cette semaine", ["Range le garage"]),
    ("Faut appeler la banque, et je dois faire les courses", ["Appeler la banque", "Faire les courses"]),
    ("N'oublie pas de poster le colis", ["Poster le colis"]),
    ("Je dois voir le médecin mardi à 14h", []),  # un rendez-vous
    ("Je dois regarder Lain", []),  # un loisir
    ("Je dois apprendre Rust", []),  # le projet
    ("Il faut du temps", []),
    ("Je ne dois pas travailler", []),
])
def test_tasks_found(message, expected):
    assert [t["nom"] for t in requested_tasks(message)] == expected


def test_day_moment_and_duration():
    [task] = requested_tasks("Je dois emballer les cadeaux samedi matin pendant 2h")
    assert task == {"nom": "Emballer les cadeaux", "duree": 120, "jour": "samedi", "moment": "matin", "avant": None}


def send(client, monkeypatch, message, understood=None):
    def answer(_system, _user, schema=ai.PROJECT_SCHEMA):
        if schema is ai.PROJECT_SCHEMA:
            raise ai.OllamaError("pas de projet")
        return json.dumps(understood or {})

    monkeypatch.setattr(ai, "call_ollama", answer)
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": message})


def task_blocks():
    with SessionLocal() as db:
        return [b for b in db.query(models.PlanningBlock) if "cadeaux" in b.titre]


def test_task_gets_one_slot_that_survives_regeneration(client, monkeypatch):
    client.post("/api/media/", json={"titre": "Jeu", "type": "jeu_video"})
    send(client, monkeypatch, "Je dois emballer les cadeaux de Noël.",
         {"imperatifs_exceptionnels": [{"nom": "Emballer des cadeaux", "jour": "lundi"}]})

    [block] = task_blocks()
    assert (block.titre, block.heure_debut, block.heure_fin) == ("Emballer les cadeaux de Noël", time(10), time(11))
    with SessionLocal() as db:
        planning_id = db.query(models.GeneratedPlanning).one().id
        others = [b for b in db.query(models.PlanningBlock) if b.jour == block.jour and b.id != block.id]
    assert all(b.heure_debut >= block.heure_fin for b in others)

    client.post(f"/planning/{planning_id}/regenerate")
    assert len(task_blocks()) == 1


def test_task_on_the_weekend(client, monkeypatch):
    send(client, monkeypatch, "Je dois emballer les cadeaux samedi après-midi")

    [block] = task_blocks()
    assert block.jour.weekday() == 5
    assert block.heure_debut >= time(12, 30)


@pytest.mark.parametrize("message, limit", [
    ("Je dois emballer les cadeaux avant le week-end", "samedi"),
    ("Je dois emballer les cadeaux, à faire avant le week-end.", "samedi"),
    ("Je dois emballer les cadeaux. À faire avant ce weekend", "samedi"),
    ("Je dois emballer les cadeaux, j'aimerais le faire en début de semaine.", "jeudi"),
    ("Je dois emballer les cadeaux. Je dois absolument le faire avant vendredi.", "vendredi"),
])
def test_deadline(message, limit):
    [task] = requested_tasks(message)
    assert (task["jour"], task["avant"]) == (None, limit)
    assert task["nom"].startswith("Emballer les cadeaux")


def test_a_later_sentence_about_something_else_is_ignored():
    [task] = requested_tasks("Je dois emballer les cadeaux. Je veux voir un film avant samedi.")
    assert task["avant"] is None


def test_task_due_before_the_weekend_stays_in_the_week(client, monkeypatch):
    send(client, monkeypatch, "Je dois emballer les cadeaux avant le week-end. Samedi je veux jouer.",
         {"inclure_weekend": True})

    [block] = task_blocks()
    assert block.jour.weekday() < 5
