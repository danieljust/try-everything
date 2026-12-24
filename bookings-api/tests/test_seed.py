import json

import pytest

import seed


class Reply:
    """Stands in for the reply of urlopen."""

    def __init__(self, status, body):
        self.status = status
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class Fake:
    """A backend that signs in with the given PIN and answers every booking with 201."""

    def __init__(self, pin="1234", booking_status=201):
        self.pin = pin
        self.booking_status = booking_status
        self.sent = []  # (path, body, authorization header)

    def __call__(self, request, timeout):
        path = request.full_url.split("8000", 1)[1]
        body = json.loads(request.data)
        auth = request.get_header("Authorization")
        self.sent.append((path, body, auth))
        if path == "/login":
            if body["pin"] != self.pin:
                return Reply(401, b'{"detail": "Wrong member or PIN."}')
            return Reply(200, json.dumps({"member": body["member"], "token": "tok-seed"}).encode())
        return Reply(self.booking_status, b"{}")

    def logins(self):
        return [(body, auth) for path, body, auth in self.sent if path == "/login"]

    def bookings(self):
        return [(body, auth) for path, body, auth in self.sent if path == "/bookings"]


@pytest.fixture
def backend(monkeypatch):
    fake = Fake()
    monkeypatch.setattr(seed.urllib.request, "urlopen", fake)
    return fake


def test_every_seeded_booking_sends_its_members_and_things_in_the_body(backend):
    seed.main("http://127.0.0.1:8000")

    bookings = [body for body, _ in backend.bookings()]
    assert len(bookings) == len(seed.SAMPLES)
    for body, (_, time, duration, title, members, things) in zip(bookings, seed.SAMPLES):
        assert body == {"date": body["date"], "time": time, "duration": duration, "title": title,
                        "members": members, "things": things}
    assert all(body["members"] for body in bookings)
    assert any(body["things"] for body in bookings)


def test_the_seed_signs_in_first_with_alice_and_1234_by_default(backend):
    seed.main("http://127.0.0.1:8000")

    assert backend.sent[0][0] == "/login"
    assert backend.logins() == [({"member": "Alice", "pin": "1234"}, None)]


def test_the_seed_books_with_the_token_it_was_given(backend):
    seed.main("http://127.0.0.1:8000")

    assert {auth for _, auth in backend.bookings()} == {"Bearer tok-seed"}


def test_the_member_and_pin_can_be_given(backend):
    backend.pin = "4321"

    seed.main("http://127.0.0.1:8000", member="Bob", pin="4321")

    assert backend.logins()[0][0] == {"member": "Bob", "pin": "4321"}


def test_a_wrong_pin_stops_the_seed_before_any_booking(backend, capsys):
    with pytest.raises(SystemExit) as stopped:
        seed.main("http://127.0.0.1:8000", member="Alice", pin="0000")

    assert stopped.value.code != 0
    assert backend.bookings() == []
    assert "wrong member or PIN" in str(stopped.value.code)
    assert "0000" not in str(stopped.value.code)


def test_the_pin_and_token_are_not_printed(backend, capsys):
    seed.main("http://127.0.0.1:8000")

    output = capsys.readouterr()
    assert "1234" not in output.out + output.err
    assert "tok-seed" not in output.out + output.err


def test_booking_failures_still_count_and_continue(backend):
    backend.booking_status = 401

    with pytest.raises(SystemExit):
        seed.main("http://127.0.0.1:8000")

    assert len(backend.bookings()) == len(seed.SAMPLES)
