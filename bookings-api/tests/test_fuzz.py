"""Schemathesis sends generated requests to every route in the API schema, signed in, and none may crash the server.

The examples are the same on every run (``derandomize``), so a failure can be repeated. Only a crash fails the test:
refusals (4xx) and "the router is not there" (503) are correct answers.
"""

import pytest
import schemathesis
from fastapi.testclient import TestClient
from hypothesis import HealthCheck, settings

from main import create_app


def from_the_laptop(app):
    """The fuzzer's requests must count as the laptop's own, or every one stops at the default-PIN and admin rules."""

    async def laptop(scope, receive, send):
        await app({**scope, "client": ("127.0.0.1", 50000)} if scope["type"] == "http" else scope, receive, send)

    return laptop


@pytest.fixture
def api(tmp_path):
    """The schema of a fresh app, with the sessions of a Member and of the admin."""
    app = create_app(
        db_path=tmp_path / "fuzz.db",
        router=lambda body: {"choices": [{"message": {"content": "no"}}]},
        transcriber=lambda audio: "hello",
    )
    with TestClient(app) as client:
        assert client.post("/login", json={"member": "Alice", "pin": "1234"}).status_code == 200
        assert client.post("/admin/login", json={"username": "admin", "password": "admin"}).status_code == 200
        cookies = dict(client.cookies)
        loaded = schemathesis.openapi.from_asgi("/openapi.json", from_the_laptop(app))
        SESSION.clear()
        SESSION["Cookie"] = "; ".join(f"{name}={value}" for name, value in cookies.items())
        # Without working sessions the fuzzer would only ever be turned away, and would find nothing.
        with TestClient(app, cookies=cookies) as check:
            assert check.get("/me").status_code == 200
            assert check.get("/admin/api/members").status_code == 200
        yield loaded


schema = schemathesis.pytest.from_fixture("api")
SESSION = {}  # the headers of the current app's sessions; the fuzzer copies the schema object, so they live here


@schema.parametrize()
@settings(max_examples=40, derandomize=True, deadline=None, suppress_health_check=list(HealthCheck))
def test_no_request_crashes_the_server(case):
    path = case.operation.path
    # A fuzzed sign-out must not end the sessions the routes after it are tested with.
    reply = case.call(headers={} if path.endswith("/logout") else SESSION)
    assert reply.status_code != 500, reply.text
    if not path.endswith(("/login", "/logout")):
        assert reply.status_code != 401, "the fuzzer lost its session, so this route was not really tested"


@pytest.mark.parametrize("path", ["/me", "/admin/api/members"])
def test_the_fuzzers_requests_are_signed_in(api, path):
    """Without this, a broken session hand-over would leave the fuzzer testing only the sign-in refusal."""
    assert api[path]["GET"].Case().call(headers=SESSION).status_code == 200
