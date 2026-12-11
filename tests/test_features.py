"""Projet dev (régénération, historique), week-end et synchronisation Nextcloud."""
import json

import pytest
from caldav.lib.error import NotFoundError

from app import models
from app.database import SessionLocal
from app.services import ai, nextcloud_service

MONDAY = "2027-01-04"


@pytest.fixture
def fake_ai(monkeypatch):
    """Une IA qui propose "Projet 1", "Projet 2"... et mémorise les prompts reçus."""
    prompts = []

    def answer(_system, user):
        prompts.append(user)
        return json.dumps({"titre": f"Projet {len(prompts)}", "description": "Une description."})

    monkeypatch.setattr(ai, "call_ollama", answer)
    return prompts


class FakeCalendar:
    def __init__(self):
        self.events = {}
        self.broken = False

    def save_event(self, ics):
        uid = next(line[4:] for line in ics.splitlines() if line.startswith("UID:"))
        self.events[uid] = ics

    def event_by_uid(self, uid):
        if self.broken:
            raise RuntimeError("serveur en panne")
        if uid not in self.events:
            raise NotFoundError(uid)
        calendar = self

        class Event:
            def delete(self):
                del calendar.events[uid]

        return Event()


@pytest.fixture
def calendar(monkeypatch):
    fake = FakeCalendar()
    monkeypatch.setattr(nextcloud_service, "_check_configured", lambda: None)
    monkeypatch.setattr(nextcloud_service, "get_caldav_client", lambda: None)
    monkeypatch.setattr(nextcloud_service, "get_or_create_calendar", lambda _client: fake)
    return fake


def add_library(client):
    client.post("/api/skills/", json={"nom": "Rust"})
    client.post("/api/media/", json={"titre": "Outer Wilds", "type": "jeu_video"})


def create_planning(client, **options):
    weekly = client.post("/api/weekly-inputs/", json={"semaine_du": MONDAY, **options})
    planning = client.post(f"/api/weekly-inputs/{weekly.json()['id']}/generate")
    assert planning.status_code == 201, planning.text
    return planning.json()


def by_category(planning, categorie):
    return [b for b in planning["blocks"] if b["categorie"] == categorie]


def slots(blocks):
    return sorted((b["id"], b["jour"], b["heure_debut"], b["heure_fin"]) for b in blocks)


def test_regenerate_project_leaves_the_rest_untouched(client, fake_ai):
    add_library(client)
    before = create_planning(client)
    assert by_category(before, "projet_dev")

    after = client.post(f"/api/plannings/{before['id']}/regenerate-project").json()

    assert by_category(after, "loisir") == by_category(before, "loisir")
    assert slots(by_category(after, "projet_dev")) == slots(by_category(before, "projet_dev"))
    assert {b["titre"] for b in by_category(after, "projet_dev")} == {"Projet 2"}


def test_history_is_kept_and_sent_to_the_ai(client, fake_ai):
    add_library(client)
    planning = create_planning(client)
    client.post(f"/planning/{planning['id']}/regenerate-project")

    assert "Projet 1" in fake_ai[1]
    with SessionLocal() as db:
        ideas = db.query(models.ProjectIdea).order_by(models.ProjectIdea.id).all()
        assert [(i.titre, i.statut) for i in ideas] == [("Projet 1", "ecarte"), ("Projet 2", "propose")]

    # L'historique survit à la suppression du planning
    assert client.post(f"/planning/{planning['id']}/delete", follow_redirects=False).status_code == 303
    with SessionLocal() as db:
        assert [i.planning_id for i in db.query(models.ProjectIdea)] == [None, None]
    assert "Projet 2" in client.get("/projets").text


def test_failed_regeneration_keeps_current_project(client, fake_ai, monkeypatch):
    add_library(client)
    before = create_planning(client)

    def down(*_args):
        raise ai.OllamaError("panne")

    monkeypatch.setattr(ai, "call_ollama", down)
    after = client.post(f"/api/plannings/{before['id']}/regenerate-project").json()

    assert by_category(after, "projet_dev") == by_category(before, "projet_dev")
    assert "Pas de nouvelle idée" in after["generation_warning"]


def test_project_status_can_be_updated(client, fake_ai):
    add_library(client)
    create_planning(client)
    with SessionLocal() as db:
        idea_id = db.query(models.ProjectIdea).one().id

    client.post(f"/projets/{idea_id}/status", data={"statut": "termine"})

    with SessionLocal() as db:
        assert db.query(models.ProjectIdea).one().statut == "termine"


@pytest.mark.parametrize("weekend, expected_days", [(False, 5), (True, 7)])
def test_weekend_is_optional(client, weekend, expected_days):
    add_library(client)
    planning = create_planning(client, inclure_weekend=weekend)

    assert len({b["jour"] for b in planning["blocks"]}) == expected_days
    assert ("Dimanche" in client.get(f"/planning/{planning['id']}").text) is weekend


def test_flexible_constraint_stays_on_weekdays(client):
    rc = client.post("/api/recurring-constraints/", json={
        "nom": "Recherche d'emploi", "heure_debut": "10:00", "heure_fin": "11:00",
    }).json()
    planning = create_planning(client, inclure_weekend=True, recurring_constraints_actives=json.dumps([rc["id"]]))

    assert len(by_category(planning, "imperatif_recurrent")) == 5


def test_resync_does_not_duplicate_events(client, calendar):
    add_library(client)
    planning = create_planning(client)
    client.post(f"/api/plannings/{planning['id']}/validate")
    count = len(calendar.events)
    assert count == len(planning["blocks"]) > 0

    assert client.post(f"/api/plannings/{planning['id']}/resync").status_code == 200
    assert len(calendar.events) == count


def test_resync_requires_a_validated_planning(client):
    planning = create_planning(client)
    assert client.post(f"/api/plannings/{planning['id']}/resync").status_code == 400


def test_deleting_a_planning_removes_its_events(client, calendar):
    add_library(client)
    planning = create_planning(client)
    client.post(f"/api/plannings/{planning['id']}/validate")

    client.post(f"/planning/{planning['id']}/delete")

    assert calendar.events == {}
    assert client.get(f"/api/plannings/{planning['id']}").status_code == 404


def test_planning_is_kept_if_events_cannot_be_deleted(client, calendar):
    add_library(client)
    planning = create_planning(client)
    client.post(f"/api/plannings/{planning['id']}/validate")
    calendar.broken = True

    page = client.post(f"/planning/{planning['id']}/delete")
    assert "Supprimer quand même" in page.text
    assert client.get(f"/api/plannings/{planning['id']}").status_code == 200

    client.post(f"/planning/{planning['id']}/delete", data={"force": "true"})
    assert client.get(f"/api/plannings/{planning['id']}").status_code == 404
