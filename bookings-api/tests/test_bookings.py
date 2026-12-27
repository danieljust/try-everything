import contextlib
import importlib.util
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import MEMBERS, THINGS, create_app

PROJECT = Path(__file__).parent.parent
DEV_SERVER = "http://localhost:5173"
STRANGER = "http://evil.example"
PREFLIGHT = {"Access-Control-Request-Method": "POST", "Access-Control-Request-Headers": "content-type"}
LUNCH = {"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan", "members": ["Alice"]}
LUNCH_RECORD = {**LUNCH, "duration": 30, "things": [], "made_by": "Alice"}


def booking(time, duration, title="Booking", date="2026-12-24", members=("Alice",), things=()):
    return {
        "date": date, "time": time, "title": title, "duration": duration,
        "members": list(members), "things": list(things),
    }


def test_creating_a_booking_returns_it_with_an_id(client):
    response = client.post("/bookings", json=LUNCH)

    assert response.status_code == 201
    assert response.json() == {"id": 1, **LUNCH_RECORD}


def test_listing_a_day_returns_its_bookings(client):
    client.post("/bookings", json=LUNCH)

    response = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"})

    assert response.status_code == 200
    assert response.json() == [{"id": 1, **LUNCH_RECORD}]


def test_a_day_is_sorted_by_time(client):
    for time, title in [("15:00", "Dentist"), ("09:00", "Standup"), ("09:30", "Coffee")]:
        client.post("/bookings", json={"date": "2026-12-24", "time": time, "title": title, "members": ["Alice"]})

    response = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"})

    assert [(b["time"], b["title"]) for b in response.json()] == [
        ("09:00", "Standup"),
        ("09:30", "Coffee"),
        ("15:00", "Dentist"),
    ]


def test_a_day_with_no_bookings_is_an_empty_list(client):
    response = client.get("/bookings", params={"dayFrom": "2026-12-25", "dayTo": "2026-12-25"})

    assert response.status_code == 200
    assert response.json() == []


def test_bookings_on_other_days_are_not_listed(client):
    client.post("/bookings", json=LUNCH)
    client.post("/bookings", json={**LUNCH, "date": "2026-12-25", "title": "Boxing day"})

    response = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"})

    assert [b["title"] for b in response.json()] == ["Lunch with Stefan"]


def test_two_bookings_get_distinct_ids(client):
    first = client.post("/bookings", json=LUNCH)
    second = client.post("/bookings", json=booking("15:00", 30, "Dentist"))

    assert first.status_code == second.status_code == 201
    assert first.json()["id"] != second.json()["id"]


def test_two_bookings_at_the_same_date_and_time_clash(client):
    first = client.post("/bookings", json=LUNCH)
    second = client.post("/bookings", json=LUNCH)

    assert first.status_code == 201
    assert second.status_code == 409
    assert second.json()["clashing_booking"] == {
        "id": 1, "time": "12:00", "duration": 30, "title": "Lunch with Stefan", "members": ["Alice"], "things": [],
        "made_by": "Alice",
    }
    assert second.json()["busy"] == ["Alice"]
    assert len(client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()) == 1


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


@pytest.mark.parametrize("params", [
    {}, {"date": "2026-12-24"}, {"dayFrom": "2026-12-24"}, {"dayTo": "2026-12-24"},
    {"dayFrom": "2026-02-30", "dayTo": "2026-03-01"}, {"dayFrom": "soon", "dayTo": "soon"},
    {"dayFrom": "2026-12-25", "dayTo": "2026-12-24"},
])
def test_listing_needs_a_valid_date(client, params):
    assert client.get("/bookings", params=params).status_code == 422


def test_a_range_lists_both_ends_in_date_then_time_order(client):
    for date, time in [("2026-12-27", "09:00"), ("2026-12-26", "15:00"), ("2026-12-24", "12:00"),
                       ("2026-12-26", "08:00"), ("2026-12-23", "09:00"), ("2026-12-28", "09:00")]:
        client.post("/bookings", json=booking(time, 30, date=date))

    listed = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-27"}).json()

    assert [(item["date"], item["time"]) for item in listed] == [
        ("2026-12-24", "12:00"), ("2026-12-26", "08:00"), ("2026-12-26", "15:00"), ("2026-12-27", "09:00")]


def allow_origin(response):
    return response.headers.get("access-control-allow-origin")


def test_the_default_dev_server_origin_is_allowed(client):
    simple = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}, headers={"Origin": DEV_SERVER})
    preflight = client.options("/bookings", headers={"Origin": DEV_SERVER, **PREFLIGHT})

    assert allow_origin(simple) == DEV_SERVER
    assert preflight.status_code == 200 and allow_origin(preflight) == DEV_SERVER


def test_other_origins_get_no_cors_headers(client):
    simple = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}, headers={"Origin": STRANGER})
    preflight = client.options("/bookings", headers={"Origin": STRANGER, **PREFLIGHT})

    assert allow_origin(simple) is None
    assert allow_origin(preflight) is None


def test_cors_origins_setting_replaces_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "http://localhost:3000, https://app.example")
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        params = {"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}
        for origin in ["http://localhost:3000", "https://app.example"]:
            assert allow_origin(client.get("/bookings", params=params, headers={"Origin": origin})) == origin
        assert allow_origin(client.get("/bookings", params=params, headers={"Origin": DEV_SERVER})) is None


def test_the_bookings_db_setting_picks_the_file_and_bookings_survive_a_restart(tmp_path, monkeypatch, sign_in):
    configured = tmp_path / "new-folder" / "mine.db"  # neither folder nor file exist yet
    monkeypatch.setenv("BOOKINGS_DB", str(configured))

    with TestClient(create_app()) as first:
        sign_in(first)
        assert first.post("/bookings", json=LUNCH).status_code == 201
    assert configured.exists()

    with TestClient(create_app()) as restarted:
        sign_in(restarted)
        listed = restarted.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()
    assert [b["title"] for b in listed] == ["Lunch with Stefan"]


def test_a_title_with_a_broken_unicode_character_is_rejected_not_a_crash(client):
    body = b'{"date": "2026-12-24", "time": "12:00", "title": "lunch \\ud800"}'

    response = client.post("/bookings", content=body, headers={"Content-Type": "application/json"})

    assert response.status_code == 422
    assert "title" in str(response.json()["detail"])


def test_the_tests_never_touch_the_default_database(sign_in):
    default = PROJECT / "data" / "bookings.db"
    before = default.stat().st_mtime_ns if default.exists() else None

    with TestClient(create_app()) as unconfigured:
        sign_in(unconfigured)
        assert unconfigured.post("/bookings", json=LUNCH).status_code == 201

    assert (default.stat().st_mtime_ns if default.exists() else None) == before


def test_without_a_setting_the_database_is_in_a_data_folder_beside_the_server(tmp_path, monkeypatch, sign_in):
    # Load a copy of the server from a scratch folder, so "beside the server" is that folder.
    shutil.copy(PROJECT / "main.py", tmp_path / "main_copy.py")
    spec = importlib.util.spec_from_file_location("main_copy", tmp_path / "main_copy.py")
    server = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(server)
    monkeypatch.delenv("BOOKINGS_DB")

    with TestClient(server.create_app()) as client:
        sign_in(client)
        assert client.post("/bookings", json=LUNCH).status_code == 201

    assert (tmp_path / "data" / "bookings.db").exists()
    assert "data/" in (PROJECT / ".gitignore").read_text().split()


# Durations: how long a booking lasts, in whole minutes.


def test_a_booking_without_a_duration_lasts_30_minutes(client):
    response = client.post("/bookings", json=LUNCH)

    assert response.status_code == 201
    assert response.json()["duration"] == 30


def test_a_duration_given_in_minutes_is_kept_and_listed(client):
    response = client.post("/bookings", json={**LUNCH, "duration": 90})

    assert response.status_code == 201
    assert response.json()["duration"] == 90
    listed = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()
    assert listed == [{"id": 1, **LUNCH_RECORD, "duration": 90}]


def test_the_shortest_allowed_duration_is_15_minutes(client):
    assert client.post("/bookings", json={**LUNCH, "duration": 15}).status_code == 201


@pytest.mark.parametrize("duration", [14, 0, -30])
def test_a_duration_under_15_minutes_is_rejected(client, duration):
    response = client.post("/bookings", json={**LUNCH, "duration": duration})

    assert response.status_code == 422
    assert "duration" in str(response.json()["detail"])


@pytest.mark.parametrize("duration", [30.5, "soon", "60", True, None])
def test_a_duration_that_is_not_a_whole_number_is_rejected(client, duration):
    response = client.post("/bookings", json={**LUNCH, "duration": duration})

    assert response.status_code == 422
    assert "duration" in str(response.json()["detail"])


# Midnight: a booking must end by midnight of its own day.


def test_a_booking_that_runs_past_midnight_is_rejected_with_a_reason(client):
    response = client.post("/bookings", json={**LUNCH, "time": "13:00", "duration": 1440})

    assert response.status_code == 422
    assert "midnight" in str(response.json()["detail"]).lower()
    assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json() == []


def test_a_booking_that_ends_exactly_at_midnight_is_accepted(client):
    assert client.post("/bookings", json={**LUNCH, "time": "23:45", "duration": 15}).status_code == 201


def test_a_booking_one_minute_past_midnight_is_rejected(client):
    assert client.post("/bookings", json={**LUNCH, "time": "23:46", "duration": 15}).status_code == 422


def test_a_whole_day_booking_from_midnight_is_accepted(client):
    response = client.post("/bookings", json={**LUNCH, "time": "00:00", "duration": 1440})

    assert response.status_code == 201
    assert response.json()["duration"] == 1440


# Overlap: a booking may not overlap another on the same day.


def test_a_booking_that_starts_at_the_same_time_as_another_clashes(client):
    client.post("/bookings", json=booking("10:00", 60, "Dentist"))

    response = client.post("/bookings", json=booking("10:00", 30, "Haircut"))

    assert response.status_code == 409
    assert response.json()["clashing_booking"] == {
        "id": 1, "time": "10:00", "duration": 60, "title": "Dentist", "members": ["Alice"], "things": [], "made_by": "Alice",
    }


def test_a_booking_inside_another_clashes(client):
    client.post("/bookings", json=booking("10:00", 120, "Workshop"))

    response = client.post("/bookings", json=booking("10:30", 30, "Coffee"))

    assert response.status_code == 409
    assert response.json()["clashing_booking"]["title"] == "Workshop"


def test_a_booking_that_contains_another_clashes(client):
    client.post("/bookings", json=booking("10:15", 15, "Call"))

    response = client.post("/bookings", json=booking("10:00", 60, "Long meeting"))

    assert response.status_code == 409
    assert response.json()["clashing_booking"]["title"] == "Call"


def test_a_booking_that_overlaps_by_one_minute_clashes(client):
    client.post("/bookings", json=booking("10:00", 30, "Standup"))

    response = client.post("/bookings", json=booking("10:29", 30, "Review"))

    assert response.status_code == 409
    assert response.json()["clashing_booking"] == {
        "id": 1, "time": "10:00", "duration": 30, "title": "Standup", "members": ["Alice"], "things": [], "made_by": "Alice",
    }


def test_a_clashing_booking_is_not_stored(client):
    client.post("/bookings", json=booking("10:00", 30, "Standup"))

    client.post("/bookings", json=booking("10:29", 30, "Review"))

    listed = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()
    assert [b["title"] for b in listed] == ["Standup"]


def test_a_booking_on_another_day_at_the_same_time_does_not_clash(client):
    client.post("/bookings", json=booking("10:00", 30, "Standup"))

    response = client.post("/bookings", json=booking("10:00", 30, "Standup", date="2026-12-25"))

    assert response.status_code == 201


def test_back_to_back_bookings_are_accepted_in_both_orders(client):
    client.post("/bookings", json=booking("10:00", 30, "Standup"))

    after = client.post("/bookings", json=booking("10:30", 30, "Review"))
    before = client.post("/bookings", json=booking("09:30", 30, "Coffee"))

    assert after.status_code == 201
    assert before.status_code == 201


def test_the_openapi_schema_describes_the_create_responses(client):
    schema = client.get("/openapi.json").json()
    operation = schema["paths"]["/bookings"]["post"]

    assert operation["responses"]["201"]["content"]["application/json"]["schema"] == {
        "$ref": "#/components/schemas/Booking"
    }
    assert "409" in operation["responses"]


def test_the_openapi_schema_says_listing_needs_a_sign_in(client):
    schema = client.get("/openapi.json").json()

    assert "401" in schema["paths"]["/bookings"]["get"]["responses"]


def test_concurrent_identical_requests_create_exactly_one_booking(tmp_path, sign_in):
    """Without an immediate transaction, a dozen parallel requests all pass the overlap check."""
    for round_number in range(3):
        with TestClient(create_app(db_path=tmp_path / f"race{round_number}.db")) as client:
            sign_in(client)
            barrier = threading.Barrier(12)
            statuses = []
            lock = threading.Lock()

            def send():
                barrier.wait()
                status = client.post("/bookings", json=LUNCH).status_code
                with lock:
                    statuses.append(status)

            threads = [threading.Thread(target=send) for _ in range(12)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()

        assert sorted(statuses) == [201] + [409] * 11


# Members: who a Booking is for. Things: what it uses. A Member is needed; a Thing is never booked alone.

def test_a_booking_without_members_is_rejected(client):
    body = {key: value for key, value in LUNCH.items() if key != "members"}

    response = client.post("/bookings", json=body)

    assert response.status_code == 422
    assert "members" in str(response.json()["detail"])


def test_a_thing_without_a_member_is_rejected(client):
    body = {key: value for key, value in LUNCH.items() if key != "members"}

    response = client.post("/bookings", json={**body, "things": ["car"]})

    assert response.status_code == 422
    assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json() == []


@pytest.mark.parametrize(
    "members",
    [[], [""], ["   "], ["\u200b"], ["x" * 51], "Alice", None],
)
def test_an_empty_or_invalid_member_list_is_rejected(client, members):
    response = client.post("/bookings", json={**LUNCH, "members": members})

    assert response.status_code == 422
    assert "members" in str(response.json()["detail"])


def test_a_booking_without_things_has_none(client):
    response = client.post("/bookings", json=LUNCH)

    assert response.json()["things"] == []


def test_members_and_things_are_matched_regardless_of_case_and_returned_as_stored(client):
    response = client.post("/bookings", json={**LUNCH, "members": ["bob", "ALICE"], "things": ["ps5", "CAR"]})

    assert response.status_code == 201
    assert response.json()["members"] == ["Alice", "Bob"]
    assert response.json()["things"] == ["car", "PS5"]


def test_a_name_repeated_in_a_list_counts_once(client):
    response = client.post("/bookings", json={**LUNCH, "members": ["Alice", "alice"], "things": ["car", "CAR"]})

    assert response.status_code == 201
    assert response.json()["members"] == ["Alice"]
    assert response.json()["things"] == ["car"]


@pytest.mark.parametrize("field, value", [("members", ["Carol"]), ("things", ["bike"])])
def test_an_unknown_member_or_thing_is_rejected_and_nothing_is_stored(client, field, value):
    response = client.post("/bookings", json={**LUNCH, field: value})

    assert response.status_code == 422
    assert field in str(response.json()["detail"])
    assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json() == []


def test_different_members_can_be_busy_at_the_same_time(client):
    assert client.post("/bookings", json={**LUNCH, "members": ["Alice"]}).status_code == 201
    assert client.post("/bookings", json={**LUNCH, "members": ["Bob"]}).status_code == 201


def test_a_shared_member_in_an_overlapping_booking_clashes_and_names_them(client):
    client.post("/bookings", json=booking("12:00", 30, "Walk", members=["Alice", "Bob"], things=["car"]))

    response = client.post("/bookings", json=booking("12:15", 30, "Coffee", members=["Bob"]))

    assert response.status_code == 409
    assert response.json()["busy"] == ["Bob"]
    assert response.json()["clashing_booking"] == {
        "id": 1, "time": "12:00", "duration": 30, "title": "Walk", "members": ["Alice", "Bob"], "things": ["car"],
        "made_by": "Alice",
    }


def test_a_shared_thing_clashes_even_when_the_members_differ(client):
    client.post("/bookings", json=booking("12:00", 60, "Drive", members=["Alice"], things=["car"]))

    response = client.post("/bookings", json=booking("12:30", 30, "Drive to gym", members=["Bob"], things=["car"]))

    assert response.status_code == 409
    assert response.json()["busy"] == ["car"]


def test_busy_names_every_shared_member_and_thing(client):
    client.post("/bookings", json=booking("12:00", 60, "Movie night", members=["Alice", "Bob"], things=["car", "PS5"]))

    response = client.post(
        "/bookings", json=booking("12:30", 30, "Game", members=["Bob", "Alice"], things=["PS5", "car"])
    )

    assert response.status_code == 409
    assert response.json()["busy"] == ["Alice", "Bob", "car", "PS5"]


def test_a_booking_that_shares_no_member_or_thing_can_overlap_in_time(client):
    client.post("/bookings", json=booking("12:00", 60, "Drive", members=["Alice"], things=["car"]))

    response = client.post("/bookings", json=booking("12:30", 30, "Game", members=["Bob"], things=["PS5"]))

    assert response.status_code == 201


def test_a_shared_thing_back_to_back_is_accepted(client):
    client.post("/bookings", json=booking("12:00", 30, "Drive", members=["Alice"], things=["car"]))

    response = client.post("/bookings", json=booking("12:30", 30, "Drive back", members=["Bob"], things=["car"]))

    assert response.status_code == 201


def test_listing_a_day_returns_the_members_and_things_of_each_booking(client):
    client.post("/bookings", json=booking("09:00", 30, "Standup", members=["Alice"]))
    client.post("/bookings", json=booking("12:00", 60, "Drive", members=["Alice", "Bob"], things=["car"]))

    listed = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()

    assert [(b["title"], b["members"], b["things"]) for b in listed] == [
        ("Standup", ["Alice"], []),
        ("Drive", ["Alice", "Bob"], ["car"]),
    ]


def test_a_clash_is_found_behind_an_unrelated_overlapping_booking(client):
    client.post("/bookings", json=booking("12:00", 60, "Alice's hour", members=["Alice"]))
    client.post("/bookings", json=booking("12:00", 60, "Bob's hour", members=["Bob"]))

    response = client.post("/bookings", json=booking("12:30", 30, "Bob again", members=["Bob"]))

    assert response.status_code == 409
    assert response.json()["busy"] == ["Bob"]
    assert response.json()["clashing_booking"]["title"] == "Bob's hour"


def test_a_member_and_a_thing_added_straight_to_the_database_can_be_booked(tmp_path, sign_in):
    db = tmp_path / "added.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(f"INSERT INTO {MEMBERS} (name) VALUES ('Carol')")
        conn.execute(f"INSERT INTO {THINGS} (name) VALUES ('bike')")

    with TestClient(create_app(db_path=db)) as client:
        sign_in(client)
        response = client.post("/bookings", json={**LUNCH, "members": ["carol"], "things": ["BIKE"]})

    assert response.status_code == 201
    assert response.json()["members"] == ["Carol"]
    assert response.json()["things"] == ["bike"]


def test_a_name_removed_or_renamed_by_hand_stays_so_after_a_restart(tmp_path, sign_in):
    db = tmp_path / "edited.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute(f"UPDATE {MEMBERS} SET name = 'Robert' WHERE name = 'Bob'")
        conn.execute(f"DELETE FROM {THINGS} WHERE name = 'car'")

    with TestClient(create_app(db_path=db)) as restarted:
        sign_in(restarted)
        assert restarted.post("/bookings", json={**LUNCH, "members": ["Bob"]}).status_code == 422
        assert restarted.post("/bookings", json={**LUNCH, "members": ["Robert"]}).status_code == 201
        later = {**LUNCH, "date": "2026-12-25", "members": ["Alice"], "things": ["car"]}
        assert restarted.post("/bookings", json=later).status_code == 422


def test_the_start_members_and_things_survive_starting_again_on_the_same_database(tmp_path, sign_in):
    db = tmp_path / "start.db"
    with TestClient(create_app(db_path=db)):
        pass

    with TestClient(create_app(db_path=db)) as restarted:
        sign_in(restarted)
        response = restarted.post("/bookings", json={**LUNCH, "members": ["bob"], "things": ["ps5"]})

    assert response.status_code == 201
    assert response.json()["members"] == ["Bob"]
    assert response.json()["things"] == ["PS5"]


# Who made a Booking: the signed-in Member, who may book for others.


def test_a_booking_records_and_returns_who_made_it(client):
    response = client.post("/bookings", json=booking("12:00", 30, "Walk", members=["Bob"]))

    assert response.status_code == 201
    assert response.json()["made_by"] == "Alice"
    assert response.json()["members"] == ["Bob"]


def test_a_member_may_book_for_another_member_without_being_in_the_booking(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        sign_in(client, member="Alice")
        response = client.post("/bookings", json=booking("12:00", 30, "Dentist", members=["Bob"]))

    assert response.status_code == 201
    assert response.json()["made_by"] == "Alice"
    assert response.json()["members"] == ["Bob"]


def test_who_made_a_booking_is_listed_and_given_in_a_clash(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        sign_in(client, member="Bob")
        client.post("/bookings", json=booking("12:00", 60, "Bob's walk", members=["Bob"]))
        sign_in(client, member="Alice")
        clash = client.post("/bookings", json=booking("12:30", 30, "Alice's drop-in", members=["Bob"]))
        listed = client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()

    assert clash.status_code == 409
    assert clash.json()["clashing_booking"]["made_by"] == "Bob"
    assert [b["made_by"] for b in listed] == ["Bob"]


def test_who_made_a_booking_survives_a_restart(tmp_path, sign_in):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)) as first:
        sign_in(first, member="Bob")
        first.post("/bookings", json=booking("12:00", 30, "Walk", members=["Alice"]))

    with TestClient(create_app(db_path=db)) as restarted:
        sign_in(restarted, member="Alice")
        listed = restarted.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json()

    assert [(b["made_by"], b["members"]) for b in listed] == [("Bob", ["Alice"])]
