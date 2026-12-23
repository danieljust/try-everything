import importlib.util
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import create_app

PROJECT = Path(__file__).parent.parent
DEV_SERVER = "http://localhost:5173"
STRANGER = "http://evil.example"
PREFLIGHT = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
LUNCH = {"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan"}


def test_creating_a_booking_returns_it_with_an_id(client):
    response = client.post("/bookings", json=LUNCH)

    assert response.status_code == 201
    assert response.json() == {"id": 1, **LUNCH}


def test_listing_a_day_returns_its_bookings(client):
    client.post("/bookings", json=LUNCH)

    response = client.get("/bookings", params={"date": "2026-12-24"})

    assert response.status_code == 200
    assert response.json() == [{"id": 1, **LUNCH}]


def test_a_day_is_sorted_by_time_then_id(client):
    for time, title in [("15:00", "Dentist"), ("09:00", "Standup"), ("09:00", "Coffee")]:
        client.post("/bookings", json={"date": "2026-12-24", "time": time, "title": title})

    response = client.get("/bookings", params={"date": "2026-12-24"})

    assert [(b["time"], b["title"]) for b in response.json()] == [
        ("09:00", "Standup"),
        ("09:00", "Coffee"),
        ("15:00", "Dentist"),
    ]


def test_a_day_with_no_bookings_is_an_empty_list(client):
    response = client.get("/bookings", params={"date": "2026-12-25"})

    assert response.status_code == 200
    assert response.json() == []


def test_bookings_on_other_days_are_not_listed(client):
    client.post("/bookings", json=LUNCH)
    client.post("/bookings", json={**LUNCH, "date": "2026-12-25", "title": "Boxing day"})

    response = client.get("/bookings", params={"date": "2026-12-24"})

    assert [b["title"] for b in response.json()] == ["Lunch with Stefan"]


def test_two_bookings_at_the_same_date_and_time_are_both_kept(client):
    first = client.post("/bookings", json=LUNCH)
    second = client.post("/bookings", json=LUNCH)

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] != second.json()["id"]
    assert len(client.get("/bookings", params={"date": "2026-12-24"}).json()) == 2


@pytest.mark.parametrize(
    "field, value",
    [
        ("date", "2026-02-30"),  # not a real calendar date
        ("date", "24-12-2026"),
        ("date", "tomorrow"),
        ("date", ""),
        ("time", "25:00"),
        ("time", "12:60"),
        ("time", "9:00"),  # must be two digits
        ("time", "noon"),
        ("time", ""),
        ("time", "1\u0662:00"),  # non-ASCII digit
        ("time", "12:0\u0660"),
        ("title", "\u200b"),  # zero-width space: visibly empty
        ("title", ""),
        ("title", "   "),
        ("title", "x" * 201),
    ],
)
def test_an_invalid_field_is_rejected_with_a_message(client, field, value):
    response = client.post("/bookings", json={**LUNCH, field: value})

    assert response.status_code == 422
    assert field in str(response.json()["detail"])


@pytest.mark.parametrize("field", ["date", "time", "title"])
def test_a_missing_field_is_rejected(client, field):
    body = {k: v for k, v in LUNCH.items() if k != field}

    assert client.post("/bookings", json=body).status_code == 422


def test_a_title_of_exactly_200_characters_is_accepted(client):
    assert client.post("/bookings", json={**LUNCH, "title": "x" * 200}).status_code == 201


@pytest.mark.parametrize("params", [{}, {"date": "2026-02-30"}, {"date": "soon"}])
def test_listing_needs_a_valid_date(client, params):
    assert client.get("/bookings", params=params).status_code == 422


def allow_origin(response):
    return response.headers.get("access-control-allow-origin")


def test_the_default_dev_server_origin_is_allowed(client):
    simple = client.get("/bookings", params={"date": "2026-12-24"}, headers={"Origin": DEV_SERVER})
    preflight = client.options("/bookings", headers={"Origin": DEV_SERVER, **PREFLIGHT})

    assert allow_origin(simple) == DEV_SERVER
    assert preflight.status_code == 200 and allow_origin(preflight) == DEV_SERVER


def test_other_origins_get_no_cors_headers(client):
    simple = client.get("/bookings", params={"date": "2026-12-24"}, headers={"Origin": STRANGER})
    preflight = client.options("/bookings", headers={"Origin": STRANGER, **PREFLIGHT})

    assert allow_origin(simple) is None
    assert allow_origin(preflight) is None


def test_cors_origins_setting_replaces_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, https://app.example")
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        params = {"date": "2026-12-24"}
        for origin in ["http://localhost:3000", "https://app.example"]:
            assert allow_origin(client.get("/bookings", params=params, headers={"Origin": origin})) == origin
        assert allow_origin(client.get("/bookings", params=params, headers={"Origin": DEV_SERVER})) is None


def test_the_bookings_db_setting_picks_the_file_and_bookings_survive_a_restart(tmp_path, monkeypatch):
    configured = tmp_path / "new-folder" / "mine.db"  # neither folder nor file exist yet
    monkeypatch.setenv("BOOKINGS_DB", str(configured))

    with TestClient(create_app()) as first:
        assert first.post("/bookings", json=LUNCH).status_code == 201
    assert configured.exists()

    with TestClient(create_app()) as restarted:
        listed = restarted.get("/bookings", params={"date": "2026-12-24"}).json()
    assert [b["title"] for b in listed] == ["Lunch with Stefan"]


def test_a_title_with_a_broken_unicode_character_is_rejected_not_a_crash(client):
    body = b'{"date": "2026-12-24", "time": "12:00", "title": "lunch \\ud800"}'

    response = client.post("/bookings", content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    assert "title" in str(response.json()["detail"])


def test_the_tests_never_touch_the_default_database(client):
    default = PROJECT / "data" / "bookings.db"
    before = default.stat().st_mtime_ns if default.exists() else None

    with TestClient(create_app()) as unconfigured:
        assert unconfigured.post("/bookings", json=LUNCH).status_code == 201

    assert (default.stat().st_mtime_ns if default.exists() else None) == before


def test_without_a_setting_the_database_is_in_a_data_folder_beside_the_server(tmp_path, monkeypatch):
    # Load a copy of the server from a scratch folder, so "beside the server" is that folder.
    shutil.copy(PROJECT / "main.py", tmp_path / "main_copy.py")
    spec = importlib.util.spec_from_file_location("main_copy", tmp_path / "main_copy.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    monkeypatch.delenv("BOOKINGS_DB")

    with TestClient(server.create_app()) as client:
        assert client.post("/bookings", json=LUNCH).status_code == 201

    assert (tmp_path / "data" / "bookings.db").exists()
    assert "data/" in (PROJECT / ".gitignore").read_text().split()
