"""Demandes par genre, priorité aux demandes explicites et liens courts."""
import json
from types import SimpleNamespace

import pytest

from app import models
from app.database import SessionLocal
from app.services import ai
from app.services.genre_match import requested_genres
from app.web_templates import short_links

GAMES = [SimpleNamespace(genres=g) for g in (
    "3D Platformer,Platformer,3D,Singleplayer", "2D Platformer,Platformer,2D",
    "RPG,Open World,Adventure", "Horror,Puzzle", None,
)]


@pytest.mark.parametrize("message, expected", [
    ("Je veux jouer à un platformer 3D", ["3D Platformer"]),
    ("je veux jouer à un jeu de plateforme", ["Platformer"]),
    ("un jeu d'horreur ce soir", ["Horror"]),
    ("Je veux regarder un film d'horreur", []),  # pas une phrase qui parle de jouer
    ("Je ne veux pas jouer à un RPG", []),
])
def test_requested_genres(message, expected):
    assert requested_genres(message, GAMES) == expected


def add(titre, media_type, genres=None):
    with SessionLocal() as db:
        item = models.MediaItem(titre=titre, type=media_type, genres=genres)
        db.add(item)
        db.commit()
        return item.id


def test_explicit_requests_override_the_model(client, monkeypatch):
    """Cas réel : « un platformer 3D et regarder Lain » donnait Morrowind et The Slayers."""
    game, series = models.MediaType.JEU_VIDEO, models.MediaType.SERIE
    morrowind = add("The Elder Scrolls III: Morrowind", game, "RPG,Open World,3D")
    platformers = {add("Pseudoregalia", game, "3D Platformer,3D"), add("Tacklebox", game, "3D Platformer,3D")}
    lain = add("Serial Experiments Lain", series)
    slayers = add("The Slayers", series)
    monkeypatch.setattr(ai, "call_ollama", lambda *_args: json.dumps({
        "jeux": [morrowind], "films_series": [slayers, lain],
    }))

    client.post("/semaine", data={
        "semaine_du": "2027-01-04", "message": "Je veux jouer à un platformer 3D et regarder Lain.",
    })

    with SessionLocal() as db:
        week = db.query(models.WeeklyInput).one()
        assert set(json.loads(week.loisir_jeu_media_ids)) == platformers
        assert week.nombre_jeux == 1
        assert json.loads(week.loisir_film_serie_media_ids) == [lain]
        titles = {b.titre for b in db.query(models.PlanningBlock)}
    assert "Regarder Serial Experiments Lain" in titles
    assert len(titles & {"Jouer à Pseudoregalia", "Jouer à Tacklebox"}) == 1
    assert not titles & {"Regarder The Slayers", "Jouer à The Elder Scrolls III: Morrowind"}


def test_links_are_short_and_text_is_escaped():
    html = str(short_links('<b>note</b> — https://cloud.test/f/12'))

    assert "&lt;b&gt;" in html
    assert 'href="https://cloud.test/f/12"' in html and ">Ouvrir ↗</a>" in html
