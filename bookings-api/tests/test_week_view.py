"""The week view is served by the backend at GET /: plain HTML, CSS and JS from static/, no outside files.

These tests check what the server sends and the rules the page's source must follow. The behaviour of the page
itself is in test_week_browser.py.
"""

import re
from pathlib import Path

from fastapi.testclient import TestClient

from main import create_app

STATIC = Path(__file__).parent.parent / "static"
WEEK_HTML = STATIC / "week.html"
WEEK_JS = STATIC / "week.js"
WEEK_CSS = STATIC / "week.css"


def test_the_week_page_is_served_at_the_root_with_a_strict_content_security_policy(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "week.db")) as client:
        reply = client.get("/")
    assert reply.status_code == 200
    assert reply.headers["content-type"].startswith("text/html")
    policy = reply.headers["content-security-policy"]
    assert "default-src 'self'" in policy
    assert "script-src 'self'" in policy
    assert "style-src 'self'" in policy
    assert "unsafe" not in policy
    assert "object-src 'none'" in policy


def test_the_week_script_and_style_are_served_from_this_origin(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "week.db")) as client:
        script = client.get("/week.js")
        style = client.get("/week.css")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    assert style.status_code == 200
    assert style.headers["content-type"].startswith("text/css")


def test_the_font_is_served_from_this_origin(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "week.db")) as client:
        for name in ("latin", "latin-ext"):
            reply = client.get(f"/fonts/bricolage-grotesque-{name}-wght-normal.woff2")
            assert reply.status_code == 200
            assert reply.headers["content-type"] == "font/woff2"
            assert reply.content.startswith(b"wOF2")


def test_the_week_page_has_no_inline_script_and_loads_nothing_from_outside():
    html = WEEK_HTML.read_text()
    assert not re.search(r"<script(?![^>]*\bsrc=)", html), "every script must be a file from this server"
    assert not re.search(r"""(src|href)=["'](https?:)?//""", html), "no CDN or other outside file"
    assert "<style" not in html, "the style is a file, not inline"


def test_the_week_files_use_no_outside_addresses_and_no_framework():
    for path in (WEEK_JS, WEEK_CSS):
        assert not re.search(r"https?://", path.read_text()), f"{path.name} must not name an outside address"
    script = WEEK_JS.read_text()
    assert "innerHTML" not in script and "insertAdjacentHTML" not in script, "names and titles go in with textContent"
    assert "toISOString" not in script, "toISOString shifts the day for some timezones; dates are built by hand"
    assert "eval(" not in script and "new Function" not in script


def test_the_week_page_is_public_but_the_booking_routes_still_need_a_sign_in(tmp_path):
    with TestClient(create_app(db_path=tmp_path / "week.db")) as client:
        assert client.get("/").status_code == 200
        assert client.get("/bookings", params={"dayFrom": "2026-12-21", "dayTo": "2026-12-21"}).status_code == 401
