"""
Import des films et séries depuis un dossier Nextcloud (WebDAV).

Dans un dossier de films, chaque vidéo ou sous-dossier est un film. Dans un
dossier de séries, chaque sous-dossier est une série. Chaque élément garde un
lien qui l'ouvre dans Nextcloud.
"""
import re
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote, unquote, urlsplit

import httpx

from app import models
from app.config import settings

VIDEO_EXTENSIONS = (".mkv", ".mp4", ".avi", ".mov", ".m4v", ".webm", ".wmv", ".iso", ".ts")
NS = {"d": "DAV:", "oc": "http://owncloud.org/ns"}
PROPFIND_BODY = (
    '<?xml version="1.0"?><d:propfind xmlns:d="DAV:" xmlns:oc="http://owncloud.org/ns">'
    "<d:prop><d:resourcetype/><oc:fileid/></d:prop></d:propfind>"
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


def list_folder(link: str, media_type: models.MediaType) -> list[dict]:
    url, auth, token = _resolve(link)
    url = url.rstrip("/") + "/"
    try:
        response = httpx.request(
            "PROPFIND", url, auth=auth, content=PROPFIND_BODY,
            headers={"Depth": "1", "Content-Type": "application/xml"}, timeout=30,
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

    folder_path = unquote(urlsplit(url).path).rstrip("/")
    base = settings.nextcloud_url.rstrip("/")
    entries = []
    for node in root.findall("d:response", NS):
        href = unquote(node.findtext("d:href", "", NS)).rstrip("/")
        name = href.rsplit("/", 1)[-1]
        if urlsplit(href).path.rstrip("/") == folder_path or not name or name.startswith("."):
            continue
        is_folder = node.find(".//d:resourcetype/d:collection", NS) is not None
        is_video = name.lower().endswith(VIDEO_EXTENSIONS)
        if not (is_folder or (is_video and media_type == models.MediaType.FILM)):
            continue
        file_id = node.findtext(".//oc:fileid", "", NS)
        if token:
            link_url = f"{base}/s/{token}"
        elif file_id:
            link_url = f"{base}/f/{file_id}"
        else:
            link_url = ""
        entries.append({
            "external_id": file_id or href,
            "titre": clean_title(name),
            "type": media_type,
            "url": link_url,
        })
    return entries
