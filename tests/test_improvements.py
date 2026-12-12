"""L'IA propose des améliorations des dépôts GitHub."""
import json

import httpx
import pytest

from app import models
from app.database import SessionLocal
from app.services import ai, github, improvements


def repo(name, **extra):
    return {
        "name": name, "full_name": f"moi/{name}", "html_url": f"https://github.com/moi/{name}",
        "owner": {"login": "moi"}, "language": "Python", "fork": False, "archived": False, **extra,
    }


@pytest.fixture
def account(client, monkeypatch):
    def get(url, params=None, headers=None, timeout=None):
        request = httpx.Request("GET", url)
        if url.endswith("/users/moi/repos"):
            body = [repo("planning-app"), repo("ludodex"), repo("copie", fork=True)]
            return httpx.Response(200, json=body, request=request)
        if url.endswith("/readme"):
            return httpx.Response(200, text="Un README.", request=request)
        if url.endswith("/issues"):
            body = [{"title": "Exporter en PDF"}, {"title": "Une PR", "pull_request": {}}]
            return httpx.Response(200, json=body, request=request)
        return httpx.Response(200, json=[{"name": "main.py"}], request=request)

    monkeypatch.setattr(github.httpx, "get", get)
    client.post("/projets/github", data={"github_compte": "https://github.com/moi"})


@pytest.fixture
def model(monkeypatch):
    prompts = []

    def answer(_system, user, schema=ai.PROJECT_SCHEMA):
        if "idees" not in schema["properties"]:
            raise ai.OllamaError("seules les idées sont simulées")
        prompts.append(user)
        count = schema["properties"]["idees"]["minItems"]
        first = user.splitlines()[0]
        if not first.startswith("Projet : "):
            titles = ["Radar de promos"] * count
        else:
            titles = ["Export PDF", "Mode sombre", "Rappels"][:count]
        return json.dumps({"idees": [{"titre": t, "description": "D."} for t in titles]})

    monkeypatch.setattr(ai, "call_ollama", answer)
    return prompts


def create_week(client, message=""):
    client.post("/api/skills/", json={"nom": "Python"})
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": message})
    with SessionLocal() as db:
        return db.query(models.GeneratedPlanning).one().id


def ideas():
    with SessionLocal() as db:
        return {i.titre: (i.statut, i.url) for i in db.query(models.ProjectIdea)}


def dev_blocks():
    with SessionLocal() as db:
        return [b for b in db.query(models.PlanningBlock) if b.categorie == models.ActivityCategory.PROJET_DEV]


def test_two_improvements_and_a_new_project(client, account, model):
    create_week(client)

    found = ideas()
    assert len(found) == 3 and found["Radar de promos"][1] is None
    assert {"planning-app : Export PDF", "ludodex : Export PDF"} < set(found)
    planned = next(title for title, (status, _) in found.items() if status == "propose")
    name = planned.split(" : ")[0]
    assert {b.titre for b in dev_blocks()} == {planned}
    assert f"https://github.com/moi/{name}" in dev_blocks()[0].description
    assert "- Exporter en PDF" in model[0] and "Une PR" not in model[0] and "Un README." in model[0]
    assert not any("copie" in prompt for prompt in model)
    assert "Voir le dépôt" in client.get("/projets").text


def test_a_named_repo_gets_all_the_ideas(client, account, model, monkeypatch):
    answer = ai.call_ollama
    monkeypatch.setattr(ai, "call_ollama", lambda system, user, schema=None: (
        "{}" if schema is not None and "repartition" in schema["properties"] else answer(system, user, schema)
    ))
    create_week(client, "Cette semaine je veux avancer sur planning app")

    assert set(ideas()) == {f"planning-app : {t}" for t in ("Export PDF", "Mode sombre", "Rappels")}


def test_github_down_keeps_new_projects(client, model):
    client.post("/projets/github", data={"github_compte": "moi"})  # le réseau est coupé
    planning_id = create_week(client)

    assert set(ideas()) == {"Radar de promos"}
    assert client.get(f"/planning/{planning_id}").status_code == 200


def test_no_account_means_no_request(client, model):
    create_week(client)
    assert set(ideas()) == {"Radar de promos"}


@pytest.mark.parametrize("text, expected", [
    ("moi", "moi"), ("@moi", "moi"), ("github.com/moi/planning-app", "moi"), ("a b", ""), ("../x", ""),
])
def test_account_name_is_cleaned(text, expected):
    assert github.clean_user(text) == expected


def test_already_proposed_improvement_is_dropped(account, model):
    target = github.list_repos("moi")[0]
    assert improvements.improve(target, [], "", ["planning-app : Export PDF"], 1) == []
