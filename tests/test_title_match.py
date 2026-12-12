"""Reconnaissance des titres cités dans le message, sans IA."""
import json

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai
from app.services.title_match import mentioned

LIBRARY = [
    "Serial Experiments Lain", "Berserk (1997)", "Outer Wilds", "Portal", "Portal 2",
    "Du mouvement de la Terre", "Cyberpunk Edgerunners", "Cyberpunk 2077", "L'Atelier des Sorciers",
]


@pytest.mark.parametrize("message, expected", [
    ("Je veux regarder Lain.", ["Serial Experiments Lain"]),
    ("je veux regarder lain", ["Serial Experiments Lain"]),
    ("Ce soir, Lain !", ["Serial Experiments Lain"]),
    ("Lain ou autre chose, peu importe", []),  # en tête de phrase, la majuscule ne prouve rien
    ("Un épisode de Berserk vendredi", ["Berserk (1997)"]),
    ("finir outer wilds", ["Outer Wilds"]),
    ("jouer à Portal 2", ["Portal 2"]),
    ("jouer à Cyberpunk", []),  # deux titres possibles : on ne devine pas
    ("continuer l'atelier des sorciers", ["L'Atelier des Sorciers"]),
    ("Je dois emballer les cadeaux et retourner la terre du jardin", []),
    ("Je ne veux pas regarder Lain", []),
    ("Je ne veux plus jouer à Portal", []),
    ("Pas de Berserk, mais je veux regarder Lain", ["Serial Experiments Lain"]),
])
def test_cited_titles(message, expected):
    assert mentioned(message, LIBRARY, title=lambda t: t) == expected


def test_title_missed_by_the_ai_is_still_scheduled(client, monkeypatch):
    lain = client.post("/api/media/", json={"titre": "Serial Experiments Lain", "type": "serie"}).json()
    client.post("/api/media/", json={"titre": "Dark", "type": "serie", "statut": "en_cours"})
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: json.dumps({
        "films_series": [], "resume": "Lain n'est pas dans ta bibliothèque.",
    }))

    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": "Je veux regarder Lain."})

    with SessionLocal() as db:
        week = db.query(models.WeeklyInput).one()
        assert json.loads(week.loisir_film_serie_media_ids) == [lain["id"]]
        assert week.resume == "Titres reconnus dans ta bibliothèque : Serial Experiments Lain."
        titles = {b.titre for b in db.query(models.PlanningBlock)}
        assert titles == {"Regarder Serial Experiments Lain"}


RANGER = ["Pokemon Ranger - Shadows of Almia", "Pokemon Ranger - Guardian Signs"]


@pytest.mark.parametrize("statuses, chosen, note", [
    (["en_cours", "a_faire"], 0, "j'ai pris « Pokemon Ranger - Shadows of Almia »"),
    (["a_faire", "a_faire"], None, "précise lequel"),
])
def test_a_series_name_picks_the_episode_in_progress(client, monkeypatch, statuses, chosen, note):
    ids = [
        client.post("/api/media/", json={"titre": t, "type": "jeu_video", "statut": s}).json()["id"]
        for t, s in zip(RANGER, statuses)
    ]
    catch = client.post("/api/media/", json={"titre": "The Big Catch: Tacklebox", "type": "jeu_video"}).json()
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: "{}")

    message = "Je voudrais jouer à Pokémon Ranger 2 et faire du speedrun sur The Big Catch."
    client.post("/semaine", data={"semaine_du": "2027-01-04", "message": message})

    with SessionLocal() as db:
        week = db.query(models.WeeklyInput).one()
        expected = {catch["id"]} | ({ids[chosen]} if chosen is not None else set())
        assert set(json.loads(week.loisir_jeu_media_ids)) == expected
        assert note in week.resume


def test_a_precise_title_is_not_a_series():
    cited = mentioned("jouer à Pokémon Ranger Guardian Signs", RANGER, title=lambda t: t)
    assert cited == ["Pokemon Ranger - Guardian Signs"]
