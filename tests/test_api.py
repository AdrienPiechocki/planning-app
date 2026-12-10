"""Tests de l'API JSON : bibliothèque et cycle de vie d'un planning."""

MONDAY = "2027-01-04"


def _create_planning(client):
    weekly = client.post("/api/weekly-inputs/", json={
        "semaine_du": MONDAY,
        "exceptional_constraints": [
            {"nom": "Entretien", "jour": MONDAY, "heure_debut": "14:00", "heure_fin": "15:00"},
        ],
    })
    assert weekly.status_code == 201, weekly.text
    planning = client.post(f"/api/weekly-inputs/{weekly.json()['id']}/generate")
    assert planning.status_code == 201, planning.text
    return planning.json()


def test_health(client):
    assert client.get("/api/health").json() == {"status": "ok"}


def test_media_crud(client):
    created = client.post("/api/media/", json={"titre": "Outer Wilds", "type": "jeu_video"})
    assert created.status_code == 201, created.text
    media_id = created.json()["id"]

    updated = client.patch(f"/api/media/{media_id}", json={
        "titre": "Outer Wilds", "type": "jeu_video", "statut": "en_cours",
    })
    assert updated.json()["statut"] == "en_cours"

    assert client.delete(f"/api/media/{media_id}").status_code == 204
    assert client.get("/api/media/").json() == []


def test_invalid_payload_is_rejected(client):
    assert client.post("/api/media/", json={"titre": "X", "type": "inconnu"}).status_code == 422


def test_planning_keeps_constraints_when_llm_is_down(client):
    planning = _create_planning(client)
    assert planning["statut"] == "brouillon"
    assert "Entretien" in [b["titre"] for b in planning["blocks"]]


def test_cannot_generate_twice(client):
    planning = _create_planning(client)
    again = client.post(f"/api/weekly-inputs/{planning['weekly_input_id']}/generate")
    assert again.status_code == 400


def test_validated_planning_is_locked(client):
    planning = _create_planning(client)
    validated = client.post(f"/api/plannings/{planning['id']}/validate")
    assert validated.json()["statut"] == "valide"

    block = {"jour": MONDAY, "titre": "Trop tard", "categorie": "loisir"}
    assert client.post(f"/api/plannings/{planning['id']}/blocks", json=block).status_code == 400


def test_unknown_planning_returns_404(client):
    assert client.get("/api/plannings/999").status_code == 404


def test_delete_planning_with_sync_logs(client):
    """Régression : les journaux de synchro doivent partir avec le planning."""
    from app import models
    from app.database import SessionLocal

    planning = _create_planning(client)
    with SessionLocal() as db:
        db.add(models.SyncLog(planning_id=planning["id"], cible="calendar", succes=True))
        db.commit()

    response = client.post(f"/planning/{planning['id']}/delete", follow_redirects=False)
    assert response.status_code == 303
    with SessionLocal() as db:
        assert db.query(models.SyncLog).count() == 0
