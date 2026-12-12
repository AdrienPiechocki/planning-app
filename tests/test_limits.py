"""« Pas plus d'une heure par jour » est respecté."""
from collections import defaultdict
from types import SimpleNamespace

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai
from app.services.limit_match import requested_limits

LIBRARY = [SimpleNamespace(id=1, titre="Serial Experiments Lain"), SimpleNamespace(id=2, titre="Outer Wilds")]


@pytest.mark.parametrize("message, expected", [
    ("J'aimerais regarder Lain mais pas plus d'une heure par jour", [{"media_id": 1, "minutes": 60}]),
    ("Je veux regarder Lain, pas plus d'un épisode par soir", [{"media_id": 1, "episodes": 1}]),
    ("jouer à Outer Wilds 1h30 max par jour et regarder Lain", [{"media_id": 2, "minutes": 90}]),
    ("Regarder Lain. Pas plus de 45 minutes par jour.", [{"media_id": 1, "minutes": 45}]),
    ("Pas plus de 2 heures de jeu par jour", [{"activite": "jeu", "minutes": 120}]),
    ("Au maximum une demi-heure par jour pour le projet", []),  # la cible vient après : non comprise
    ("Coder au plus une heure et demie par jour", [{"activite": "projet_dev", "minutes": 90}]),
    ("Je dois passer une heure par jour à chercher un emploi", []),
])
def test_limits_found(message, expected):
    assert requested_limits(message, LIBRARY) == expected


def minutes_per_day(title):
    totals = defaultdict(int)
    with SessionLocal() as db:
        for b in db.query(models.PlanningBlock):
            if title in b.titre:
                totals[b.jour] += (b.heure_fin.hour - b.heure_debut.hour) * 60 + b.heure_fin.minute - b.heure_debut.minute
    return totals


@pytest.mark.parametrize("kind, session, expected", [("serie", 24, 48), ("jeu_video", 90, 60)])
def test_daily_limit_is_respected(client, monkeypatch, kind, session, expected):
    client.post("/api/media/", json={"titre": "Serial Experiments Lain", "type": kind,
                                     "duree_session_minutes": session})
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: "{}")
    verb = "jouer à" if kind == "jeu_video" else "regarder"

    client.post("/semaine", data={"semaine_du": "2027-01-04",
                                  "message": f"J'aimerais {verb} Lain pas plus d'une heure par jour"})

    totals = minutes_per_day("Lain")
    assert len(totals) == 5 and set(totals.values()) == {expected}
