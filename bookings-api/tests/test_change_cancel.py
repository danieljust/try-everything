"""Change, cancel, drop out, notices, and the member and thing lists. Tested through the HTTP API."""

import contextlib
import sqlite3
import threading

import pytest
from fastapi.testclient import TestClient

import main
from main import create_app

DAY = "2026-12-24"
DEV_SERVER = "http://localhost:5173"


def new(time="12:00", duration=30, title="Walk", date=DAY, members=("Alice",), things=()):
    return {
        "date": date, "time": time, "title": title, "duration": duration,
        "members": list(members), "things": list(things),
    }


def make(client, **kwargs):
    reply = client.post("/bookings", json=new(**kwargs))
    assert reply.status_code == 201, reply.text
    return reply.json()["id"]


def shown(client, date=DAY):
    return client.get("/bookings", params={"dayFrom": date, "dayTo": date}).json()


def notices_of(client):
    return client.get("/notices").json()


@pytest.fixture
def app(tmp_path):
    return create_app(db_path=tmp_path / "changes.db")


@pytest.fixture
def member(app, sign_in):
    """A client signed in as the named Member. Each one keeps its own session cookie."""

    def signed_in_as(name, pin="1234"):
        test_client = TestClient(app)
        sign_in(test_client, member=name, pin=pin)
        return test_client

    return signed_in_as


@pytest.fixture
def alice(member):
    return member("Alice")


@pytest.fixture
def bob(member):
    return member("Bob")


# Change: PATCH /bookings/{id}


def test_changing_each_field_returns_the_booking_and_saves_it(bob):
    booking_id = make(bob, title="Walk", members=["Bob"])

    reply = bob.patch(
        f"/bookings/{booking_id}",
        json={
            "date": "2026-12-25", "time": "13:00", "duration": 45, "title": "Long walk",
            "members": ["bob", "alice"], "things": ["PS5"],
        },
    )

    expected = {
        "id": booking_id, "date": "2026-12-25", "time": "13:00", "title": "Long walk", "duration": 45,
        "members": ["Alice", "Bob"], "things": ["PS5"], "made_by": "Bob",
    }
    assert reply.status_code == 200
    assert reply.json() == expected
    assert shown(bob, "2026-12-25") == [expected]
    assert shown(bob) == []


def test_a_partial_change_keeps_the_other_fields(bob):
    booking_id = make(bob, title="Walk", time="09:00", duration=60, members=["Bob"], things=["car"])

    reply = bob.patch(f"/bookings/{booking_id}", json={"title": "Brisk walk"})

    assert reply.status_code == 200
    assert reply.json() == {
        "id": booking_id, "date": DAY, "time": "09:00", "title": "Brisk walk", "duration": 60,
        "members": ["Bob"], "things": ["car"], "made_by": "Bob",
    }


@pytest.mark.parametrize(
    "change",
    [
        {"date": "2026-02-30"},
        {"time": "25:00"},
        {"duration": 14},
        {"duration": "60"},
        {"title": "   "},
        {"title": "x" * 201},
        {"members": []},
        {"members": ["Carol"]},
        {"things": ["bike"]},
        {"time": "23:50"},  # 30 minutes from here runs past midnight
        {"title": None},
        {"date": None},
        {"time": None},
        {"duration": None},
        {"members": None},
        {"things": None},
    ],
)
def test_a_change_is_validated_like_a_new_booking_and_nothing_changes(alice, change):
    booking_id = make(alice, members=["Alice"], things=["car"])
    before = shown(alice)

    reply = alice.patch(f"/bookings/{booking_id}", json=change)

    assert reply.status_code == 422
    assert shown(alice) == before


def test_a_change_past_midnight_says_why(alice):
    booking_id = make(alice, time="12:00")

    reply = alice.patch(f"/bookings/{booking_id}", json={"time": "23:50"})

    assert reply.status_code == 422
    assert "midnight" in str(reply.json()["detail"]).lower()


def test_removing_every_member_is_refused(alice):
    booking_id = make(alice, members=["Alice"])

    reply = alice.patch(f"/bookings/{booking_id}", json={"members": []})

    assert reply.status_code == 422
    assert "members" in str(reply.json()["detail"])
    assert shown(alice)[0]["members"] == ["Alice"]


def test_a_change_that_clashes_is_refused_and_nothing_changes(alice, bob):
    make(alice, time="10:00", duration=60, title="Dentist")
    booking_id = make(alice, time="12:00", title="Walk", members=["Alice", "Bob"])
    before = shown(alice)
    bob_notices = notices_of(bob)

    reply = alice.patch(f"/bookings/{booking_id}", json={"time": "10:15"})

    assert reply.status_code == 409
    assert reply.json()["clashing_booking"]["title"] == "Dentist"
    assert reply.json()["busy"] == ["Alice"]
    assert shown(alice) == before
    assert notices_of(bob) == bob_notices


def test_moving_a_booking_onto_a_busy_member_clashes_and_names_them(alice, bob):
    make(bob, time="12:00", duration=60, title="Bob's hour", members=["Bob"])
    booking_id = make(alice, time="09:00", title="Coffee", members=["Alice"])

    reply = alice.patch(f"/bookings/{booking_id}", json={"time": "12:15", "members": ["Alice", "Bob"]})

    assert reply.status_code == 409
    assert reply.json()["busy"] == ["Bob"]
    assert shown(alice)[0]["members"] == ["Alice"]


def test_a_booking_does_not_clash_with_itself(alice):
    booking_id = make(alice, time="10:00", duration=30)

    reply = alice.patch(f"/bookings/{booking_id}", json={"duration": 60})

    assert reply.status_code == 200
    assert reply.json()["duration"] == 60


def test_the_maker_can_change_a_booking_made_for_someone_else(alice):
    booking_id = make(alice, members=["Bob"])

    reply = alice.patch(f"/bookings/{booking_id}", json={"title": "Dentist"})

    assert reply.status_code == 200
    assert reply.json()["made_by"] == "Alice"


def test_a_member_can_change_a_booking_made_by_someone_else(alice, bob):
    booking_id = make(alice, members=["Bob"])

    reply = bob.patch(f"/bookings/{booking_id}", json={"title": "Dentist"})

    assert reply.status_code == 200
    assert reply.json()["title"] == "Dentist"
    assert reply.json()["made_by"] == "Alice"


def test_made_by_cannot_be_sent_and_never_changes(alice, bob):
    booking_id = make(alice, members=["Bob"])

    reply = bob.patch(f"/bookings/{booking_id}", json={"title": "Dentist", "made_by": "Bob"})

    assert reply.status_code == 422
    assert "made_by" in str(reply.json()["detail"])
    assert shown(alice)[0]["made_by"] == "Alice"
    assert shown(alice)[0]["title"] == "Walk"


def test_a_change_that_changes_nothing_creates_no_notice(alice, bob):
    booking_id = make(alice, title="Walk", members=["Bob"])
    before = notices_of(bob)

    same_title = alice.patch(f"/bookings/{booking_id}", json={"title": "Walk"})
    same_members = alice.patch(f"/bookings/{booking_id}", json={"members": ["Bob"]})
    empty = alice.patch(f"/bookings/{booking_id}", json={})

    assert same_title.status_code == same_members.status_code == empty.status_code == 200
    assert notices_of(bob) == before


# Cancel: DELETE /bookings/{id}


def test_cancelling_removes_the_booking_for_everyone(alice, bob):
    booking_id = make(alice, title="Lunch", time="12:00", members=["Alice", "Bob"])

    reply = alice.delete(f"/bookings/{booking_id}")

    assert reply.status_code == 204
    assert shown(alice) == []
    assert shown(bob) == []
    assert notices_of(bob)[0]["text"] == "Alice cancelled 'Lunch' on 2026-12-24 at 12:00."


def test_the_maker_can_cancel_a_booking_made_for_someone_else(alice):
    booking_id = make(alice, members=["Bob"])

    assert alice.delete(f"/bookings/{booking_id}").status_code == 204
    assert shown(alice) == []


def test_a_member_can_cancel_a_booking_and_the_others_are_told(alice, bob):
    booking_id = make(alice, title="Lunch", time="12:00", members=["Alice", "Bob"])

    assert bob.delete(f"/bookings/{booking_id}").status_code == 204
    assert notices_of(alice)[0]["text"] == "Bob cancelled 'Lunch' on 2026-12-24 at 12:00."


def test_cancelling_twice_is_404(alice):
    booking_id = make(alice)
    alice.delete(f"/bookings/{booking_id}")

    assert alice.delete(f"/bookings/{booking_id}").status_code == 404


# Drop out: POST /bookings/{id}/drop-out


def test_a_member_drops_out_and_the_booking_stays_for_the_others(alice, bob):
    booking_id = make(alice, title="Drive", members=["Alice", "Bob"], things=["car"])

    reply = bob.post(f"/bookings/{booking_id}/drop-out")

    assert reply.status_code == 204
    assert shown(alice) == [{
        "id": booking_id, "date": DAY, "time": "12:00", "title": "Drive", "duration": 30,
        "members": ["Alice"], "things": ["car"], "made_by": "Alice",
    }]
    assert notices_of(alice)[0]["text"] == "Bob dropped out of 'Drive' on 2026-12-24 at 12:00."


def test_the_last_member_dropping_out_cancels_the_booking(alice, bob):
    booking_id = make(alice, members=["Bob"], things=[])

    assert bob.post(f"/bookings/{booking_id}/drop-out").status_code == 204
    assert shown(alice) == []


def test_a_maker_who_is_not_a_member_cannot_drop_out(alice):
    booking_id = make(alice, members=["Bob"])

    reply = alice.post(f"/bookings/{booking_id}/drop-out")

    assert reply.status_code == 403
    assert shown(alice)[0]["members"] == ["Bob"]


def test_someone_who_dropped_out_can_no_longer_change_the_booking(alice, bob):
    booking_id = make(alice, members=["Alice", "Bob"])
    bob.post(f"/bookings/{booking_id}/drop-out")

    assert bob.patch(f"/bookings/{booking_id}", json={"title": "Mine now"}).status_code == 403


# Permissions and errors shared by the operations


@pytest.mark.parametrize(
    "operation",
    [
        lambda c, i: c.patch(f"/bookings/{i}", json={"title": "Hijacked"}),
        lambda c, i: c.delete(f"/bookings/{i}"),
        lambda c, i: c.post(f"/bookings/{i}/drop-out"),
    ],
    ids=["change", "cancel", "drop-out"],
)
def test_someone_outside_the_booking_is_refused_and_nothing_changes(alice, bob, operation):
    booking_id = make(bob, title="Bob's own", members=["Bob"])
    before = shown(bob)

    reply = operation(alice, booking_id)

    assert reply.status_code == 403
    assert shown(bob) == before


@pytest.mark.parametrize(
    "operation",
    [
        lambda c, i: c.patch(f"/bookings/{i}", json={"title": "x"}),
        lambda c, i: c.delete(f"/bookings/{i}"),
        lambda c, i: c.post(f"/bookings/{i}/drop-out"),
    ],
    ids=["change", "cancel", "drop-out"],
)
def test_an_unknown_booking_is_404(alice, operation):
    assert operation(alice, 999).status_code == 404


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("patch", "/bookings/1", {"title": "x"}),
        ("delete", "/bookings/1", None),
        ("post", "/bookings/1/drop-out", None),
        ("get", "/notices", None),
        ("post", "/notices/read", {"ids": [1]}),
        ("get", "/members", None),
        ("get", "/things", None),
    ],
)
def test_signed_out_is_401_for_every_new_route(app, method, path, body):
    kwargs = {"json": body} if body is not None else {}

    reply = getattr(TestClient(app), method)(path, **kwargs)

    assert reply.status_code == 401


# Notices: GET /notices and POST /notices/read


def test_a_booking_made_for_someone_notifies_them_but_not_the_maker(alice, bob):
    make(alice, title="Walk", date="2026-12-24", time="12:00", members=["Bob"])

    notes = notices_of(bob)
    assert len(notes) == 1
    assert notes[0]["text"] == "Alice booked 'Walk' on 2026-12-24 at 12:00."
    assert notices_of(alice) == []


def test_a_booking_only_for_yourself_notifies_nobody(alice, bob):
    make(alice, members=["Alice"])

    assert notices_of(alice) == []
    assert notices_of(bob) == []


def test_a_change_notifies_a_member_it_removes(alice, bob):
    booking_id = make(alice, title="Walk", members=["Bob"])

    alice.patch(f"/bookings/{booking_id}", json={"members": ["Alice"]})

    assert notices_of(bob)[0]["text"] == "Alice removed you from 'Walk' on 2026-12-24 at 12:00."
    assert notices_of(alice) == []


def test_a_change_notifies_a_member_it_adds_and_never_the_one_who_acted(alice, bob):
    booking_id = make(alice, title="Walk", members=["Alice"])

    reply = alice.patch(f"/bookings/{booking_id}", json={"members": ["Alice", "Bob"], "title": "Long walk"})

    assert reply.status_code == 200
    assert notices_of(bob)[0]["text"] == "Alice added you to 'Long walk' on 2026-12-24 at 12:00."
    assert notices_of(alice) == []


def test_a_member_who_changes_a_booking_is_not_told_but_its_maker_is(alice, bob):
    booking_id = make(alice, title="Walk", members=["Bob"])
    bob_before = notices_of(bob)

    assert bob.patch(f"/bookings/{booking_id}", json={"title": "Dentist"}).status_code == 200

    assert notices_of(bob) == bob_before
    assert notices_of(alice)[0]["text"] == "Bob changed 'Dentist' on 2026-12-24 at 12:00."


def test_a_refused_change_creates_no_notice_at_all(alice, bob):
    make(alice, time="10:00", duration=60, members=["Alice", "Bob"])
    booking_id = make(alice, time="12:00", members=["Bob"])
    before = notices_of(bob)

    reply = alice.patch(f"/bookings/{booking_id}", json={"time": "10:15"})

    assert reply.status_code == 409
    assert notices_of(bob) == before


def test_notices_are_newest_first_with_the_fields_listed(alice, bob):
    make(alice, title="First", time="09:00", members=["Bob"])
    make(alice, title="Second", time="10:00", members=["Bob"])

    notes = notices_of(bob)

    assert [note["text"] for note in notes] == [
        "Alice booked 'Second' on 2026-12-24 at 10:00.",
        "Alice booked 'First' on 2026-12-24 at 09:00.",
    ]
    assert set(notes[0]) == {"id", "text", "created_at", "read"}
    assert notes[0]["read"] is False
    assert isinstance(notes[0]["created_at"], str) and notes[0]["created_at"]


def test_marking_read_changes_only_your_own_notices(alice, bob):
    make(alice, members=["Bob"])  # Bob gets a notice
    make(bob, members=["Alice"])  # Alice gets a notice
    alices_id = notices_of(alice)[0]["id"]
    bobs_id = notices_of(bob)[0]["id"]

    reply = bob.post("/notices/read", json={"ids": [alices_id, bobs_id]})

    assert reply.status_code == 204
    assert [note["read"] for note in notices_of(bob)] == [True]
    assert [note["read"] for note in notices_of(alice)] == [False]


@pytest.mark.parametrize("body", [{"ids": []}, {"ids": [9999]}])
def test_marking_read_with_nothing_of_yours_is_not_an_error(bob, body):
    assert bob.post("/notices/read", json=body).status_code == 204


def test_marking_read_needs_a_list_of_whole_numbers(bob):
    assert bob.post("/notices/read", json={"ids": ["1"]}).status_code == 422


# Members and things for the web UI


def test_members_and_things_are_listed_for_a_signed_in_member(alice):
    assert alice.get("/members").json() == ["Alice", "Bob"]
    assert alice.get("/things").json() == ["car", "PS5"]


# CORS and concurrency


def test_the_dev_server_may_send_patch_and_delete(alice):
    booking_id = make(alice)

    preflight = alice.options(f"/bookings/{booking_id}", headers={
        "Origin": DEV_SERVER, "Access-Control-Request-Method": "PATCH",
        "Access-Control-Request-Headers": "content-type",
    })
    cancel = alice.options(f"/bookings/{booking_id}", headers={
        "Origin": DEV_SERVER, "Access-Control-Request-Method": "DELETE",
    })

    assert preflight.status_code == cancel.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == DEV_SERVER
    assert "PATCH" in preflight.headers["access-control-allow-methods"]
    assert "DELETE" in cancel.headers["access-control-allow-methods"]


def test_two_changes_racing_for_the_same_slot_leave_exactly_one(tmp_path, sign_in):
    """Without one immediate transaction for the check and the write, both moves would pass the clash check."""
    for round_number in range(3):
        app = create_app(db_path=tmp_path / f"race{round_number}.db")
        client = TestClient(app)
        sign_in(client)
        first = make(client, time="09:00", title="Early")
        second = make(client, time="11:00", title="Late")
        barrier = threading.Barrier(2)
        statuses = []
        lock = threading.Lock()

        def move(booking_id):
            barrier.wait()
            status = client.patch(f"/bookings/{booking_id}", json={"time": "12:00"}).status_code
            with lock:
                statuses.append(status)

        threads = [threading.Thread(target=move, args=(booking_id,)) for booking_id in (first, second)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert sorted(statuses) == [200, 409]
        times = sorted(b["time"] for b in shown(client))
        assert times.count("12:00") == 1 and len(times) == 2  # the loser stays where it was


# Round 1 fixes: what each notice says, what a change checks, and what must never be half done


def test_a_move_says_the_old_date_and_time(alice, bob):
    booking_id = make(alice, title="Walk", members=["Alice", "Bob"])

    alice.patch(f"/bookings/{booking_id}", json={"date": "2026-12-25", "time": "13:00"})

    assert notices_of(bob)[0]["text"] == (
        "Alice moved 'Walk' on 2026-12-25 at 13:00 from 2026-12-24 at 12:00."
    )


def test_a_change_that_does_not_move_it_says_what_is_now_true(alice, bob):
    booking_id = make(alice, title="Walk", members=["Alice", "Bob"])

    alice.patch(f"/bookings/{booking_id}", json={"duration": 45})

    assert notices_of(bob)[0]["text"] == "Alice changed 'Walk' on 2026-12-24 at 12:00."


def test_a_change_of_things_alone_is_kept(alice):
    booking_id = make(alice, members=["Alice"], things=["car"])

    reply = alice.patch(f"/bookings/{booking_id}", json={"things": ["PS5"]})

    assert reply.status_code == 200
    assert shown(alice)[0]["things"] == ["PS5"]


def test_moving_onto_a_thing_that_is_busy_clashes_and_names_it(alice, bob):
    make(bob, time="12:00", duration=60, title="Drive", members=["Bob"], things=["car"])
    booking_id = make(alice, time="09:00", title="Errand", members=["Alice"], things=["car"])

    reply = alice.patch(f"/bookings/{booking_id}", json={"time": "12:15"})

    assert reply.status_code == 409
    assert reply.json()["busy"] == ["car"]
    assert reply.json()["clashing_booking"]["title"] == "Drive"
    assert shown(alice)[0]["time"] == "09:00"


def test_moving_to_another_day_checks_that_day(alice):
    make(alice, date="2026-12-25", time="12:00", title="Already there", members=["Alice"])
    booking_id = make(alice, date="2026-12-24", time="12:00", title="Walk", members=["Alice"])

    clash = alice.patch(f"/bookings/{booking_id}", json={"date": "2026-12-25"})
    free = alice.patch(f"/bookings/{booking_id}", json={"date": "2026-12-25", "time": "14:00"})

    assert clash.status_code == 409
    assert clash.json()["clashing_booking"]["title"] == "Already there"
    assert free.status_code == 200
    assert shown(alice, "2026-12-24") == []


def test_the_last_member_dropping_out_tells_the_maker(alice, bob):
    booking_id = make(alice, title="Walk", members=["Bob"])

    assert bob.post(f"/bookings/{booking_id}/drop-out").status_code == 204

    assert shown(alice) == []
    assert notices_of(alice)[0]["text"] == "Bob dropped out of 'Walk' on 2026-12-24 at 12:00."


def test_the_maker_is_told_when_a_member_cancels_it(alice, bob):
    booking_id = make(alice, title="Walk", members=["Bob"])

    assert bob.delete(f"/bookings/{booking_id}").status_code == 204

    assert notices_of(alice)[0]["text"] == "Bob cancelled 'Walk' on 2026-12-24 at 12:00."


def test_a_day_listing_is_read_in_one_snapshot(app, alice, tmp_path, monkeypatch):
    """While the listing reads a booking's members, no other connection may write: the read holds one snapshot."""
    make(alice, time="09:00", title="Early", members=["Alice"])
    make(alice, time="10:00", title="Late", members=["Alice"])
    real_attached = main.attached
    outcomes = []

    def try_to_write_between_reads(db, booking_id):
        try:
            with contextlib.closing(sqlite3.connect(tmp_path / "changes.db", timeout=0)) as other, other:
                other.execute("UPDATE bookings SET title = 'changed under the read' WHERE id = ?", (booking_id,))
            outcomes.append("written")
        except sqlite3.OperationalError:
            outcomes.append("locked")
        return real_attached(db, booking_id)

    monkeypatch.setattr(main, "attached", try_to_write_between_reads)

    reply = alice.get("/bookings", params={"dayFrom": DAY, "dayTo": DAY})

    assert reply.status_code == 200
    assert outcomes == ["locked", "locked"]
    assert sorted(b["title"] for b in reply.json()) == ["Early", "Late"]


@pytest.mark.parametrize("operation", ["change", "cancel", "drop-out"])
def test_no_other_writer_gets_in_while_an_operation_is_checked_and_saved(
    app, alice, bob, tmp_path, monkeypatch, operation
):
    """The check and the write share one transaction: another writer is refused until it ends."""
    booking_id = make(alice, title="Walk", members=["Alice", "Bob"])
    real_notify = main.notify
    outcomes = []

    def try_another_writer(*args, **kwargs):
        try:
            with contextlib.closing(sqlite3.connect(tmp_path / "changes.db", timeout=0)) as other, other:
                other.execute("UPDATE bookings SET title = 'sneaked in' WHERE id = ?", (booking_id,))
            outcomes.append("written")
        except sqlite3.OperationalError:
            outcomes.append("locked")
        return real_notify(*args, **kwargs)

    monkeypatch.setattr(main, "notify", try_another_writer)

    if operation == "change":
        reply = alice.patch(f"/bookings/{booking_id}", json={"title": "Dentist"})
    elif operation == "cancel":
        reply = alice.delete(f"/bookings/{booking_id}")
    else:
        reply = bob.post(f"/bookings/{booking_id}/drop-out")

    assert reply.status_code in (200, 204)
    assert outcomes == ["locked"]
    assert all(b["title"] != "sneaked in" for b in shown(alice))


@pytest.mark.parametrize(
    "method, path, body",
    [
        ("patch", "/bookings/9223372036854775808", {"title": "x"}),
        ("patch", "/bookings/99999999999999999999", {"title": "x"}),
        ("patch", "/bookings/0", {"title": "x"}),
        ("delete", "/bookings/99999999999999999999", None),
        ("delete", "/bookings/-1", None),
        ("post", "/bookings/99999999999999999999/drop-out", None),
    ],
)
def test_an_id_out_of_range_is_422_not_a_crash(alice, method, path, body):
    kwargs = {"json": body} if body is not None else {}

    reply = getattr(alice, method)(path, **kwargs)

    assert reply.status_code == 422


@pytest.mark.parametrize(
    "body, status",
    [
        ({"ids": [10**30]}, 422),
        ({"ids": [0]}, 422),
        ({"ids": list(range(1, 502))}, 422),  # more than 500
        ({"ids": list(range(1, 501))}, 204),  # exactly 500 is fine
    ],
)
def test_mark_read_with_oversized_ids_or_a_huge_list_is_refused_not_a_crash(bob, body, status):
    assert bob.post("/notices/read", json=body).status_code == status


def test_a_change_with_an_unknown_field_is_422_and_changes_nothing(alice):
    booking_id = make(alice, title="Walk")

    reply = alice.patch(f"/bookings/{booking_id}", json={"title": "Dentist", "colour": "red"})

    assert reply.status_code == 422
    assert shown(alice)[0]["title"] == "Walk"
