import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture(autouse=True)
def test_clients_are_the_laptop_unless_a_test_says_otherwise(monkeypatch):
    """A TestClient connects from the laptop's own address, as the real laptop browser does, so the default-PIN and
    admin rules see the laptop. The tests of phones (tests/test_lan.py) name their address explicitly."""
    original = TestClient.__init__

    def laptop_by_default(self, *args, **kwargs):
        kwargs.setdefault("client", ("127.0.0.1", 50000))
        original(self, *args, **kwargs)

    monkeypatch.setattr(TestClient, "__init__", laptop_by_default)


@pytest.fixture(autouse=True)
def isolated_database(tmp_path, monkeypatch):
    """Even an app built with no arguments must never touch the real data file."""
    monkeypatch.setenv("BOOKINGS_DB", str(tmp_path / "guard.db"))


@pytest.fixture(autouse=True)
def no_outside_services(tmp_path, monkeypatch):
    """No test reaches a real model router or Langfuse, even when this machine's environment has their keys.

    The router is pointed at a port nothing listens on, the Langfuse keys are removed, and no .env file is read.
    A test that needs the router or Langfuse supplies a stand-in itself.
    """
    monkeypatch.setenv("ROUTER_URL", "http://127.0.0.1:9/v1/chat/completions")
    monkeypatch.delenv("FREELLMAPI_API_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_BASE_URL", raising=False)
    monkeypatch.setenv("BOOKINGS_ENV_FILE", str(tmp_path / "no-such.env"))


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
