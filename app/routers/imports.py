"""Pages d'import (Ludodex, Nextcloud, CV) et agenda « Que faire à Paris »."""
import tempfile
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse
from sqlalchemy.orm import Session

from app import models
from app.config import settings
from app.database import get_db
from app.services import ai, cv, ludodex, nextcloud_media, paris_events
from app.services.media_import import DEFAULT_DURATION, upsert_media
from app.utils import next_monday
from app.web_templates import templates

router = APIRouter(include_in_schema=False)

MAX_DB_BYTES = 100 * 1024 * 1024
MAX_CV_BYTES = 10 * 1024 * 1024


def _import_page(request: Request, *, success: str = "", error: str = "", found: list | None = None):
    local_db = Path(settings.ludodex_db_path).expanduser()
    return templates.TemplateResponse(request, "import.html", {
        "active": "import",
        "success": success,
        "error": error,
        "found_skills": found,
        "levels": cv.LEVELS,
        "local_ludodex": str(local_db) if local_db.is_file() else "",
    }, status_code=400 if error else 200)


def _report(added: int, updated: int) -> str:
    return f"{added} ajouté(s), {updated} déjà présent(s) mis à jour."


@router.get("/import", response_class=HTMLResponse)
def import_page(request: Request):
    return _import_page(request)


# ---------- Ludodex ----------
@router.post("/import/ludodex", response_class=HTMLResponse)
def import_ludodex(
    request: Request,
    fichier: UploadFile | None = File(None),
    tout: bool = Form(False),
    db: Session = Depends(get_db),
):
    try:
        if fichier and fichier.filename:
            content = fichier.file.read(MAX_DB_BYTES + 1)
            if len(content) > MAX_DB_BYTES:
                return _import_page(request, error="Fichier trop volumineux.")
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / "games.db"
                path.write_bytes(content)
                games = ludodex.read_games(path, everything=tout)
        else:
            path = Path(settings.ludodex_db_path).expanduser()
            if not path.is_file():
                return _import_page(request, error="Choisis le fichier games.db de Ludodex.")
            games = ludodex.read_games(path, everything=tout)
    except ludodex.LudodexError as exc:
        return _import_page(request, error=str(exc))
    return _import_page(request, success=f"Jeux Ludodex : {_report(*upsert_media(db, 'ludodex', games))}")


# ---------- Films et séries sur Nextcloud ----------
@router.post("/import/nextcloud", response_class=HTMLResponse)
def import_nextcloud(
    request: Request,
    films: str = Form(""),
    series: str = Form(""),
    db: Session = Depends(get_db),
):
    folders = [(films, models.MediaType.FILM), (series, models.MediaType.SERIE)]
    if not any(link.strip() for link, _ in folders):
        return _import_page(request, error="Indique au moins un dossier.")
    measured = frozenset(
        m.external_id for m in db.query(models.MediaItem).filter_by(source="nextcloud")
        if m.duree_session_minutes != DEFAULT_DURATION
    )
    try:
        entries = [
            entry for link, media_type in folders if link.strip()
            for entry in nextcloud_media.list_folder(link, media_type, measured)
        ]
    except nextcloud_media.NextcloudFolderError as exc:
        return _import_page(request, error=str(exc))
    message = f"Films et séries : {_report(*upsert_media(db, 'nextcloud', entries))}"
    unread = sum(1 for e in entries if "duree" in e and not e["duree"])
    if unread:
        message += f" Durée illisible pour {unread} titre(s), laissée telle quelle."
    return _import_page(request, success=message)


# ---------- Compétences depuis un CV ----------
@router.post("/import/cv", response_class=HTMLResponse)
def import_cv(request: Request, fichier: UploadFile = File(...), db: Session = Depends(get_db)):
    """Lit le CV et propose des compétences : rien n'est enregistré à ce stade."""
    content = fichier.file.read(MAX_CV_BYTES + 1)
    if len(content) > MAX_CV_BYTES:
        return _import_page(request, error="Fichier trop volumineux.")
    try:
        skills = cv.extract_skills(cv.extract_text(fichier.filename or "", content))
    except cv.CVError as exc:
        return _import_page(request, error=str(exc))
    except ai.OllamaError as exc:
        return _import_page(request, error=f"L'IA n'a pas pu lire le CV : {exc}")

    known = {s.nom.casefold() for s in db.query(models.SkillGoal)}
    new = [s for s in skills if s["nom"].casefold() not in known]
    if not new:
        return _import_page(request, success="Aucune nouvelle compétence trouvée dans ce CV.")
    return _import_page(request, found=new)


@router.post("/import/cv/confirm", response_class=HTMLResponse)
async def import_cv_confirm(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    names, levels = form.getlist("nom"), form.getlist("niveau")
    known = {s.nom.casefold() for s in db.query(models.SkillGoal)}
    added = 0
    for raw_index in form.getlist("choix"):
        try:
            name, level = names[int(raw_index)].strip()[:150], levels[int(raw_index)]
        except (ValueError, IndexError):
            continue
        if name and name.casefold() not in known:
            db.add(models.SkillGoal(nom=name, niveau_actuel=level if level in cv.LEVELS else None))
            known.add(name.casefold())
            added += 1
    db.commit()
    return _import_page(request, success=f"{added} compétence(s) ajoutée(s).")


# ---------- Agenda « Que faire à Paris » ----------
@router.get("/sorties/agenda", response_class=HTMLResponse)
def agenda(
    request: Request,
    semaine: str = "",
    q: str = "",
    categorie: str = "",
    gratuit: bool = False,
    page: int = 1,
    db: Session = Depends(get_db),
):
    try:
        week = date.fromisoformat(semaine)
    except ValueError:
        week = next_monday()
    page = max(page, 1)
    result, error = {"events": [], "total": 0, "has_next": False}, ""
    try:
        result = paris_events.search(week, q, categorie, gratuit, page)
    except paris_events.AgendaError as exc:
        error = str(exc)

    filters = {"semaine": week.isoformat(), "q": q, "categorie": categorie}
    if gratuit:
        filters["gratuit"] = "true"
    added = {o.source_id for o in db.query(models.Outing) if o.source_id}
    return templates.TemplateResponse(request, "agenda.html", {
        "active": "sorties",
        "events": result["events"],
        "total": result["total"],
        "has_next": result["has_next"],
        "page": page,
        "error": error,
        "added": added,
        "filters": filters,
        "gratuit": gratuit,
        "query": urlencode(filters),
        "categories": list(paris_events.CATEGORIES),
        "departments": models.IDF_DEPARTMENTS,
    })


@router.post("/sorties/agenda/ajouter")
def agenda_add(event_id: str = Form(...), retour: str = Form(""), db: Session = Depends(get_db)):
    if not db.query(models.Outing).filter_by(source_id=event_id).first():
        # L'événement est relu à la source plutôt que repris du formulaire.
        try:
            event = paris_events.get_event(event_id)
        except paris_events.AgendaError:
            event = None
        if not event:
            return HTMLResponse("Événement introuvable ou agenda indisponible.", status_code=502)
        db.add(models.Outing(
            source_id=event["id"], nom=event["nom"], type=event["type"],
            departement=event["departement"], lieu=event["lieu"], url=event["url"],
            date_debut=event["date_debut"], date_fin=event["date_fin"], horaires=event["horaires"],
            notes=paris_events.UNKNOWN_HOURS if paris_events.unknown_hours(event) else "",
        ))
        db.commit()
    return RedirectResponse(f"/sorties/agenda?{retour}", status_code=303)
