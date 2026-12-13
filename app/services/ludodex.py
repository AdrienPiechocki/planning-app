"""Lecture de la bibliothèque de Ludodex (sa base SQLite, en lecture seule)."""
import logging
import sqlite3
import threading
from pathlib import Path

from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.services.media_import import upsert_media

logger = logging.getLogger(__name__)

STATUSES = {
    "en_cours": models.MediaStatus.EN_COURS,
    "termine": models.MediaStatus.TERMINE,
    "backlog": models.MediaStatus.A_FAIRE,
    "pause": models.MediaStatus.A_FAIRE,
}
LUDODEX_DEFAULT_SESSION = 30


class LudodexError(Exception):
    """Le fichier n'est pas une base Ludodex lisible."""


def read_games(path: Path, everything: bool = False) -> list[dict]:
    """
    Les jeux à importer. Sans `everything` : seulement ceux installés, en cours ou
    favoris. Les jeux masqués, retirés ou abandonnés sont toujours ignorés.
    """
    try:
        connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        try:
            rows = [dict(r) for r in connection.execute("SELECT * FROM games")]
        finally:
            connection.close()
    except sqlite3.Error as exc:
        raise LudodexError(f"Impossible de lire la base Ludodex : {exc}") from exc

    games: dict[str, dict] = {}
    for row in rows:
        status = STATUSES.get(row.get("status"))
        if status is None or row.get("hidden") or row.get("removed") or not row.get("name"):
            continue
        wanted = row.get("installed") or row.get("favorite") or status == models.MediaStatus.EN_COURS
        if not (everything or wanted):
            continue
        session = row.get("session_length")
        entry = {
            "external_id": f"{row.get('source')}:{row.get('ext_id')}",
            "titre": row["name"],
            "type": models.MediaType.JEU_VIDEO,
            "statut": status,
            # Genres de la boutique et tags personnels
            "genres": ",".join(filter(None, [row.get("tags"), row.get("store_tags")])),
            "duree": session or None,
            # Une valeur différente du défaut a été réglée à la main : elle fait foi.
            "duree_choisie": bool(session) and session != LUDODEX_DEFAULT_SESSION,
        }
        # Un même jeu possédé sur plusieurs boutiques n'est importé qu'une fois.
        key = row["name"].casefold()
        if key not in games or status == models.MediaStatus.EN_COURS:
            games[key] = entry
    return list(games.values())


_sync_lock = threading.Lock()
_synced_state: tuple | None = None


def _state(path: Path) -> tuple:
    """Change dès que Ludodex écrit dans sa base (ou dans son journal WAL)."""
    stats = [f.stat() for f in (path, path.with_name(path.name + "-wal")) if f.is_file()]
    return (str(path), *((s.st_mtime_ns, s.st_size) for s in stats))


def sync(db: Session) -> None:
    """
    Aligne la bibliothèque sur la base Ludodex locale, si elle a changé depuis la
    dernière fois. Les jeux masqués, retirés, abandonnés ou disparus de Ludodex
    sont retirés ; un jeu seulement désinstallé reste. Une base illisible ne
    bloque pas la page.
    """
    global _synced_state
    path = Path(settings.ludodex_db_path).expanduser()
    if not settings.ludodex_sync or not path.is_file():
        return
    with _sync_lock:
        state = _state(path)
        if state == _synced_state:
            return
        try:
            games = read_games(path)
            known = read_games(path, everything=True)
        except LudodexError as exc:
            logger.warning("%s", exc)
            return
        upsert_media(db, "ludodex", games)
        # Une base vide est plus probablement un accident qu'une bibliothèque vidée
        if known:
            ids = {g["external_id"] for g in known}
            titles = {g["titre"].strip()[:300].casefold() for g in known}
            for item in db.query(models.MediaItem).filter_by(source="ludodex"):
                if item.external_id not in ids and item.titre.casefold() not in titles:
                    db.delete(item)
            db.commit()
        _synced_state = state
