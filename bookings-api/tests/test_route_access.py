"""Every route needs a sign-in unless it is listed here. A new route that forgets the check fails this test."""

import re

from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from main import create_app

# Open on purpose. Add a route here only when anyone on the Wi-Fi may call it without signing in.
OPEN_ROUTES = {
    ("POST", "/login"),
    ("POST", "/logout"),
    ("POST", "/admin/login"),
    ("POST", "/admin/logout"),
    ("GET", "/"),
    ("GET", "/week.js"),
    ("GET", "/week.css"),
    ("GET", "/fonts/bricolage-grotesque-latin-wght-normal.woff2"),  # the week view's font files
    ("GET", "/fonts/bricolage-grotesque-latin-ext-wght-normal.woff2"),
    ("GET", "/admin"),
    ("GET", "/ca.crt"),
}


def declared(routes):
    return {(method, route.path) for route in routes if isinstance(route, APIRoute) for method in route.methods}


def test_every_route_not_listed_as_open_refuses_a_stranger(tmp_path):
    app = create_app(db_path=tmp_path / "access.db")
    routes = declared(app.routes)
    assert ("GET", "/bookings") in routes, "the routes were not found, so nothing would be checked"
    allowed_in = []
    with TestClient(app) as stranger:
        for method, path in sorted(routes - OPEN_ROUTES):
            status = stranger.request(method, re.sub(r"\{[^}]+\}", "1", path)).status_code
            if status != 401:
                allowed_in.append((method, path, status))
    assert allowed_in == [], "these routes answered a stranger with something other than 401"


def test_the_open_list_names_only_routes_that_exist(tmp_path):
    assert OPEN_ROUTES - declared(create_app(db_path=tmp_path / "access.db").routes) == set()
