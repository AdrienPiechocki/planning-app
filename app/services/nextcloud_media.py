"""
Import des films et séries depuis un dossier Nextcloud (WebDAV).

Les films et les séries ont chacun leur dossier, dont toute l'arborescence est
lue. Une vidéo posée à la racine est un titre ; une vidéo dans un sous-dossier
compte pour son dossier parent. Les dossiers de saison ou de bonus sont
traversés : "Dark/Saison 1/e01.mkv" donne la série "Dark". Chaque élément garde
un lien qui l'ouvre dans Nextcloud.

La durée de session d'un film est sa durée réelle ; celle d'une série, la durée
d'un épisode. Le nombre d'épisodes d'une série est celui de ses vidéos.
"""
import re
import statistics
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx

from app import models
from app.config import settings
from app.services.video_duration import duration_minutes

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".webm", ".wmv", ".iso", ".ts")
NS = {"d": "DAV:", "oc": "http://owncloud.org/ns"}
# Sous-dossiers qui ne sont pas un titre : on remonte au dossier du dessus.
SEASON_OR_EXTRAS = re.compile(
    r"^(?:(?:saison|season|s|disc|disque|cd|dvd)[ ._-]*\d{1,3}"
    r"|specials?|bonus|extras?|featurettes?|sample|subs?)$",
    re.IGNORECASE,
)
# "Dark - Saison 2" -> "Dark"
SEASON_SUFFIX = re.compile(r"[ ._-]+(?:(?:saison|season)[ ._-]*\d{1,3}|s\d{1,2})$", re.IGNORECASE)
EXTRAS = re.compile(r"^(?:bonus|extras?|featurettes?|sample|subs?)$", re.IGNORECASE)
# Un film découpé en plusieurs fichiers : "partie1", "CD 2"...
FILM_PART = re.compile(r"(?:part|partie|cd|disc|disque)[ ._-]*\d", re.IGNORECASE)
EPISODES_SAMPLED = 3
PARALLEL_READS = 6
MAX_FOLDERS = 3000  # garde-fou contre un dossier choisi trop haut
PROPFIND_BODY = (
    '<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    "<d:prop><d:resourcetype/><d:getcontentlength/><oc:fileid/></d:prop></d:propfind>"
)


class NextcloudFolderError(Exception):
    """Le dossier ne peut pas être lu."""


def _resolve(link: str) -> tuple[str, tuple[str, str], str | None]:
    """
    Traduit ce que l'utilisateur colle en (URL WebDAV, identifiants, jeton de partage).
    Accepte : un chemin ("Vidéos/Films"), l'adresse du dossier copiée depuis le
    navigateur (…/apps/files/…?dir=/Films) ou un lien de partage public (…/s/jeton).
    """
    base = settings.nextcloud_url.rstrip("/")
    if not base:
        raise NextcloudFolderError("Renseigne d'abord NEXTCLOUD_URL dans .env.")
    link = link.strip()
    path = link
    if link.startswith(("http://", "https://")):
        parts = urlsplit(link)
        # Les identifiants ne sont envoyés qu'à ton propre serveur.
        if parts.hostname != urlsplit(base).hostname:
            raise NextcloudFolderError("Ce lien ne pointe pas vers ton serveur Nextcloud.")
        share = re.search(r"/s/([A-Za-z0-9_-]+)/?$", parts.path)
        if share:
            token = share.group(1)
            subdir = parse_qs(parts.query).get("dir", [""])[0].strip("/")
            return f"{base}/public.php/webdav/{quote(subdir)}", (token, ""), token
        directory = parse_qs(parts.query).get("dir")
        if not directory:
            raise NextcloudFolderError("Lien non reconnu : ouvre le dossier dans Nextcloud et copie son adresse.")
        path = directory[0]
    if not (settings.nextcloud_username and settings.nextcloud_app_password):
        raise NextcloudFolderError("Renseigne NEXTCLOUD_USERNAME et NEXTCLOUD_APP_PASSWORD dans .env.")
    url = f"{base}/remote.php/dav/files/{quote(settings.nextcloud_username)}/{quote(path.strip('/'))}"
    return url, (settings.nextcloud_username, settings.nextcloud_app_password), None


def clean_title(filename: str) -> str:
    """ "Inception.2010.1080p.BluRay.mkv" -> "Inception (2010)" """
    name = filename
    if name.lower().endswith(VIDEO_EXTENSIONS):
        name = name.rsplit(".", 1)[0]
    if " " not in name:
        name = name.replace(".", " ").replace("_", " ")
    year = re.search(r"^(.+?)[\s(\[]+((?:19|20)\d{2})(?:[)\]\s]|$)", name)
    if year:
        return f"{year.group(1).strip(' -')} ({year.group(2)})"
    name = re.split(r"\b(?:2160p|1080p|720p|480p|bluray|web-?dl|webrip|hdtv|dvdrip|multi|vostfr)\b",
                    name, flags=re.IGNORECASE)[0]
    return name.strip(" -([") or filename


def _read_folder(client: httpx.Client, url: str) -> list[dict]:
    """Le contenu direct d'un dossier : [{"name", "path", "is_folder", "id", "size"}], et le dossier lui-même."""
    try:
        response = client.request(
            "PROPFIND", url, content=PROPFIND_BODY,
            headers={"Depth": "1", "Content-Type": "application/xml"},
        )
    except httpx.HTTPError as exc:
        raise NextcloudFolderError(f"Nextcloud injoignable : {exc}") from exc
    if response.status_code == 404:
        raise NextcloudFolderError("Dossier introuvable sur Nextcloud.")
    if response.status_code != 207:
        raise NextcloudFolderError(f"Nextcloud a répondu une erreur HTTP {response.status_code}.")
    try:
        root = ET.fromstring(response.content)
    except ET.ParseError as exc:
        raise NextcloudFolderError("Réponse de Nextcloud illisible.") from exc

    nodes = []
    for node in root.findall("d:response", NS):
        path = urlsplit(node.findtext("d:href", "", NS)).path.rstrip("/")
        nodes.append({
            "name": unquote(path.rsplit("/", 1)[-1]),
            "path": path,
            "is_folder": node.find(".//d:resourcetype/d:collection", NS) is not None,
            "id": node.findtext(".//oc:fileid", "", NS),
            "size": int(node.findtext(".//d:getcontentlength", "", NS) or 0),
        })
    return nodes


def _walk(client: httpx.Client, root_url: str):
    """
    Parcourt l'arborescence et produit (vidéo, dossiers parents sous la racine).
    Un dossier est lu à la fois : Nextcloud refuse en général de tout lister d'un coup.
    """
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(root_url))
    to_read = [(root_url, [])]
    read = 0
    while to_read:
        url, parents = to_read.pop()
        read += 1
        if read > MAX_FOLDERS:
            raise NextcloudFolderError(f"Plus de {MAX_FOLDERS} dossiers : choisis un dossier plus précis.")
        here = unquote(urlsplit(url).path).rstrip("/")
        for node in _read_folder(client, url):
            if unquote(node["path"]) == here or not node["name"] or node["name"].startswith("."):
                continue
            if node["is_folder"]:
                # Seul le chemin est repris : les identifiants restent sur le même serveur.
                to_read.append((f"{origin}{node['path']}/", [*parents, node]))
            elif node["name"].lower().endswith(VIDEO_EXTENSIONS):
                yield node, parents


def _title_duration(client: httpx.Client, origin: str, videos: list[dict], media_type) -> int | None:
    """La durée d'une session : le film entier, ou un épisode typique de la série."""
    def read(video):
        return duration_minutes(client, origin + video["path"], video["size"])

    main = [v for v in videos if not v["extra"]] or videos
    main.sort(key=lambda v: v["path"])
    if media_type == models.MediaType.FILM:
        if len(main) > 1 and all(FILM_PART.search(v["name"]) for v in main):
            parts = [read(v) for v in main]
            return sum(parts) if all(parts) else None
        return read(max(main, key=lambda v: v["size"]))  # le plus gros fichier est le film
    # Quelques épisodes répartis sur la série suffisent.
    step = max(1, len(main) // EPISODES_SAMPLED)
    found = [d for d in map(read, main[::step][:EPISODES_SAMPLED]) if d]
    return round(statistics.median(found)) if found else None


def list_folder(link: str, media_type: models.MediaType, already_measured: frozenset = frozenset()) -> list[dict]:
    """
    Les titres du dossier. La durée n'est pas relue pour les identifiants de
    `already_measured`, ce qui rend les imports suivants bien plus rapides.
    """
    url, auth, token = _resolve(link)
    url = url.rstrip("/") + "/"
    base = settings.nextcloud_url.rstrip("/")
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(url))
    titles: dict[str, dict] = {}
    videos: dict[str, list[dict]] = {}

    with httpx.Client(auth=auth, timeout=30) as client:
        for video, parents in _walk(client, url):
            folders = list(parents)
            while len(folders) > 1 and SEASON_OR_EXTRAS.match(folders[-1]["name"]):
                folders.pop()
            item = folders[-1] if folders else video
            extra = any(EXTRAS.match(f["name"]) for f in parents[len(folders):])
            videos.setdefault(item["path"], []).append({**video, "extra": extra})
            if item["path"] in titles:
                continue
            title = clean_title(item["name"])
            if media_type == models.MediaType.SERIE:
                title = SEASON_SUFFIX.sub("", title) or title
            if token:
                link_url = f"{base}/s/{token}"
            elif item["id"]:
                link_url = f"{base}/f/{item['id']}"
            else:
                link_url = ""
            titles[item["path"]] = {
                "external_id": item["id"] or item["path"],
                "titre": title,
                "type": media_type,
                "url": link_url,
            }

        to_measure = [path for path, t in titles.items() if t["external_id"] not in already_measured]
        with ThreadPoolExecutor(PARALLEL_READS) as pool:
            durations = pool.map(lambda path: _title_duration(client, origin, videos[path], media_type), to_measure)
            for path, minutes in zip(to_measure, durations):
                titles[path]["duree"] = minutes

    if media_type == models.MediaType.SERIE:
        for path, title in titles.items():
            title["episodes"] = sum(not v["extra"] for v in videos[path]) or len(videos[path])
    return sorted(titles.values(), key=lambda t: t["titre"].casefold())
