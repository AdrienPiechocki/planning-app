from datetime import date, time as time_cls
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request, Form
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import RedirectResponse, HTMLResponse
from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.database import get_db
from app import models, schemas
from app.utils import next_monday, week_dates, WEEKDAY_NAMES_FR
from app.web_templates import templates
from app.services.planning_service import (
    choose_outing, choose_project, clear_history, generate_planning as generate_planning_service,
    regenerate_llm_blocks,
    refine_project, regenerate_outings, regenerate_project,
)
from app.services import github, interests, ludodex
from app.services.assembly import MEALS, default_pauses, parse_time
from app.services import ai, briefing, nextcloud_service

router = APIRouter(include_in_schema=False)


def _sync_library(db: Session = Depends(get_db)) -> None:
    ludodex.sync(db)


def _empty_str_to_none(value: str | None):
    return value if value else None


def _parse_time_field(value: str | None) -> time_cls | None:
    if not value:
        return None
    h, m = value.split(":")
    return time_cls(hour=int(h), minute=int(m))


# ---------------------------------------------------------------------------
# Accueil
# ---------------------------------------------------------------------------
@router.get("/")
def home():
    return RedirectResponse("/semaine")


# ---------------------------------------------------------------------------
# Préparation de la semaine : un message pour l'IA
# ---------------------------------------------------------------------------
SHARE_LABELS = [("jeu", "Jeux"), ("film_serie", "Films & séries"), ("projet_dev", "Projet dev")]


def _semaine_page(request: Request, db: Session, *, semaine_du: str, message: str = "",
                  shares: dict | None = None, outing_count: int | None = None,
                  hours: tuple[str, str] | None = None, pauses: dict | None = None, error: str | None = None):
    recent_inputs = (
        db.query(models.WeeklyInput).order_by(models.WeeklyInput.semaine_du.desc()).limit(5).all()
    )
    return templates.TemplateResponse(request, "semaine_form.html", {
        "active": "semaine",
        "semaine_du": semaine_du,
        "message": message,
        "shares": shares or briefing.DEFAULT_SHARES,
        "share_labels": SHARE_LABELS,
        "hours": hours or briefing.default_hours(),
        "meals": MEALS,
        "pauses": default_pauses() if pauses is None else pauses,
        "outing_count": briefing.DEFAULT_OUTING_COUNT if outing_count is None else outing_count,
        "error": error,
        "recent_inputs": recent_inputs,
    }, status_code=503 if error else 200)


def _pauses_from_form(form) -> dict | None:
    """
    Les pauses saisies ; un repas sans horaires complets (ou qui finit avant de
    commencer) est ignoré. None si le formulaire n'en parle pas du tout.
    """
    if not any(f"pause_{meal}_debut" in form for meal, _ in MEALS):
        return None
    pauses = {}
    for meal, _ in MEALS:
        start = parse_time(form.get(f"pause_{meal}_debut"))
        end = parse_time(form.get(f"pause_{meal}_fin"))
        if start and end and end > start:
            pauses[meal] = [start.strftime("%H:%M"), end.strftime("%H:%M")]
    return pauses


@router.get("/semaine", response_class=HTMLResponse, dependencies=[Depends(_sync_library)])
def semaine_form(request: Request, db: Session = Depends(get_db)):
    return _semaine_page(request, db, semaine_du=next_monday().isoformat())


@router.post("/semaine", dependencies=[Depends(_sync_library)])
async def semaine_submit(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    semaine_du = date.fromisoformat(form["semaine_du"])
    message = form.get("message", "")
    shares = briefing.clean_shares(
        {key: form.get(f"part_{key}") for key, _ in SHARE_LABELS}, briefing.DEFAULT_SHARES,
    )

    try:
        outing_count = min(7, max(0, int(form.get("nombre_sorties") or 0)))
    except ValueError:
        outing_count = 0

    lever, coucher = briefing.default_hours()
    if parse_time(form.get("heure_lever")):
        lever = form["heure_lever"][:5]
    if parse_time(form.get("heure_coucher")):
        coucher = form["heure_coucher"][:5]
    hours = (lever, coucher)
    pauses = _pauses_from_form(form)
    if pauses is None:
        pauses = default_pauses()

    # Les appels à Ollama sont bloquants et longs : hors de la boucle d'événements,
    # pour que le reste de l'application continue de répondre.
    try:
        weekly_input = await run_in_threadpool(
            briefing.create_week, db, semaine_du, message, shares, outing_count, hours, pauses,
        )
    except ai.OllamaError as exc:
        # Rien n'est enregistré, et le message reste dans le formulaire.
        return _semaine_page(request, db, semaine_du=semaine_du.isoformat(),
                             message=message, shares=shares, outing_count=outing_count, hours=hours, pauses=pauses,
                             error=str(exc))
    planning = await run_in_threadpool(generate_planning_service, db, weekly_input)

    url = f"/planning/{planning.id}"
    if planning.generation_warning:
        url += "?" + urlencode({"generation_warning": planning.generation_warning})
    return RedirectResponse(url, status_code=303)


# ---------------------------------------------------------------------------
# Grille de planning éditable
# ---------------------------------------------------------------------------
def _hours_by_activity(planning: models.GeneratedPlanning) -> list[tuple[str, float]]:
    """Heures programmées par type d'activité, hors impératifs."""
    minutes = {key: 0 for key, _ in [*SHARE_LABELS, ("sortie", "Sorties")]}
    for b in planning.blocks:
        if not (b.heure_debut and b.heure_fin):
            continue
        if b.categorie == models.ActivityCategory.PROJET_DEV:
            key = "projet_dev"
        elif b.categorie == models.ActivityCategory.LOISIR:
            key = "jeu" if b.titre.startswith("Jouer à ") else "film_serie"
        elif b.categorie == models.ActivityCategory.SORTIE:
            key = "sortie"
        else:
            continue
        minutes[key] += (b.heure_fin.hour - b.heure_debut.hour) * 60 + b.heure_fin.minute - b.heure_debut.minute
    return [(label, round(minutes[key] / 60, 1)) for key, label in [*SHARE_LABELS, ("sortie", "Sorties")]]


def _grouped_blocks(planning: models.GeneratedPlanning, days: list[date]) -> dict:
    grouped = {d: [] for d in days}
    for block in sorted(planning.blocks, key=lambda b: (b.heure_debut is None, b.heure_debut or time_cls(0, 0))):
        if block.jour in grouped:
            grouped[block.jour].append(block)
    return grouped


@router.get("/planning/{planning_id}", response_class=HTMLResponse)
def planning_view(planning_id: int, request: Request, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if not planning:
        return HTMLResponse("Planning introuvable", status_code=404)

    days = week_dates(planning.weekly_input.semaine_du, planning.weekly_input.inclure_weekend)
    grouped = _grouped_blocks(planning, days)

    return templates.TemplateResponse(request, "planning_view.html", {
        "active": "semaine",
        "planning": planning,
        "days": [(d, WEEKDAY_NAMES_FR[d.weekday()]) for d in days],
        "grouped": grouped,
        "hours": _hours_by_activity(planning),
        "categories": [
            ("loisir", "Loisir"),
            ("projet_dev", "Projet dev"),
            ("sortie", "Sortie"),
            ("imperatif_recurrent", "Impératif récurrent"),
            ("imperatif_exceptionnel", "Impératif exceptionnel"),
        ],
        "generation_warning": request.query_params.get("generation_warning"),
        "sync_warnings": request.query_params.getlist("w"),
        "validated_ok": request.query_params.get("validated") == "1",
        "delete_errors": request.query_params.getlist("delete_error"),
    })


@router.post("/planning/{planning_id}/regenerate")
def regenerate_web(planning_id: int, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)

    planning = regenerate_llm_blocks(db, planning)

    params = {}
    if getattr(planning, "generation_warning", None):
        params["generation_warning"] = planning.generation_warning
    url = f"/planning/{planning_id}"
    if params:
        url += "?" + urlencode(params)
    return RedirectResponse(url, status_code=303)


@router.post("/planning/{planning_id}/regenerate-project")
def regenerate_project_web(planning_id: int, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)

    planning = regenerate_project(db, planning)

    url = f"/planning/{planning_id}"
    if planning.generation_warning:
        url += "?" + urlencode({"generation_warning": planning.generation_warning})
    return RedirectResponse(url, status_code=303)


@router.post("/planning/{planning_id}/projet/{idea_id}")
def choose_project_web(planning_id: int, idea_id: int, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if planning and planning.statut != models.PlanningStatus.VALIDE:
        choose_project(db, planning, idea_id)
    return RedirectResponse(f"/planning/{planning_id}", status_code=303)


@router.post("/planning/{planning_id}/projet/{idea_id}/affiner")
def refine_project_web(planning_id: int, idea_id: int, remarque: str = Form(""), db: Session = Depends(get_db)):
    planning = db.get(models.GeneratedPlanning, planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)
    refine_project(db, planning, idea_id, remarque)
    return _back_to_planning(planning)


@router.post("/planning/{planning_id}/regenerate-outings")
def regenerate_outings_web(planning_id: int, db: Session = Depends(get_db)):
    planning = db.get(models.GeneratedPlanning, planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)
    return _back_to_planning(regenerate_outings(db, planning))


@router.post("/planning/{planning_id}/sortie/{idea_id}")
def choose_outing_web(planning_id: int, idea_id: int, db: Session = Depends(get_db)):
    planning = db.get(models.GeneratedPlanning, planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)
    choose_outing(db, planning, idea_id)
    return _back_to_planning(planning)


def _back_to_planning(planning: models.GeneratedPlanning) -> RedirectResponse:
    url = f"/planning/{planning.id}"
    warning = getattr(planning, "generation_warning", None)
    if warning:
        url += "?" + urlencode({"generation_warning": warning})
    return RedirectResponse(url, status_code=303)


@router.post("/planning/{planning_id}/blocks", response_class=HTMLResponse)
async def add_block_web(planning_id: int, request: Request, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE:
        return HTMLResponse("", status_code=400)

    form = await request.form()
    block = models.PlanningBlock(
        planning_id=planning_id,
        jour=date.fromisoformat(form["jour"]),
        heure_debut=_parse_time_field(form.get("heure_debut")),
        heure_fin=_parse_time_field(form.get("heure_fin")),
        titre=form["titre"],
        description=form.get("description", ""),
        categorie=models.ActivityCategory(form["categorie"]),
    )
    db.add(block)
    db.commit()
    db.refresh(block)

    return templates.TemplateResponse(request, "partials/block_card.html", {"block": block, "planning": planning})


@router.get("/planning/{planning_id}/blocks/{block_id}/edit", response_class=HTMLResponse)
def edit_block_form(planning_id: int, block_id: int, request: Request, db: Session = Depends(get_db)):
    block = db.query(models.PlanningBlock).filter_by(id=block_id, planning_id=planning_id).first()
    if not block:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/block_edit_form.html", {"block": block})


@router.get("/planning/{planning_id}/blocks/{block_id}/view", response_class=HTMLResponse)
def view_block_card(planning_id: int, block_id: int, request: Request, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    block = db.query(models.PlanningBlock).filter_by(id=block_id, planning_id=planning_id).first()
    if not block or not planning:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/block_card.html", {"block": block, "planning": planning})


@router.patch("/planning/{planning_id}/blocks/{block_id}", response_class=HTMLResponse)
async def update_block_web(planning_id: int, block_id: int, request: Request, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    block = db.query(models.PlanningBlock).filter_by(id=block_id, planning_id=planning_id).first()
    if not block or not planning or planning.statut == models.PlanningStatus.VALIDE:
        return HTMLResponse("", status_code=400)

    form = await request.form()
    block.jour = date.fromisoformat(form["jour"])
    block.heure_debut = _parse_time_field(form.get("heure_debut"))
    block.heure_fin = _parse_time_field(form.get("heure_fin"))
    block.titre = form["titre"]
    block.description = form.get("description", "")
    block.categorie = models.ActivityCategory(form["categorie"])
    db.commit()
    db.refresh(block)

    return templates.TemplateResponse(request, "partials/block_card.html", {"block": block, "planning": planning})


@router.delete("/planning/{planning_id}/blocks/{block_id}", response_class=HTMLResponse)
def delete_block_web(planning_id: int, block_id: int, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    block = db.query(models.PlanningBlock).filter_by(id=block_id, planning_id=planning_id).first()
    if block and planning and planning.statut != models.PlanningStatus.VALIDE:
        db.delete(block)
        db.commit()
    return HTMLResponse("")


@router.post("/planning/{planning_id}/validate")
def validate_web(planning_id: int, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if not planning or planning.statut == models.PlanningStatus.VALIDE or not planning.blocks:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)

    from datetime import datetime
    planning.statut = models.PlanningStatus.VALIDE
    planning.validated_at = datetime.utcnow()
    db.commit()
    db.refresh(planning)

    warnings = nextcloud_service.sync_planning(db, planning)

    params = [("validated", "1")] + [("w", w) for w in warnings]
    return RedirectResponse(f"/planning/{planning_id}?" + urlencode(params), status_code=303)


@router.post("/planning/{planning_id}/resync")
def resync_web(planning_id: int, db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if not planning or planning.statut != models.PlanningStatus.VALIDE:
        return RedirectResponse(f"/planning/{planning_id}", status_code=303)

    warnings = nextcloud_service.sync_planning(db, planning)

    params = [("validated", "1")] + [("w", w) for w in warnings]
    return RedirectResponse(f"/planning/{planning_id}?" + urlencode(params), status_code=303)


@router.post("/planning/{planning_id}/delete")
def planning_delete(planning_id: int, force: bool = Form(False), db: Session = Depends(get_db)):
    planning = db.query(models.GeneratedPlanning).get(planning_id)
    if planning:
        # Les événements Nextcloud d'abord : en cas d'échec on garde le planning
        # (sauf suppression forcée), sinon ils resteraient orphelins.
        if not force:
            errors = nextcloud_service.delete_planning_events(db, planning)
            if errors:
                params = [("delete_error", e) for e in errors]
                return RedirectResponse(f"/planning/{planning_id}?" + urlencode(params), status_code=303)
        weekly_input = db.query(models.WeeklyInput).get(planning.weekly_input_id)
        if weekly_input:
            # Supprime toute la semaine (cascade delete-orphan sur le planning,
            # ses blocs et les contraintes exceptionnelles) pour ne rien laisser
            # d'orphelin en base.
            db.delete(weekly_input)
        else:
            db.delete(planning)
        db.commit()
    return RedirectResponse("/semaine", status_code=303)


# ---------------------------------------------------------------------------
# Bibliothèque média
# ---------------------------------------------------------------------------
@router.get("/media", response_class=HTMLResponse, dependencies=[Depends(_sync_library)])
def media_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(models.MediaItem).order_by(models.MediaItem.created_at.desc()).all()
    return templates.TemplateResponse(request, "media.html", {"active": "media", "items": items})


@router.post("/media")
async def media_create(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    raw_duree = form.get("duree_session_minutes")
    raw_sessions_restantes = form.get("sessions_restantes")
    db.add(models.MediaItem(
        titre=form["titre"],
        type=models.MediaType(form["type"]),
        statut=models.MediaStatus(form.get("statut", "a_faire")),
        duree_session_minutes=int(raw_duree) if raw_duree else 90,
        sessions_restantes=int(raw_sessions_restantes) if raw_sessions_restantes else None,
    ))
    db.commit()
    return RedirectResponse("/media", status_code=303)


@router.get("/media/{media_id}/edit", response_class=HTMLResponse)
def media_edit_form(media_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.MediaItem).get(media_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/media_row_edit.html", {"item": item})


@router.get("/media/{media_id}/view", response_class=HTMLResponse)
def media_view_row(media_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.MediaItem).get(media_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/media_row_view.html", {"item": item})


@router.patch("/media/{media_id}", response_class=HTMLResponse)
async def media_update(media_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.MediaItem).get(media_id)
    if not item:
        return HTMLResponse("", status_code=404)
    form = await request.form()
    raw_duree = form.get("duree_session_minutes")
    raw_sessions_restantes = form.get("sessions_restantes")
    item.titre = form["titre"]
    item.type = models.MediaType(form["type"])
    item.statut = models.MediaStatus(form.get("statut", "a_faire"))
    item.duree_session_minutes = int(raw_duree) if raw_duree else 90
    item.sessions_restantes = int(raw_sessions_restantes) if raw_sessions_restantes else None
    db.commit()
    db.refresh(item)
    return templates.TemplateResponse(request, "partials/media_row_view.html", {"item": item})


@router.post("/media/{media_id}/delete")
def media_delete(media_id: int, db: Session = Depends(get_db)):
    obj = db.query(models.MediaItem).get(media_id)
    if obj:
        db.delete(obj)
        db.commit()
    return RedirectResponse("/media", status_code=303)


# ---------------------------------------------------------------------------
# Sorties
# ---------------------------------------------------------------------------
OUTING_CHOICES = {"types": models.OUTING_TYPES, "departments": models.IDF_DEPARTMENTS}


async def _outing_from_form(request: Request) -> schemas.OutingCreate:
    """Valide le formulaire avec les mêmes règles que l'API (dont l'Île-de-France)."""
    form = await request.form()
    try:
        return schemas.OutingCreate(**{**form, "faite": form.get("faite") == "on"})
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail="Sortie invalide") from exc


def _outing_row(request: Request, db: Session, outing_id: int, template: str):
    item = db.get(models.Outing, outing_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, f"partials/{template}", {"item": item, **OUTING_CHOICES})


@router.get("/sorties", response_class=HTMLResponse)
def outings_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(models.Outing).order_by(models.Outing.faite, models.Outing.nom).all()
    ideas = db.query(models.OutingIdea).order_by(models.OutingIdea.id.desc()).limit(30).all()
    return templates.TemplateResponse(request, "sorties.html", {
        "active": "sorties", "items": items, "ideas": ideas,
        "added": {o.source_id for o in items if o.source_id}, **OUTING_CHOICES,
    })


@router.post("/sorties")
async def outing_create(request: Request, db: Session = Depends(get_db)):
    db.add(models.Outing(**(await _outing_from_form(request)).model_dump()))
    db.commit()
    return RedirectResponse("/sorties", status_code=303)


@router.post("/sorties/propositions/vider")
def outing_ideas_clear(db: Session = Depends(get_db)):
    clear_history(db, models.OutingIdea)
    return RedirectResponse("/sorties", status_code=303)


@router.get("/sorties/{outing_id}/edit", response_class=HTMLResponse)
def outing_edit_form(outing_id: int, request: Request, db: Session = Depends(get_db)):
    return _outing_row(request, db, outing_id, "outing_row_edit.html")


@router.get("/sorties/{outing_id}/view", response_class=HTMLResponse)
def outing_view_row(outing_id: int, request: Request, db: Session = Depends(get_db)):
    return _outing_row(request, db, outing_id, "outing_row_view.html")


@router.patch("/sorties/{outing_id}", response_class=HTMLResponse)
async def outing_update(outing_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.get(models.Outing, outing_id)
    if not item:
        return HTMLResponse("", status_code=404)
    data = await _outing_from_form(request)
    for key, value in data.model_dump(exclude={"notes"}).items():
        setattr(item, key, value)
    db.commit()
    return _outing_row(request, db, outing_id, "outing_row_view.html")


@router.post("/sorties/{outing_id}/delete")
def outing_delete(outing_id: int, db: Session = Depends(get_db)):
    obj = db.get(models.Outing, outing_id)
    if obj:
        db.delete(obj)
        db.commit()
    return RedirectResponse("/sorties", status_code=303)


# ---------------------------------------------------------------------------
# Compétences & envies d'apprentissage
# ---------------------------------------------------------------------------
@router.get("/skills", response_class=HTMLResponse)
def skills_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(models.SkillGoal).all()
    return templates.TemplateResponse(request, "skills.html", {"active": "skills", "items": items})


@router.post("/skills")
async def skills_create(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    db.add(models.SkillGoal(
        nom=form["nom"],
        niveau_actuel=_empty_str_to_none(form.get("niveau_actuel")),
        est_envie_apprentissage=form.get("est_envie_apprentissage") == "on",
    ))
    db.commit()
    return RedirectResponse("/skills", status_code=303)


@router.get("/skills/{skill_id}/edit", response_class=HTMLResponse)
def skills_edit_form(skill_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.SkillGoal).get(skill_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/skill_row_edit.html", {"item": item})


@router.get("/skills/{skill_id}/view", response_class=HTMLResponse)
def skills_view_row(skill_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.SkillGoal).get(skill_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/skill_row_view.html", {"item": item})


@router.patch("/skills/{skill_id}", response_class=HTMLResponse)
async def skills_update(skill_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.SkillGoal).get(skill_id)
    if not item:
        return HTMLResponse("", status_code=404)
    form = await request.form()
    item.nom = form["nom"]
    item.niveau_actuel = _empty_str_to_none(form.get("niveau_actuel"))
    item.est_envie_apprentissage = form.get("est_envie_apprentissage") == "on"
    db.commit()
    db.refresh(item)
    return templates.TemplateResponse(request, "partials/skill_row_view.html", {"item": item})


@router.post("/skills/{skill_id}/delete")
def skills_delete(skill_id: int, db: Session = Depends(get_db)):
    obj = db.query(models.SkillGoal).get(skill_id)
    if obj:
        db.delete(obj)
        db.commit()
    return RedirectResponse("/skills", status_code=303)


# ---------------------------------------------------------------------------
# Historique des projets dev
# ---------------------------------------------------------------------------
PROJECT_STATUS_LABELS = [
    (models.ProjectStatus.PROPOSE.value, "Proposé"),
    (models.ProjectStatus.EN_COURS.value, "En cours"),
    (models.ProjectStatus.TERMINE.value, "Terminé"),
    (models.ProjectStatus.ECARTE.value, "Écarté"),
    (models.ProjectStatus.ALTERNATIVE.value, "Au choix"),
]


@router.get("/projets", response_class=HTMLResponse)
def projects_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(models.ProjectIdea).order_by(models.ProjectIdea.id.desc()).all()
    return templates.TemplateResponse(request, "projets.html", {
        "active": "projets", "items": items, "statuses": PROJECT_STATUS_LABELS,
        "interests": interests.get_text(db), "github_user": github.get_user(db),
    })


@router.post("/projets/interets")
def project_interests(centres_interet: str = Form(""), db: Session = Depends(get_db)):
    interests.save_text(db, centres_interet)
    return RedirectResponse("/projets", status_code=303)


@router.post("/projets/github")
def project_github(github_compte: str = Form(""), db: Session = Depends(get_db)):
    github.save_user(db, github_compte)
    return RedirectResponse("/projets", status_code=303)


@router.post("/projets/vider")
def projects_clear(db: Session = Depends(get_db)):
    clear_history(db, models.ProjectIdea)
    return RedirectResponse("/projets", status_code=303)


@router.post("/projets/{project_id}/status")
def project_set_status(project_id: int, statut: models.ProjectStatus = Form(...), db: Session = Depends(get_db)):
    idea = db.query(models.ProjectIdea).get(project_id)
    if idea:
        idea.statut = statut.value
        db.commit()
    return RedirectResponse("/projets", status_code=303)


@router.post("/projets/{project_id}/delete")
def project_delete(project_id: int, db: Session = Depends(get_db)):
    idea = db.query(models.ProjectIdea).get(project_id)
    if idea:
        db.delete(idea)
        db.commit()
    return RedirectResponse("/projets", status_code=303)


# ---------------------------------------------------------------------------
# Impératifs récurrents
# ---------------------------------------------------------------------------
@router.get("/constraints", response_class=HTMLResponse)
def constraints_page(request: Request, db: Session = Depends(get_db)):
    items = db.query(models.RecurringConstraint).all()
    return templates.TemplateResponse(request, "constraints.html", {"active": "constraints", "items": items})


@router.post("/constraints")
async def constraints_create(request: Request, db: Session = Depends(get_db)):
    form = await request.form()
    db.add(models.RecurringConstraint(
        nom=form["nom"],
        jour_prefere=_empty_str_to_none(form.get("jour_prefere")),
        heure_debut=_parse_time_field(form.get("heure_debut")),
        heure_fin=_parse_time_field(form.get("heure_fin")),
    ))
    db.commit()
    return RedirectResponse("/constraints", status_code=303)


@router.get("/constraints/{constraint_id}/edit", response_class=HTMLResponse)
def constraints_edit_form(constraint_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.RecurringConstraint).get(constraint_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/constraint_row_edit.html", {"item": item})


@router.get("/constraints/{constraint_id}/view", response_class=HTMLResponse)
def constraints_view_row(constraint_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.RecurringConstraint).get(constraint_id)
    if not item:
        return HTMLResponse("", status_code=404)
    return templates.TemplateResponse(request, "partials/constraint_row_view.html", {"item": item})


@router.patch("/constraints/{constraint_id}", response_class=HTMLResponse)
async def constraints_update(constraint_id: int, request: Request, db: Session = Depends(get_db)):
    item = db.query(models.RecurringConstraint).get(constraint_id)
    if not item:
        return HTMLResponse("", status_code=404)
    form = await request.form()
    item.nom = form["nom"]
    item.jour_prefere = _empty_str_to_none(form.get("jour_prefere"))
    item.heure_debut = _parse_time_field(form.get("heure_debut"))
    item.heure_fin = _parse_time_field(form.get("heure_fin"))
    db.commit()
    db.refresh(item)
    return templates.TemplateResponse(request, "partials/constraint_row_view.html", {"item": item})


@router.post("/constraints/{constraint_id}/delete")
def constraints_delete(constraint_id: int, db: Session = Depends(get_db)):
    obj = db.query(models.RecurringConstraint).get(constraint_id)
    if obj:
        db.delete(obj)
        db.commit()
    return RedirectResponse("/constraints", status_code=303)
