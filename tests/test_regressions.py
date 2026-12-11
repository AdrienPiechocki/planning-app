"""Régressions : synchro Nextcloud, créneaux libres, génération non bloquante."""
import asyncio
from datetime import date, time

from app import models
from app.database import SessionLocal
from app.routers import web
from app.services import assembly, nextcloud_service

MONDAY = date(2027, 1, 4)


def test_failed_events_are_reported(client, monkeypatch):
    monkeypatch.setattr(nextcloud_service, "_check_configured", lambda: None)
    monkeypatch.setattr(nextcloud_service, "get_caldav_client", lambda: None)
    monkeypatch.setattr(nextcloud_service, "get_or_create_calendar", lambda _client: object())

    def fail_one(_calendar, block):
        if block.titre == "Raté":
            raise RuntimeError("quota dépassé")
        return "uid"

    monkeypatch.setattr(nextcloud_service, "sync_block_to_calendar", fail_one)

    with SessionLocal() as db:
        weekly = models.WeeklyInput(semaine_du=MONDAY)
        planning = models.GeneratedPlanning(weekly_input=weekly)
        for titre in ("Réussi", "Raté"):
            planning.blocks.append(models.PlanningBlock(
                jour=MONDAY, titre=titre, categorie=models.ActivityCategory.LOISIR,
            ))
        db.add(planning)
        db.commit()

        warnings = nextcloud_service.sync_planning(db, planning)

    assert len(warnings) == 1
    assert "Raté" in warnings[0] and "quota dépassé" in warnings[0]


def test_free_intervals_stop_at_day_end(monkeypatch):
    monkeypatch.setattr(assembly.settings, "day_start_time", "10:00")
    monkeypatch.setattr(assembly.settings, "day_end_time", "22:30")
    occupied = {MONDAY.isoformat(): [(time(23, 30), time(23, 45))]}

    assert assembly._compute_free_intervals(MONDAY, occupied) == [(time(10, 0), time(22, 30))]


def test_web_generation_does_not_block_event_loop(client, monkeypatch):
    real_generate = web.generate_planning_service
    in_event_loop = []

    def spy(db, weekly_input):
        try:
            asyncio.get_running_loop()
            in_event_loop.append(True)
        except RuntimeError:
            in_event_loop.append(False)
        return real_generate(db, weekly_input)

    monkeypatch.setattr(web, "generate_planning_service", spy)
    response = client.post("/semaine", data={"semaine_du": MONDAY.isoformat()}, follow_redirects=False)

    assert response.status_code == 303
    assert in_event_loop == [False]
