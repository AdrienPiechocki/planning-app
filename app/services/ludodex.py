"""Lecture de la bibliothèque de Ludodex (sa base SQLite, en lecture seule)."""
import sqlite3
from pathlib import Path

from app import models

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
