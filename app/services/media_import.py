"""Ajout ou mise à jour de la bibliothèque à partir d'une source externe."""
from sqlalchemy.orm import Session

from app import models

DEFAULT_DURATION = 90


def upsert_media(db: Session, source: str, entries: list[dict]) -> tuple[int, int]:
    """
    `entries` : {"external_id", "titre", "type", et au choix "statut", "duree", "url", "genres",
    "episodes"}. Le nombre d'épisodes ne remplit que des « séances restantes » vides.
    Un élément déjà importé (ou saisi à la main avec le même titre) est mis à jour,
    jamais dupliqué. Le statut ne recule pas : un « terminé » marqué ici le reste,
    sauf si la source dit « en cours ». La durée de la source ne remplace que la
    durée par défaut, pour ne pas écraser un réglage fait à la main, sauf si elle
    a été choisie par l'utilisateur dans la source ("duree_choisie").
    Retourne (nombre ajoutés, nombre déjà présents).
    """
    existing = db.query(models.MediaItem).all()
    by_id = {(m.source, m.external_id): m for m in existing if m.source}
    by_title = {(m.type, m.titre.casefold()): m for m in existing}
    added = updated = 0

    for entry in entries:
        titre = entry["titre"].strip()[:300]
        if not titre:
            continue
        external_id = entry["external_id"][:500]
        item = by_id.get((source, external_id)) or by_title.get((entry["type"], titre.casefold()))
        if item is None:
            item = models.MediaItem(
                titre=titre, type=entry["type"], statut=entry.get("statut") or models.MediaStatus.A_FAIRE,
                duree_session_minutes=entry.get("duree") or DEFAULT_DURATION,
            )
            db.add(item)
            added += 1
        else:
            updated += 1
            if entry.get("statut") in (models.MediaStatus.EN_COURS, models.MediaStatus.TERMINE):
                item.statut = entry["statut"]
            untouched = item.duree_session_minutes in (None, DEFAULT_DURATION)
            if entry.get("duree") and (untouched or entry.get("duree_choisie")):
                item.duree_session_minutes = entry["duree"]
        item.source, item.external_id = source, external_id
        item.url = entry.get("url") or item.url
        item.genres = entry.get("genres") or item.genres
        if item.sessions_restantes is None:
            item.sessions_restantes = entry.get("episodes")
        by_id[(source, external_id)] = item
        by_title[(item.type, titre.casefold())] = item

    db.commit()
    return added, updated
