"""L'agenda « Que faire à Paris » et le placement des événements datés."""
from datetime import date

import httpx
import pytest

from app import models
from app.services import outings, paris_events

WEEK = [date(2027, 1, 4 + i) for i in range(7)]
RECORD = {
    "id": "42", "title": "Concert de jazz", "url": "https://www.paris.fr/evenements/jazz-42",
    "date_start": "2027-01-06T20:00:00+00:00", "date_end": "2027-01-06T21:30:00+00:00",
    "occurrences": "2027-01-06T20:00:00+01:00_2027-01-06T21:30:00+01:00",
    "address_zipcode": "75011", "address_city": "Paris", "address_name": "Le Club",
    "qfap_tags": "Concert", "price_type": "payant", "lead_text": "Du jazz.",
}


@pytest.fixture
def agenda(monkeypatch):
    requests = []

    def get(url, params, timeout):
        requests.append(params)
        return httpx.Response(200, json={"total_count": 1, "results": [RECORD]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(paris_events.httpx, "get", get)
    return requests


def event_outing(**fields):
    defaults = {"nom": "Événement", "departement": "75", "duree_minutes": 180, "lieu": "", "notes": ""}
    return models.Outing(**{**defaults, **fields})


def place(outing, occupied=()):
    blocks, unplaced = outings.place_outings(WEEK, list(occupied), [outing], [])
    return [(b["jour"], b["heure_debut"], b["heure_fin"]) for b in blocks], unplaced


def test_show_keeps_its_exact_time():
    show = event_outing(horaires=RECORD["occurrences"])
    assert place(show)[0] == [("2027-01-06", "20:00", "21:30")]


def test_show_ending_at_midnight():
    show = event_outing(horaires="2027-01-06T21:00:00+01:00_2027-01-06T00:00:00+01:00")
    assert place(show)[0] == [("2027-01-06", "21:00", "23:59")]


def test_show_clashing_with_an_imperative_is_not_placed():
    busy = {"jour": "2027-01-06", "heure_debut": "19:00", "heure_fin": "22:00"}
    blocks, unplaced = place(event_outing(horaires=RECORD["occurrences"]), [busy])
    assert blocks == [] and len(unplaced) == 1


def test_opening_hours_leave_room_to_choose():
    expo = event_outing(horaires="2027-01-07T10:00:00+01:00_2027-01-07T18:00:00+01:00")
    assert place(expo)[0] == [("2027-01-07", "14:00", "17:00")]


def test_event_stays_within_its_dates():
    expo = event_outing(date_debut=date(2027, 1, 8), date_fin=date(2027, 1, 8))
    assert place(expo)[0][0][0] == "2027-01-08"


def test_past_event_is_not_picked(client):
    from app.database import SessionLocal

    with SessionLocal() as db:
        db.add(event_outing(date_fin=date(2026, 12, 31)))
        db.commit()
        assert outings.select_outings(db, [], 1, WEEK) == []


def test_search_is_limited_to_paris_region_and_week(agenda):
    result = paris_events.search(date(2027, 1, 6), 'jazz" or 1=1', "spectacle", True)

    where = agenda[0]["where"]
    assert "date'2027-01-04'" in where and "date'2027-01-11'" in where
    assert 'startswith(address_zipcode, "95")' in where
    assert 'jazz" or' not in where  # le guillemet saisi ne sort pas de la chaîne
    assert result["events"][0]["type"] == "spectacle"


def test_events_outside_the_region_are_dropped():
    assert paris_events.to_event({**RECORD, "address_zipcode": "69001"}) is None


def test_event_can_be_added_once(client, agenda):
    page = client.get("/sorties/agenda", params={"semaine": "2027-01-04"})
    assert "Concert de jazz" in page.text

    for _ in range(2):
        client.post("/sorties/agenda/ajouter", data={"event_id": "42"})

    saved = client.get("/api/outings/").json()
    assert [(o["nom"], o["departement"], o["date_debut"]) for o in saved] == [("Concert de jazz", "75", "2027-01-06")]


def test_agenda_down_is_reported(client, monkeypatch):
    def down(*_args, **_kwargs):
        raise httpx.ConnectError("coupé")

    monkeypatch.setattr(paris_events.httpx, "get", down)
    page = client.get("/sorties/agenda")
    assert page.status_code == 200 and "indisponible" in page.text


PAGE = """<script>var h = "lundi de 1 h à 2 h";</script><p>Du vendredi 20 novembre au vendredi 18 décembre</p>
<p>Le vendredi de 20 h à 21 h, Le vendredi de 19 h 30 à 20 h 30 et Le vendredi de 19&nbsp;h à 20 h</p>
<p>Un autre article : le samedi de 9 h à 10 h</p>"""


def test_hours_are_read_from_the_event_page():
    hours = paris_events.page_hours(PAGE)
    assert set(hours) == {4} and sorted(t[0].strftime("%H:%M") for t in hours[4]) == ["19:00", "19:30", "20:00"]
    assert set(paris_events.page_hours("Du mardi au jeudi et le samedi de 10 h à 18 h")) == {1, 2, 3, 5}


@pytest.mark.parametrize("page, expected, unknown", [
    (PAGE, ("2027-01-08", "19:00", "20:00"), False),
    ("<p>Rien</p>", ("2027-01-08", "14:00", "17:00"), True),
])
def test_all_day_events_get_their_real_time(monkeypatch, page, expected, unknown):
    monkeypatch.setattr(paris_events.httpx, "get", lambda url, **_kwargs: httpx.Response(
        200, text=page, request=httpx.Request("GET", url)))
    event = paris_events.to_event({**RECORD, "occurrences": "2027-01-08T00:00:00+01:00_2027-01-08T23:59:00+01:00"})

    event = paris_events.with_page_hours(event)

    assert place(event_outing(horaires=event["horaires"]))[0] == [expected]
    assert paris_events.unknown_hours(event) is unknown
