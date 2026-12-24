import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture(autouse=True)
def isolated_database(tmp_path, monkeypatch):
    """Even an app built with no arguments must never touch the real data file."""
    monkeypatch.setenv("BOOKINGS_DB", str(tmp_path / "guard.db"))


@pytest.fixture
def sign_in():
    """Signs a TestClient in with a Member's PIN. The client keeps the session cookie."""

    def signed_in(test_client, member="Alice", pin="1234"):
        reply = test_client.post("/login", json={"member": member, "pin": pin})
        assert reply.status_code == 200, reply.text
        return reply.json()["token"]

    return signed_in


@pytest.fixture
def client(tmp_path, sign_in):
    """A client signed in as Alice, the first start Member."""
    with TestClient(create_app(db_path=tmp_path / "bookings.db")) as test_client:
        sign_in(test_client)
        yield test_client
