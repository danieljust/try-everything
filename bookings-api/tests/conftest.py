import pytest
from fastapi.testclient import TestClient

from main import create_app


@pytest.fixture(autouse=True)
def isolated_database(tmp_path, monkeypatch):
    """Even an app built with no arguments must never touch the real data file."""
    monkeypatch.setenv("BOOKINGS_DB", str(tmp_path / "guard.db"))


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "bookings.db")) as test_client:
        yield test_client
