"""Imports : Ludodex, dossiers Nextcloud et CV."""
import json
import sqlite3

import httpx
import pytest

from app import models
from app.database import SessionLocal
from app.services import ai, briefing, ludodex, nextcloud_media


def ludodex_db(path, games):
    connection = sqlite3.connect(path)
    connection.execute(
        "CREATE TABLE games (source TEXT, ext_id TEXT, name TEXT, status TEXT, session_length INTEGER,"
        " installed INTEGER, favorite INTEGER, hidden INTEGER, removed INTEGER)"
    )
    for i, game in enumerate(games):
        row = {"source": "steam", "ext_id": str(i), "status": "backlog", "session_length": 30,
               "installed": 0, "favorite": 0, "hidden": 0, "removed": 0, **game}
        connection.execute(f"INSERT INTO games ({','.join(row)}) VALUES ({','.join('?' * len(row))})", list(row.values()))
    connection.commit()
    connection.close()
    return path


GAMES = [
    {"name": "Installé", "installed": 1},
    {"name": "En cours", "status": "en_cours", "session_length": 45},
    {"name": "Au fond du backlog"},
    {"name": "Masqué", "installed": 1, "hidden": 1},
    {"name": "Abandonné", "installed": 1, "status": "abandonne"},
    {"name": "installé", "source": "heroic", "installed": 1},  # même jeu, autre boutique
]


def test_ludodex_selection(tmp_path):
    path = ludodex_db(tmp_path / "games.db", GAMES)

    assert sorted(g["titre"].casefold() for g in ludodex.read_games(path)) == ["en cours", "installé"]
    assert len(ludodex.read_games(path, everything=True)) == 3


def upload_ludodex(client, path):
    return client.post("/import/ludodex", files={"fichier": ("games.db", path.read_bytes())})


def test_ludodex_import_twice_does_not_duplicate(client, tmp_path):
    client.post("/api/media/", json={"titre": "En cours", "type": "jeu_video"})  # saisi à la main
    path = ludodex_db(tmp_path / "games.db", GAMES)

    assert upload_ludodex(client, path).status_code == 200
    assert upload_ludodex(client, path).status_code == 200

    media = {m["titre"].casefold(): m for m in client.get("/api/media/").json()}
    assert sorted(media) == ["en cours", "installé"]
    assert media["en cours"]["statut"] == "en_cours"


def test_not_a_ludodex_file(client):
    response = client.post("/import/ludodex", files={"fichier": ("games.db", b"n'importe quoi")})
    assert response.status_code == 400 and "Ludodex" in response.text


@pytest.mark.parametrize("filename, title", [
    ("Inception.2010.1080p.BluRay.mkv", "Inception (2010)"),
    ("Le Voyage de Chihiro (2001).mp4", "Le Voyage de Chihiro (2001)"),
    ("Dark", "Dark"),
    ("1917.mkv", "1917"),
])
def test_titles_are_cleaned(filename, title):
    assert nextcloud_media.clean_title(filename) == title


def dav_entry(href, file_id, folder=False):
    kind = "<d:collection/>" if folder else ""
    return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:resourcetype>{kind}</d:resourcetype>"
            f"<oc:fileid>{file_id}</oc:fileid></d:prop></d:propstat></d:response>")


@pytest.fixture
def nextcloud(monkeypatch):
    monkeypatch.setattr(nextcloud_media.settings, "nextcloud_url", "https://cloud.test")
    monkeypatch.setattr(nextcloud_media.settings, "nextcloud_username", "moi")
    monkeypatch.setattr(nextcloud_media.settings, "nextcloud_app_password", "secret")
    requests = []

    def request(method, url, **kwargs):
        requests.append((method, url, kwargs["auth"]))
        root = "/remote.php/dav/files/moi/Films/"
        body = ('<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                + dav_entry(root, 1, folder=True)
                + dav_entry(root + "Alien.1979.mkv", 2)
                + dav_entry(root + "Dune%20(2021)/", 3, folder=True)
                + dav_entry(root + "affiche.jpg", 4)
                + "</d:multistatus>")
        return httpx.Response(207, content=body.encode())

    monkeypatch.setattr(nextcloud_media.httpx, "request", request)
    return requests


@pytest.mark.parametrize("link", ["Films", "https://cloud.test/apps/files/files/1?dir=/Films"])
def test_nextcloud_folder_is_imported_with_links(client, nextcloud, link):
    response = client.post("/import/nextcloud", data={"films": link})

    assert response.status_code == 200, response.text
    assert nextcloud[0][:2] == ("PROPFIND", "https://cloud.test/remote.php/dav/files/moi/Films/")
    media = {m["titre"]: m["url"] for m in client.get("/api/media/").json()}
    assert media == {"Alien (1979)": "https://cloud.test/f/2", "Dune (2021)": "https://cloud.test/f/3"}


def test_credentials_never_leave_the_configured_server(client, nextcloud):
    response = client.post("/import/nextcloud", data={"films": "https://ailleurs.test/apps/files?dir=/Films"})

    assert response.status_code == 400
    assert nextcloud == []


def test_cv_skills_are_proposed_then_confirmed(client, monkeypatch):
    client.post("/api/skills/", json={"nom": "Python"})
    prompts = []

    def answer(_system, user, _schema):
        prompts.append(user)
        return json.dumps({"competences": [
            {"nom": "python", "niveau": "avancé"},
            {"nom": "Rust", "niveau": "débutant"},
            {"nom": "Docker", "niveau": "intermédiaire"},
        ]})

    monkeypatch.setattr(ai, "call_ollama", answer)
    page = client.post("/import/cv", files={"fichier": ("cv.txt", "Développeur Rust et Docker".encode())})

    assert "Développeur Rust" in prompts[0]
    assert "Rust" in page.text and "Docker" in page.text
    assert len(client.get("/api/skills/").json()) == 1  # rien d'enregistré avant validation

    client.post("/import/cv/confirm", data={
        "nom": ["Rust", "Docker"], "niveau": ["débutant", "intermédiaire"], "choix": ["0"],
    })
    assert sorted(s["nom"] for s in client.get("/api/skills/").json()) == ["Python", "Rust"]


@pytest.mark.parametrize("name, content", [("cv.pdf", b"pas un pdf"), ("cv.docx", b"x"), ("cv.txt", b"  ")])
def test_unreadable_cv(client, name, content):
    assert client.post("/import/cv", files={"fichier": (name, content)}).status_code == 400


def test_large_library_is_trimmed_for_the_ai(client):
    with SessionLocal() as db:
        db.add_all(models.MediaItem(titre=f"Jeu numéro {i}", type=models.MediaType.JEU_VIDEO) for i in range(300))
        db.add(models.MediaItem(titre="Outer Wilds", type=models.MediaType.JEU_VIDEO))
        db.commit()
        context = json.loads(briefing.build_context(db, "j'aimerais finir outer wilds"))

    assert len(context["jeux"]) == briefing.MAX_ITEMS
    assert context["jeux"][0]["titre"] == "Outer Wilds"
