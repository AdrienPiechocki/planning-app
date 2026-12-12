"""L'IA propose des sorties de l'agenda : une au planning, les autres au choix."""
import json

import httpx
import pytest

from app import models
from app.database import SessionLocal
from app.services import ai, outing_ideas, paris_events


def record(number):
    return {
        "id": str(number), "title": f"Expo {number}", "url": f"https://www.paris.fr/e/{number}",
        "date_start": "2027-01-04T10:00:00+00:00", "date_end": "2027-01-10T18:00:00+00:00",
        "address_zipcode": "75011", "qfap_tags": "Expo", "lead_text": "Des images.",
    }


@pytest.fixture
def agenda(monkeypatch):
    def get(url, params, timeout):
        body = {"total_count": 8, "results": [record(n) for n in range(1, 9)]}
        return httpx.Response(200, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(paris_events.httpx, "get", get)


@pytest.fixture
def model(monkeypatch):
    """Choisit toujours les trois premiers événements de la liste reçue."""
    prompts = []

    def answer(_system, user, schema=None):
        if schema is not outing_ideas.SCHEMA:
            raise ai.OllamaError("seules les sorties sont simulées")
        prompts.append(user)
        return json.dumps({"sorties": [{"numero": n, "pourquoi": f"Raison {n}."} for n in (1, 2, 3)]})

    monkeypatch.setattr(ai, "call_ollama", answer)
    return prompts


def create_week(client, count="1"):
    client.post("/api/media/", json={"titre": "Hades", "type": "jeu_video"})
    client.post("/semaine", data={"semaine_du": "2027-01-04", "nombre_sorties": count})
    with SessionLocal() as db:
        return db.query(models.GeneratedPlanning).one().id


def ideas(status):
    with SessionLocal() as db:
        return {i.nom: i.id for i in db.query(models.OutingIdea).filter_by(statut=status)}


def trips():
    with SessionLocal() as db:
        return [b.titre for b in db.query(models.PlanningBlock).filter_by(categorie=models.ActivityCategory.SORTIE)]


def assert_no_overlap():
    with SessionLocal() as db:
        blocks = db.query(models.PlanningBlock).all()
    for i, a in enumerate(blocks):
        for b in blocks[i + 1:]:
            assert a.jour != b.jour or a.heure_fin <= b.heure_debut or a.heure_debut >= b.heure_fin


def test_first_idea_is_planned_and_two_remain(client, agenda, model):
    client.post("/projets/interets", data={"centres_interet": "la photo"})
    planning_id = create_week(client)

    (planned,) = ideas("propose")
    assert trips() == [f"Sortie : {planned}"]
    assert len(ideas("alternative")) == 2
    assert "- la photo" in model[0]
    page = client.get(f"/planning/{planning_id}").text
    assert "Autres idées de sorties" in page and "Raison 2." in page
    assert planned in client.get("/sorties").text
    assert client.get("/api/outings/").json() == []  # la liste personnelle n'est pas remplie toute seule


def test_another_idea_can_be_chosen(client, agenda, model):
    planning_id = create_week(client)
    name, idea_id = next(iter(ideas("alternative").items()))

    client.post(f"/planning/{planning_id}/sortie/{idea_id}")

    assert trips() == [f"Sortie : {name}"]
    assert set(ideas("propose")) == {name}
    assert len(ideas("alternative")) == 2
    assert_no_overlap()


def test_new_ideas_are_never_repeats(client, agenda, model):
    planning_id = create_week(client)
    before = {**ideas("propose"), **ideas("alternative")}

    client.post(f"/planning/{planning_id}/regenerate-outings")

    after = {**ideas("propose"), **ideas("alternative")}
    assert len(after) == 3 and not set(after) & set(before)
    assert trips() == [f"Sortie : {name}" for name in ideas("propose")]
    assert set(before) <= set(ideas("ecarte"))
    assert_no_overlap()


def test_no_outing_wanted_means_no_idea(client, agenda, model):
    create_week(client, "0")
    assert model == [] and trips() == []


def test_list_takes_over_when_the_model_fails(client, agenda):
    client.post("/api/outings/", json={"nom": "Louvre", "departement": "75"})
    create_week(client)

    assert trips() == ["Sortie : Louvre"]
    assert ideas("propose") == {}


def test_model_cannot_invent_events(monkeypatch):
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: json.dumps(
        {"sorties": [{"numero": 99, "pourquoi": "?"}, {"numero": 1, "pourquoi": "Ok."}]}))
    event = paris_events.to_event(record(5))

    assert [e["id"] for e in outing_ideas.choose([event], [])] == ["5"]
