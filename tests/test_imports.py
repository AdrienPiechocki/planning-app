"""Imports : Ludodex, dossiers Nextcloud et CV."""
import json
import sqlite3
from urllib.parse import quote, unquote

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


ROOT = "/remote.php/dav/files/moi/Videos"
# Chemins relatifs au dossier choisi ; ceux qui finissent par "/" sont des dossiers.
TREE = [
    "Alien.1979.mkv",
    "affiche.jpg",
    "Dune (2021)/", "Dune (2021)/dune.mkv", "Dune (2021)/Bonus/", "Dune (2021)/Bonus/making-of.mp4",
    "SF/", "SF/Solaris (1972)/", "SF/Solaris (1972)/partie1.mkv", "SF/Solaris (1972)/partie2.mkv",
    "Dark/", "Dark/Saison 1/", "Dark/Saison 1/e01.mkv", "Dark/Saison 1/e02.mkv",
    "Dark/Saison 2/", "Dark/Saison 2/e01.mkv",
    "Vide/",
]


def dav_response(path, file_id, folder):
    kind = "<d:collection/>" if folder else ""
    href = quote(f"{ROOT}/{path}".rstrip("/")) + ("/" if folder else "")
    return (f"<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:resourcetype>{kind}</d:resourcetype>"
            f"<oc:fileid>{file_id}</oc:fileid></d:prop></d:propstat></d:response>")


def file_id(path):
    return TREE.index(path) + 10


DURATIONS = {  # en minutes
    "Alien.1979.mkv": 117,
    "Dune (2021)/dune.mkv": 155,
    "Dune (2021)/Bonus/making-of.mp4": 12,
    "SF/Solaris (1972)/partie1.mkv": 80,
    "SF/Solaris (1972)/partie2.mkv": 87,
    "Dark/Saison 1/e01.mkv": 52,
    "Dark/Saison 1/e02.mkv": 48,
    "Dark/Saison 2/e01.mkv": 55,
}
measured = []  # les vidéos dont la durée a été demandée


@pytest.fixture
def nextcloud(monkeypatch):
    """Un faux serveur WebDAV qui, comme Nextcloud, ne liste qu'un niveau à la fois."""
    monkeypatch.setattr(nextcloud_media.settings, "nextcloud_url", "https://cloud.test")
    monkeypatch.setattr(nextcloud_media.settings, "nextcloud_username", "moi")
    monkeypatch.setattr(nextcloud_media.settings, "nextcloud_app_password", "secret")
    requests = []

    def handle(request):
        requests.append((request.method, str(request.url)))
        assert request.headers["depth"] == "1"
        folder = unquote(request.url.path).removeprefix(ROOT).strip("/")
        prefix = f"{folder}/" if folder else ""
        children = [p for p in TREE if p.startswith(prefix) and p != prefix
                    and "/" not in p[len(prefix):].rstrip("/")]
        body = ('<d:multistatus xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
                + dav_response(folder, 1, True)
                + "".join(dav_response(p.rstrip("/"), file_id(p), p.endswith("/")) for p in children)
                + "</d:multistatus>")
        return httpx.Response(207, content=body.encode())

    def duration(_client, url, _size):
        path = unquote(httpx.URL(url).path).removeprefix(ROOT + "/")
        measured.append(path)
        return DURATIONS.get(path)

    measured.clear()
    monkeypatch.setattr(nextcloud_media, "duration_minutes", duration)

    real_client = httpx.Client
    monkeypatch.setattr(
        nextcloud_media.httpx, "Client",
        lambda **kwargs: real_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    return requests


def titles(media_type):
    return {e["titre"]: e["url"] for e in nextcloud_media.list_folder("Videos", media_type)}


def link(path):
    return f"https://cloud.test/f/{file_id(path)}"


def test_whole_tree_is_read(nextcloud):
    assert titles(models.MediaType.FILM) == {
        "Alien (1979)": link("Alien.1979.mkv"),  # vidéo à la racine
        "Dune (2021)": link("Dune (2021)/"),  # le dossier, bonus compris
        "Solaris (1972)": link("SF/Solaris (1972)/"),  # dossier parent, pas "SF"
        "Dark": link("Dark/"),  # les saisons sont rattachées à leur série
    }


@pytest.mark.parametrize("folder_link", ["Videos", "https://cloud.test/apps/files/files/1?dir=/Videos"])
def test_films_and_series_folders_are_imported_with_links(client, nextcloud, folder_link):
    response = client.post("/import/nextcloud", data={"series": folder_link})

    assert response.status_code == 200, response.text
    assert nextcloud[0] == ("PROPFIND", "https://cloud.test/remote.php/dav/files/moi/Videos/")
    media = client.get("/api/media/").json()
    assert {m["type"] for m in media} == {"serie"}
    assert {m["titre"] for m in media} >= {"Dark", "Dune (2021)"}

    client.post("/import/nextcloud", data={"series": folder_link})
    assert len(client.get("/api/media/").json()) == len(media)


def durations(client):
    return {m["titre"]: m["duree_session_minutes"] for m in client.get("/api/media/").json()}


def test_film_duration_is_the_real_one(client, nextcloud):
    client.post("/import/nextcloud", data={"films": "Videos"})

    found = durations(client)
    assert found["Alien (1979)"] == 117
    assert found["Dune (2021)"] == 155  # le bonus ne compte pas
    assert found["Solaris (1972)"] == 167  # les deux parties


def test_series_duration_is_one_episode(client, nextcloud):
    client.post("/import/nextcloud", data={"series": "Videos"})
    assert durations(client)["Dark"] == 52


def test_series_episodes_are_counted(client, nextcloud):
    client.post("/import/nextcloud", data={"series": "Videos"})

    episodes = {m["titre"]: m["sessions_restantes"] for m in client.get("/api/media/").json()}
    assert episodes["Dark"] == 3  # les deux saisons


def test_reimport_fills_defaults_but_keeps_manual_changes(client, nextcloud):
    client.post("/api/media/", json={"titre": "Alien (1979)", "type": "film"})  # 90 par défaut
    client.post("/api/media/", json={"titre": "Dune (2021)", "type": "film", "duree_session_minutes": 60})

    client.post("/import/nextcloud", data={"films": "Videos"})
    assert (durations(client)["Alien (1979)"], durations(client)["Dune (2021)"]) == (117, 60)

    measured.clear()
    client.post("/import/nextcloud", data={"films": "Videos"})
    assert "Alien.1979.mkv" not in measured  # déjà connue : pas relue


def test_unreadable_duration_is_reported(client, nextcloud, monkeypatch):
    monkeypatch.setattr(nextcloud_media, "duration_minutes", lambda *_: None)
    page = client.post("/import/nextcloud", data={"films": "Videos"})

    assert "Durée illisible" in page.text
    assert set(durations(client).values()) == {90}


def test_ludodex_session_length_is_used(client, tmp_path):
    client.post("/api/media/", json={"titre": "Installé", "type": "jeu_video"})  # ancien import à 90

    upload_ludodex(client, ludodex_db(tmp_path / "games.db", GAMES))

    found = {title.casefold(): minutes for title, minutes in durations(client).items()}
    assert found == {"installé": 30, "en cours": 45}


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


def test_ludodex_sync_follows_the_database(client, tmp_path, monkeypatch):
    path = ludodex_db(tmp_path / "games.db", GAMES)
    monkeypatch.setattr(ludodex.settings, "ludodex_db_path", str(path))
    monkeypatch.setattr(ludodex.settings, "ludodex_sync", True)

    def titles():
        assert client.get("/media").status_code == 200
        with SessionLocal() as db:
            return sorted(m.titre.casefold() for m in db.query(models.MediaItem))

    assert titles() == ["en cours", "installé"]

    connection = sqlite3.connect(path)
    connection.execute("UPDATE games SET hidden = 1 WHERE name = 'En cours'")
    connection.execute("UPDATE games SET installed = 0 WHERE name LIKE 'install%'")
    connection.execute("UPDATE games SET installed = 1 WHERE name = 'Au fond du backlog'")
    connection.commit()
    connection.close()
    # Le jeu masqué disparaît, le désinstallé reste
    assert titles() == ["au fond du backlog", "installé"]
