import datetime
import re
import sqlite3
import tempfile
import threading
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from main import ADMIN_CSP, create_app

STATIC = Path(__file__).parent.parent / "static"
ADMIN_COOKIE = "bookings_admin_session"
TODAY = datetime.date.today().isoformat()
YESTERDAY = (datetime.date.today() - datetime.timedelta(days=1)).isoformat()
TOMORROW = (datetime.date.today() + datetime.timedelta(days=1)).isoformat()


class Clock:
    """A clock the tests move by hand, so lockouts need no sleeping."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def admin_login(client, username="admin", password="admin"):
    return client.post("/admin/login", json={"username": username, "password": password})


def member_sign_in(client, member, pin="1234"):
    reply = client.post("/login", json={"member": member, "pin": pin})
    assert reply.status_code == 200, reply.text
    return reply.json()["token"]


def booking_for(client, member, date, title="Walk", things=()):
    reply = client.post("/bookings", json={
        "date": date, "time": "10:00", "title": title, "members": [member], "things": list(things),
    })
    assert reply.status_code == 201, reply.text
    return reply.json()


def admin_client(tmp_path, clock=None):
    kwargs = {"clock": clock} if clock else {}
    client = TestClient(create_app(db_path=tmp_path / "admin.db", **kwargs), client=("127.0.0.1", 50000))
    client.__enter__()
    reply = admin_login(client)
    assert reply.status_code == 200, reply.text
    return client


def close(client):
    client.__exit__(None, None, None)


# Sign-in to the admin panel

def test_the_admin_page_is_served_with_its_own_script_and_style(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        page = client.get("/admin")

        assert page.status_code == 200
        assert page.headers["content-type"].startswith("text/html")
        assert "/admin/static/admin.js" in page.text
        assert "/admin/static/admin.css" in page.text
        assert client.get("/admin/static/admin.js").status_code == 200
        assert client.get("/admin/static/admin.css").status_code == 200


def test_the_admin_script_inserts_names_with_textcontent_never_innerhtml():
    script = (STATIC / "admin.js").read_text()

    assert "innerHTML" not in script
    assert "textContent" in script


def test_the_default_admin_password_signs_in_with_an_httponly_strict_cookie(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        reply = admin_login(client)

        assert reply.status_code == 200
        cookie = reply.headers["set-cookie"].lower()
        assert ADMIN_COOKIE in cookie
        assert "httponly" in cookie
        assert "samesite=strict" in cookie
        assert client.get("/admin/api/members").status_code == 200


def test_the_password_can_be_set_with_environment_variables(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_USER", "boss")
    monkeypatch.setenv("ADMIN_PASSWORD", "s3cret-pass")
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        assert admin_login(client).status_code == 401
        assert admin_login(client, "boss", "admin").status_code == 401
        assert admin_login(client, "admin", "admin").status_code == 401
        assert admin_login(client, "boss", "s3cret-pass").status_code == 200


def test_a_wrong_username_and_a_wrong_password_get_the_same_refusal(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        wrong_user = admin_login(client, "root", "admin")
        wrong_password = admin_login(client, "admin", "nope")

    assert wrong_user.status_code == wrong_password.status_code == 401
    assert wrong_user.json() == wrong_password.json()


def test_the_admin_api_needs_an_admin_session(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        assert client.get("/admin/api/members").status_code == 401
        assert client.get("/admin/api/things").status_code == 401
        assert client.post("/admin/api/members", json={"name": "Carol"}).status_code == 401


def test_a_member_session_gives_no_admin_access(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        token = member_sign_in(client, "Alice")
        client.cookies.clear()
        client.cookies.set("bookings_session", token)

        assert client.get("/admin/api/members").status_code == 401
        assert client.post("/admin/api/members", json={"name": "Carol"}).status_code == 401


def test_an_admin_session_gives_no_member_access(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        admin_login(client)

        assert client.get("/bookings", params={"dayFrom": TOMORROW, "dayTo": TOMORROW}).status_code == 401
        assert client.get("/members").status_code == 401
        assert client.get("/me").status_code == 401


def test_logout_ends_the_admin_session_and_works_without_one(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        admin_login(client)
        assert client.post("/admin/logout").status_code == 204
        assert client.get("/admin/api/members").status_code == 401

        assert client.post("/admin/logout").status_code == 204


def test_an_admin_session_survives_a_restart_and_is_stored_only_as_a_hash(tmp_path):
    db = tmp_path / "a.db"
    with TestClient(create_app(db_path=db), client=("127.0.0.1", 50000)) as client:
        token = admin_login(client).headers["set-cookie"].split(f"{ADMIN_COOKIE}=")[1].split(";")[0]
    with TestClient(create_app(db_path=db), client=("127.0.0.1", 50000)) as client:
        client.cookies.set(ADMIN_COOKIE, token)
        assert client.get("/admin/api/members").status_code == 200

    stored = [row[0] for row in sqlite3.connect(db).execute("SELECT token_hash FROM admin_sessions")]
    assert stored and token not in stored


def test_five_wrong_admin_passwords_lock_the_panel_for_five_minutes_even_with_the_right_one(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "a.db", clock=clock), client=("127.0.0.1", 50000)) as client:
        for _ in range(5):
            assert admin_login(client, password="wrong").status_code == 401

        blocked = admin_login(client)
        assert blocked.status_code == 429
        assert "retry-after" in blocked.headers

        clock.now += 299
        assert admin_login(client).status_code == 429
        clock.now += 1
        assert admin_login(client).status_code == 200


def test_a_right_admin_password_clears_the_wrong_count(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "a.db", clock=clock), client=("127.0.0.1", 50000)) as client:
        for _ in range(4):
            admin_login(client, password="wrong")
        assert admin_login(client).status_code == 200
        for _ in range(4):
            admin_login(client, password="wrong")

        assert admin_login(client).status_code == 200


def test_parallel_wrong_admin_passwords_are_counted_before_they_are_checked(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        statuses = []
        lock = threading.Lock()

        def guess():
            reply = admin_login(client, password="wrong")
            with lock:
                statuses.append(reply.status_code)

        threads = [threading.Thread(target=guess) for _ in range(30)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert statuses.count(401) + statuses.count(429) == 30
        assert statuses.count(401) <= 5
        assert admin_login(client).status_code == 429


# Members and things: list, add, rename

def test_the_admin_lists_members_with_whether_they_have_a_pin_and_things(tmp_path):
    client = admin_client(tmp_path)
    try:
        members = client.get("/admin/api/members").json()
        things = client.get("/admin/api/things").json()

        assert [m["name"] for m in members] == ["Alice", "Bob"]
        assert all(m["has_pin"] is True and isinstance(m["id"], int) for m in members)
        assert [t["name"] for t in things] == ["car", "PS5"]
    finally:
        close(client)


def test_adding_a_member_makes_them_listed_without_a_pin(tmp_path):
    client = admin_client(tmp_path)
    try:
        added = client.post("/admin/api/members", json={"name": "Carol"})

        assert added.status_code == 201
        assert added.json()["name"] == "Carol"
        assert added.json()["has_pin"] is False
        assert "Carol" in [m["name"] for m in client.get("/admin/api/members").json()]
    finally:
        close(client)


def test_a_member_added_by_the_admin_can_sign_in_once_a_pin_is_set(tmp_path):
    client = admin_client(tmp_path)
    try:
        client.post("/admin/api/members", json={"name": "Carol"})
        carol = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Carol")
        assert client.put(f"/admin/api/members/{carol['id']}/pin", json={"pin": "5555"}).status_code == 204

        assert member_sign_in(client, "Carol", pin="5555")
        assert "Carol" in client.get("/members").json()
    finally:
        close(client)


def test_adding_a_thing_makes_it_listed(tmp_path):
    client = admin_client(tmp_path)
    try:
        added = client.post("/admin/api/things", json={"name": "bike"})

        assert added.status_code == 201
        assert added.json()["name"] == "bike"
        assert "bike" in [t["name"] for t in client.get("/admin/api/things").json()]
    finally:
        close(client)


def test_names_are_unique_case_insensitively_so_a_duplicate_is_refused(tmp_path):
    client = admin_client(tmp_path)
    try:
        member = client.post("/admin/api/members", json={"name": "alice"})
        thing = client.post("/admin/api/things", json={"name": "CAR"})

        assert member.status_code == 409
        assert thing.status_code == 409
        assert "already" in member.json()["detail"].lower()
    finally:
        close(client)


def test_a_blank_or_broken_name_is_refused(tmp_path):
    client = admin_client(tmp_path)
    try:
        assert client.post("/admin/api/members", json={"name": "   "}).status_code == 422
        assert client.post("/admin/api/things", json={"name": ""}).status_code == 422
        assert client.post("/admin/api/members", json={"name": "x" * 51}).status_code == 422
    finally:
        close(client)


def test_renaming_a_member_shows_their_past_bookings_under_the_new_name(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            booking_for(member_client, "Bob", YESTERDAY, title="Old")
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        renamed = client.patch(f"/admin/api/members/{bob['id']}", json={"name": "Robert"})

        assert renamed.status_code == 200
        assert renamed.json()["name"] == "Robert"
        names = [m["name"] for m in client.get("/admin/api/members").json()]
        assert "Robert" in names and "Bob" not in names
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            day = member_client.get("/bookings", params={"dayFrom": YESTERDAY, "dayTo": YESTERDAY}).json()
            assert [b["members"] for b in day] == [["Robert"]]
    finally:
        close(client)


def test_renaming_to_another_members_name_is_refused(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        reply = client.patch(f"/admin/api/members/{bob['id']}", json={"name": "alice"})

        assert reply.status_code == 409
    finally:
        close(client)


def test_renaming_a_thing_and_changing_only_its_case_are_allowed(tmp_path):
    client = admin_client(tmp_path)
    try:
        ps5 = next(t for t in client.get("/admin/api/things").json() if t["name"] == "PS5")
        car = next(t for t in client.get("/admin/api/things").json() if t["name"] == "car")

        assert client.patch(f"/admin/api/things/{ps5['id']}", json={"name": "ps5"}).status_code == 200
        assert client.patch(f"/admin/api/things/{car['id']}", json={"name": "Vehicle"}).status_code == 200
        assert [t["name"] for t in client.get("/admin/api/things").json()] == ["ps5", "Vehicle"]
        assert client.patch(f"/admin/api/things/{car['id']}", json={"name": "PS5"}).status_code == 409
    finally:
        close(client)


# PINs

def test_setting_a_pin_replaces_the_old_one(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        assert client.put(f"/admin/api/members/{bob['id']}/pin", json={"pin": "246810"}).status_code == 204

        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            assert member_client.post("/login", json={"member": "Bob", "pin": "1234"}).status_code == 401
            assert member_client.post("/login", json={"member": "Bob", "pin": "246810"}).status_code == 200
    finally:
        close(client)


def test_a_pin_must_be_4_to_8_digits(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        for bad in ["123", "123456789", "12a4", ""]:
            assert client.put(f"/admin/api/members/{bob['id']}/pin", json={"pin": bad}).status_code == 422
    finally:
        close(client)


def test_setting_a_pin_ends_that_members_sessions(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            token = member_sign_in(member_client, "Bob")
            bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

            client.put(f"/admin/api/members/{bob['id']}/pin", json={"pin": "246810"})

            assert member_client.get("/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
    finally:
        close(client)


def test_setting_a_pin_clears_that_members_lock(tmp_path):
    clock = Clock()
    # One app, as one server runs: the admin and the sign-in share the lock counts.
    with TestClient(create_app(db_path=tmp_path / "admin.db", clock=clock), client=("127.0.0.1", 50000)) as client:
        admin_login(client)
        for _ in range(5):
            client.post("/login", json={"member": "Bob", "pin": "0000"})
        assert client.post("/login", json={"member": "Bob", "pin": "1234"}).status_code == 429

        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        assert client.put(f"/admin/api/members/{bob['id']}/pin", json={"pin": "246810"}).status_code == 204

        assert client.post("/login", json={"member": "Bob", "pin": "246810"}).status_code == 200


def test_the_pin_is_stored_only_as_a_salted_hash(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        client.put(f"/admin/api/members/{bob['id']}/pin", json={"pin": "246810"})
    finally:
        close(client)

    row = sqlite3.connect(tmp_path / "admin.db").execute(
        "SELECT pin_salt, pin_hash FROM members WHERE name = 'Bob'"
    ).fetchone()
    assert not any("246810" in str(value) for value in row)
    assert len(row[1]) == 64 and row[0]


# Delete

def test_deleting_a_member_with_no_bookings_removes_them_and_their_sessions(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            token = member_sign_in(member_client, "Bob")
            bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

            assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 204

            assert "Bob" not in [m["name"] for m in client.get("/admin/api/members").json()]
            assert member_client.get("/me", headers={"Authorization": f"Bearer {token}"}).status_code == 401
            assert member_client.post("/login", json={"member": "Bob", "pin": "1234"}).status_code == 401
    finally:
        close(client)


def test_a_removed_member_or_thing_cannot_be_booked(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        client.delete(f"/admin/api/members/{bob['id']}")
        ps5 = next(t for t in client.get("/admin/api/things").json() if t["name"] == "PS5")
        client.delete(f"/admin/api/things/{ps5['id']}")

        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            assert member_client.post("/bookings", json={
                "date": TOMORROW, "time": "10:00", "title": "x", "members": ["Bob"],
            }).status_code == 422
            assert member_client.post("/bookings", json={
                "date": TOMORROW, "time": "10:00", "title": "x", "members": ["Alice"], "things": ["PS5"],
            }).status_code == 422
    finally:
        close(client)


def test_a_member_with_a_booking_today_cannot_be_deleted(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            booking_for(member_client, "Bob", TODAY, title="Dentist")
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        reply = client.delete(f"/admin/api/members/{bob['id']}")

        assert reply.status_code == 409
        assert "Bob" in reply.json()["detail"]
        assert "booking" in reply.json()["detail"]
        assert "Bob" in [m["name"] for m in client.get("/admin/api/members").json()]
    finally:
        close(client)


def test_a_member_with_a_later_booking_cannot_be_deleted(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            booking_for(member_client, "Bob", TOMORROW)
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 409
    finally:
        close(client)


def test_a_member_who_made_a_later_booking_for_others_cannot_be_deleted(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            booking_for(member_client, "Bob", TOMORROW)
        alice = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Alice")

        assert client.delete(f"/admin/api/members/{alice['id']}").status_code == 409
    finally:
        close(client)


def test_a_member_with_only_past_bookings_can_be_deleted_and_those_still_list(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            booking_for(member_client, "Bob", YESTERDAY, title="Old dentist")
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")

        assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 204

        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            day = member_client.get("/bookings", params={"dayFrom": YESTERDAY, "dayTo": YESTERDAY}).json()
            assert [(b["title"], b["members"]) for b in day] == [("Old dentist", ["Bob"])]
    finally:
        close(client)


def test_a_thing_in_a_later_booking_cannot_be_deleted_but_a_past_one_can(tmp_path):
    client = admin_client(tmp_path)
    try:
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            booking_for(member_client, "Alice", TOMORROW, things=["car"])
            booking_for(member_client, "Alice", YESTERDAY, title="Old trip", things=["PS5"])
        car = next(t for t in client.get("/admin/api/things").json() if t["name"] == "car")
        ps5 = next(t for t in client.get("/admin/api/things").json() if t["name"] == "PS5")

        refused = client.delete(f"/admin/api/things/{car['id']}")
        allowed = client.delete(f"/admin/api/things/{ps5['id']}")

        assert refused.status_code == 409
        assert "car" in refused.json()["detail"]
        assert allowed.status_code == 204
    finally:
        close(client)


def test_a_removed_name_can_be_added_again(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        client.delete(f"/admin/api/members/{bob['id']}")
        car = next(t for t in client.get("/admin/api/things").json() if t["name"] == "car")
        client.delete(f"/admin/api/things/{car['id']}")

        again = client.post("/admin/api/members", json={"name": "bob"})
        car_again = client.post("/admin/api/things", json={"name": "car"})

        assert again.status_code == 201 and again.json()["id"] != bob["id"]
        assert car_again.status_code == 201
        assert "bob" in [m["name"] for m in client.get("/admin/api/members").json()]
    finally:
        close(client)


def test_a_removed_member_or_thing_is_not_found_by_id_any_more(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        client.delete(f"/admin/api/members/{bob['id']}")

        assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 404
        assert client.patch(f"/admin/api/members/{bob['id']}", json={"name": "Rob"}).status_code == 404
        assert client.put(f"/admin/api/members/{bob['id']}/pin", json={"pin": "246810"}).status_code == 404
        assert client.delete("/admin/api/members/999999").status_code == 404
        assert client.delete("/admin/api/things/999999").status_code == 404
    finally:
        close(client)


def test_a_removed_member_cannot_sign_in_even_with_the_right_pin(tmp_path):
    client = admin_client(tmp_path)
    try:
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        client.delete(f"/admin/api/members/{bob['id']}")

        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            assert member_client.post("/login", json={"member": "Bob", "pin": "1234"}).status_code == 401
    finally:
        close(client)


# Fix round 1: every admin route, logout replay, removed names, CSP, booking ids, credential, non-ASCII names

def _admin_api_routes():
    app = create_app(db_path=Path(tempfile.mkdtemp()) / "routes.db")
    return sorted(
        (method, route.path)
        for route in app.routes
        if getattr(route, "path", "").startswith("/admin/api/")
        for method in route.methods
    )


ADMIN_API_ROUTES = _admin_api_routes()


def test_every_admin_api_route_is_listed_so_the_check_below_covers_them_all():
    assert len(ADMIN_API_ROUTES) == 9


@pytest.mark.parametrize("method,path", ADMIN_API_ROUTES)
def test_every_admin_api_route_refuses_a_member_session_and_no_session(tmp_path, method, path):
    url = re.sub(r"\{[^}]+\}", "1", path)
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        body = {"name": "Zed", "pin": "1234"}
        assert client.request(method, url, json=body).status_code == 401

        member_token = member_sign_in(client, "Alice")
        client.cookies.clear()
        client.cookies.set("bookings_session", member_token)
        assert client.request(method, url, json=body).status_code == 401


def test_logout_ends_the_admin_session_even_if_the_old_cookie_is_replayed(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        admin_login(client)
        old_cookie = client.cookies.get(ADMIN_COOKIE)
        assert client.post("/admin/logout").status_code == 204

        client.cookies.set(ADMIN_COOKIE, old_cookie)

        assert client.get("/admin/api/members").status_code == 401


def test_removed_members_and_things_are_absent_from_the_member_lists(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        admin_login(client)
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        car = next(t for t in client.get("/admin/api/things").json() if t["name"] == "car")
        assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 204
        assert client.delete(f"/admin/api/things/{car['id']}").status_code == 204

        member_token = member_sign_in(client, "Alice")
        assert "Bob" not in client.get("/members", headers={"Authorization": f"Bearer {member_token}"}).json()
        assert "car" not in client.get("/things", headers={"Authorization": f"Bearer {member_token}"}).json()


def test_the_admin_page_sends_a_content_security_policy(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        policy = client.get("/admin").headers["content-security-policy"]

    assert policy == ADMIN_CSP
    assert "default-src 'self'" in policy
    assert "script-src 'self'" in policy
    assert "'unsafe-inline'" not in policy


def test_a_booking_changed_without_members_keeps_its_removed_member(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        member_sign_in(client, "Alice")
        old = booking_for(client, "Bob", YESTERDAY)
        admin_login(client)
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 204

        changed = client.patch(f"/bookings/{old['id']}", json={"time": "12:00"})

        assert changed.status_code == 200, changed.text
        assert changed.json()["members"] == ["Bob"]


def test_a_re_added_name_does_not_take_over_an_old_booking(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        member_sign_in(client, "Alice")
        old = booking_for(client, "Bob", YESTERDAY)
        admin_login(client)
        bob = next(m for m in client.get("/admin/api/members").json() if m["name"] == "Bob")
        assert client.delete(f"/admin/api/members/{bob['id']}").status_code == 204
        assert client.post("/admin/api/members", json={"name": "Bob"}).status_code == 201
        # The new Bob is busy at 12:00. The old booking, kept for the removed Bob, must not clash with him.
        new_bob_booking = client.post("/bookings", json={
            "date": YESTERDAY, "time": "12:00", "title": "New Bob", "members": ["Bob"],
        })
        assert new_bob_booking.status_code == 201

        changed = client.patch(f"/bookings/{old['id']}", json={"time": "12:00"})

        assert changed.status_code == 200, changed.text


def test_admin_sessions_end_when_the_admin_credential_changes(tmp_path, monkeypatch):
    db = tmp_path / "a.db"
    with TestClient(create_app(db_path=db), client=("127.0.0.1", 50000)) as client:
        admin_login(client)
        token = client.cookies.get(ADMIN_COOKIE)
    monkeypatch.setenv("ADMIN_PASSWORD", "changed-pass")
    with TestClient(create_app(db_path=db), client=("127.0.0.1", 50000)) as client:
        client.cookies.set(ADMIN_COOKIE, token)

        assert client.get("/admin/api/members").status_code == 401
        assert admin_login(client, password="changed-pass").status_code == 200


def test_an_empty_admin_setting_falls_back_to_the_default(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_USER", "")
    monkeypatch.setenv("ADMIN_PASSWORD", "")
    with TestClient(create_app(db_path=tmp_path / "a.db"), client=("127.0.0.1", 50000)) as client:
        assert admin_login(client, "admin", "admin").status_code == 200


def test_names_are_unique_case_insensitively_beyond_ascii(tmp_path):
    client = admin_client(tmp_path)
    try:
        assert client.post("/admin/api/members", json={"name": "Émile"}).status_code == 201
        assert client.post("/admin/api/members", json={"name": "émile"}).status_code == 409
        assert client.post("/admin/api/members", json={"name": "ÉMILE"}).status_code == 409
        assert client.post("/admin/api/things", json={"name": "Straße"}).status_code == 201
        assert client.post("/admin/api/things", json={"name": "STRASSE"}).status_code == 409
    finally:
        close(client)


def test_a_booking_names_a_non_ascii_member_in_any_case(tmp_path):
    client = admin_client(tmp_path)
    try:
        client.post("/admin/api/members", json={"name": "Émile"})
        with TestClient(create_app(db_path=tmp_path / "admin.db"), client=("127.0.0.1", 50000)) as member_client:
            member_sign_in(member_client, "Alice")
            reply = member_client.post("/bookings", json={
                "date": TOMORROW, "time": "10:00", "title": "Tea", "members": ["ÉMILE"],
            })

        assert reply.status_code == 201
        assert reply.json()["members"] == ["Émile"]
    finally:
        close(client)
