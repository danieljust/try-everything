import contextlib
import hashlib
import sqlite3
import threading

from fastapi.testclient import TestClient

from main import create_app

DEV_SERVER = "http://localhost:5173"
STRANGER = "http://evil.example"
BOOKING = {"date": "2026-12-24", "time": "12:00", "title": "Lunch", "members": ["Alice"]}


class Clock:
    """A clock the tests move by hand, so lockouts need no sleeping."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def login(test_client, member="Alice", pin="1234"):
    return test_client.post("/login", json={"member": member, "pin": pin})


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def test_a_pin_signs_a_member_in_and_returns_the_member_and_a_token(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        reply = login(client)

    assert reply.status_code == 200
    assert reply.json()["member"] == "Alice"
    assert len(reply.json()["token"]) >= 32


def test_sign_in_sets_an_httponly_lax_cookie_holding_the_same_token(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        reply = login(client)
    token = reply.json()["token"]
    cookie = reply.headers["set-cookie"].lower()

    assert f"bookings_session={token}".lower() in cookie
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert "max-age=" in cookie
    max_age = int(cookie.split("max-age=")[1].split(";")[0])
    assert max_age >= 30 * 24 * 60 * 60
    assert "secure" not in cookie  # plain http


def test_over_https_the_cookie_is_marked_secure(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db"), base_url="https://testserver") as client:
        reply = login(client)

    assert "secure" in reply.headers["set-cookie"].lower()


def test_the_cookie_alone_signs_in_booking_requests(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        sign_in(client)

        assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).status_code == 200
        assert client.post("/bookings", json=BOOKING).status_code == 201


def test_a_bearer_token_alone_signs_in_booking_requests(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        token = sign_in(client)
        client.cookies.clear()

        assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}, headers=bearer(token)).status_code == 200
        assert client.post("/bookings", json=BOOKING, headers=bearer(token)).status_code == 201


def test_requests_without_sign_in_are_refused(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).status_code == 401
        assert client.post("/bookings", json=BOOKING).status_code == 401
        assert client.get("/me").status_code == 401
        sign_in(client)
        assert client.get("/bookings", params={"dayFrom": "2026-12-24", "dayTo": "2026-12-24"}).json() == []


def test_an_unknown_token_or_cookie_is_refused(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        assert client.get("/me", headers=bearer("not-a-real-token")).status_code == 401
        client.cookies.set("bookings_session", "not-a-real-token")
        assert client.get("/me").status_code == 401


def test_a_wrong_pin_and_an_unknown_member_get_the_same_refusal(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        wrong_pin = login(client, pin="9999")
        unknown = login(client, member="Carol")

    assert wrong_pin.status_code == unknown.status_code == 401
    assert wrong_pin.json() == unknown.json()


def test_a_pin_must_be_4_to_8_digits(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        for pin in ["123", "123456789", "12a4", "", "١٢٣٤"]:
            assert login(client, pin=pin).status_code == 422, pin
        assert login(client, pin="12345678").status_code == 401  # 8 digits is a valid shape


def test_member_names_match_regardless_of_case(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        reply = login(client, member="alice")

    assert reply.status_code == 200
    assert reply.json()["member"] == "Alice"


def test_me_returns_the_signed_in_member(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        sign_in(client, member="Bob")

        assert client.get("/me").json() == {"member": "Bob"}


def test_logout_ends_the_session_for_the_cookie_and_the_token(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        token = login(client).json()["token"]
        assert client.get("/me").status_code == 200

        out = client.post("/logout")

        assert out.status_code == 204
        assert "max-age=0" in out.headers["set-cookie"].lower()
        assert client.get("/me").status_code == 401
        assert client.get("/me", headers=bearer(token)).status_code == 401


def test_sign_in_survives_a_restart(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)) as first:
        token = login(first).json()["token"]

    with TestClient(create_app(db_path=db)) as restarted:
        assert restarted.get("/me", headers=bearer(token)).json() == {"member": "Alice"}


def test_tokens_are_stored_only_as_hashes(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)) as client:
        token = login(client).json()["token"]

    assert token.encode() not in db.read_bytes()
    assert hashlib.sha256(token.encode()).hexdigest().encode() in db.read_bytes()


def test_pins_are_stored_only_as_salted_hashes(tmp_path):
    """Checks the stored columns: no PIN in clear, a 16-byte salt per Member, a 32-byte scrypt digest."""
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn:
        rows = dict((name, (salt, digest)) for name, salt, digest in conn.execute(
            "SELECT name, pin_salt, pin_hash FROM members"
        ))

    alice_salt, alice_hash = rows["Alice"]
    bob_salt, bob_hash = rows["Bob"]
    assert alice_hash and bob_hash and alice_salt and bob_salt
    assert alice_salt != bob_salt  # a random salt per Member
    assert alice_hash != bob_hash  # the same PIN gives different hashes
    for salt, digest in [(alice_salt, alice_hash), (bob_salt, bob_hash)]:
        assert len(bytes.fromhex(salt)) == 16
        assert len(bytes.fromhex(digest)) == 32
        assert digest not in ("1234", hashlib.sha256(b"1234").hexdigest())


def test_the_start_members_have_the_default_pin_1234(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        assert login(client, member="Alice").status_code == 200
        assert login(client, member="Bob").status_code == 200


def test_a_start_members_pin_is_not_reset_when_the_server_starts_again(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE members SET pin_salt = '00', pin_hash = 'abc' WHERE name = 'Alice'")

    with TestClient(create_app(db_path=db)) as restarted:
        assert login(restarted, member="Alice").status_code == 401


def test_five_wrong_pins_block_a_member_for_five_minutes_even_with_the_right_pin(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(5):
            assert login(client, pin="0000").status_code == 401

        blocked = login(client, pin="1234")
        assert blocked.status_code == 429
        assert "retry-after" in blocked.headers

        clock.now += 299
        assert login(client, pin="1234").status_code == 429
        clock.now += 1
        assert login(client, pin="1234").status_code == 200


def test_a_right_pin_clears_the_count_of_wrong_ones(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(4):
            login(client, pin="0000")
        assert login(client, pin="1234").status_code == 200

        for _ in range(4):
            assert login(client, pin="0000").status_code == 401
        assert login(client, pin="1234").status_code == 200


def test_the_wrong_pin_count_restarts_after_five_minutes(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(4):
            login(client, pin="0000")
        clock.now += 301

        for _ in range(4):
            assert login(client, pin="0000").status_code == 401
        assert login(client, pin="1234").status_code == 200


def test_a_lock_on_one_member_does_not_block_another(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(5):
            login(client, member="Alice", pin="0000")

        assert login(client, member="Bob").status_code == 200


def test_unknown_names_are_slowed_the_same_way_so_they_cannot_be_told_apart(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(5):
            assert login(client, member="Carol", pin="0000").status_code == 401

        assert login(client, member="Carol", pin="0000").status_code == 429


def test_the_listed_origin_may_send_credentials_and_the_authorization_header(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        sign_in(client)
        preflight = client.options("/bookings", headers={
            "Origin": DEV_SERVER,
            "Access-Control-Request-Method": "GET",
            "Access-Control-Request-Headers": "authorization",
        })
        simple = client.get("/me", headers={"Origin": DEV_SERVER})

    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-credentials"] == "true"
    assert "authorization" in preflight.headers["access-control-allow-headers"].lower()
    assert simple.headers["access-control-allow-origin"] == DEV_SERVER
    assert simple.headers["access-control-allow-credentials"] == "true"


def test_other_origins_get_no_credentials(tmp_path, sign_in):
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        sign_in(client)
        simple = client.get("/me", headers={"Origin": STRANGER})

    assert "access-control-allow-origin" not in simple.headers  # browsers need this to share the reply


def test_the_stored_pin_is_a_slow_salted_scrypt_of_the_pin(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn:
        salt, digest = conn.execute("SELECT pin_salt, pin_hash FROM members WHERE name = 'Alice'").fetchone()

    expected = hashlib.scrypt(b"1234", salt=bytes.fromhex(salt), n=2**14, r=8, p=1, dklen=32).hex()
    assert digest == expected


def test_a_lock_on_alice_also_blocks_the_same_name_in_other_case(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(5):
            login(client, member="Alice", pin="0000")

        assert login(client, member="aLiCe").status_code == 429


def test_parallel_wrong_pins_are_counted_before_they_are_checked(tmp_path):
    """Thirty tries at once: the first five are counted and refused; the rest must not be checked at all."""
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        barrier = threading.Barrier(30)
        statuses = []
        lock = threading.Lock()

        def attempt():
            barrier.wait()
            status = login(client, pin="0000").status_code
            with lock:
                statuses.append(status)

        threads = [threading.Thread(target=attempt) for _ in range(30)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert statuses.count(401) <= 5
        assert statuses.count(401) + statuses.count(429) == 30
        assert login(client, pin="1234").status_code == 429


def test_a_right_pin_while_locked_is_refused_and_does_not_end_the_lock(tmp_path):
    clock = Clock()
    with TestClient(create_app(db_path=tmp_path / "b.db", clock=clock)) as client:
        for _ in range(5):
            login(client, pin="0000")

        assert login(client, pin="1234").status_code == 429
        clock.now += 100
        assert login(client, pin="1234").status_code == 429


def test_a_start_members_pin_is_not_given_back_on_restart(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE members SET pin_salt = NULL, pin_hash = NULL WHERE name = 'Alice'")

    with TestClient(create_app(db_path=db)) as restarted:
        assert login(restarted, member="Alice").status_code == 401


def test_a_member_added_by_hand_without_a_pin_is_not_given_1234_on_restart(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("INSERT INTO members (name) VALUES ('Carol')")

    with TestClient(create_app(db_path=db)) as restarted:
        assert login(restarted, member="Carol").status_code == 401


def test_a_start_member_gets_1234_only_when_the_members_table_is_first_filled(tmp_path):
    db = tmp_path / "b.db"
    with TestClient(create_app(db_path=db)):
        pass
    with contextlib.closing(sqlite3.connect(db)) as conn, conn:
        conn.execute("UPDATE members SET name = 'Robert', pin_salt = NULL, pin_hash = NULL WHERE name = 'Bob'")

    with TestClient(create_app(db_path=db)) as restarted:
        assert login(restarted, member="Robert").status_code == 401
        assert login(restarted, member="Bob").status_code == 401


def test_cors_origins_never_allow_a_wildcard_with_credentials(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "*, http://localhost:3000")
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        login(client)
        anyone = client.get("/me", headers={"Origin": STRANGER})
        listed = client.get("/me", headers={"Origin": "http://localhost:3000"})

    assert "access-control-allow-origin" not in anyone.headers
    assert listed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert listed.headers["access-control-allow-origin"] != "*"


def test_a_wildcard_alone_allows_no_origin(tmp_path, monkeypatch):
    monkeypatch.setenv("CORS_ORIGINS", "*")
    with TestClient(create_app(db_path=tmp_path / "b.db")) as client:
        login(client)
        reply = client.get("/me", headers={"Origin": STRANGER})

    assert "access-control-allow-origin" not in reply.headers
