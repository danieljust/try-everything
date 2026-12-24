"""Browser test of the admin panel: a real server on a free port, driven by the installed Google Chrome.

Every control is clicked: sign in (right and wrong password), add, rename, set PIN, remove (accepted and
dismissed), a refused removal, and sign out, for Members and Things, at desktop and phone widths.
Any console error or page error that is not an expected refusal fails the test.
"""

import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import date, timedelta
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

PROJECT = Path(__file__).parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

pytestmark = pytest.mark.skipif(
    not CHROME.exists(), reason=f"Google Chrome is not installed at {CHROME}; the browser test needs it"
)

DESKTOP = {"width": 1280, "height": 800}
PHONE = {"width": 390, "height": 844}
# Refusals the test asks for on purpose: the browser logs each as a console error, and only these are allowed.
EXPECTED_REFUSALS = re.compile(r"status of (401|409) ")


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    """Starts the backend with a temporary database on a free port, and stops it afterwards."""
    port = free_port()
    env = {**os.environ, "BOOKINGS_DB": str(tmp_path / "browser.db")}
    env.pop("ADMIN_PASSWORD", None)
    env.pop("ADMIN_USER", None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(port)],
        cwd=PROJECT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):  # up to 30 s: a loaded machine starts slowly
            try:
                urllib.request.urlopen(f"{base}/admin", timeout=1)
                break
            except urllib.error.HTTPError:  # the server answered, so it is up
                break
            except (urllib.error.URLError, OSError):  # not listening yet
                time.sleep(0.1)
        else:
            pytest.fail("the server did not start")
        yield base
    finally:
        process.terminate()
        process.wait(timeout=10)


def api(base, method, path, body=None, token=None):
    """A plain HTTP call, used to set up a booking the browser then acts on."""
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{base}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(request) as reply:
            return reply.status, json.loads(reply.read() or b"null")
    except urllib.error.HTTPError as error:
        return error.code, None


def set_up_bob_booking_today(base):
    _, signed = api(base, "POST", "/login", {"member": "Alice", "pin": "1234"})
    today = date.today().isoformat()
    status, _ = api(base, "POST", "/bookings", {
        "date": today, "time": "09:00", "title": "Dentist", "members": ["Bob"], "things": ["car"],
    }, token=signed["token"])
    assert status == 201


def click_answering(page, locator, accept, text=None):
    """Clicks, and answers the dialog that the click opens: accept it (with text for a prompt) or dismiss it."""

    def answer(dialog):
        if not accept:
            dialog.dismiss()
        elif dialog.type == "prompt":
            dialog.accept(text)
        else:
            dialog.accept()

    page.once("dialog", answer)
    locator.click()


def row(page, section, name):
    """The list item whose name (not its note or buttons) is exactly this."""
    exact = re.compile(rf"^{re.escape(name)}$")
    return page.locator(f"#{section} li").filter(has=page.locator(".name", has_text=exact))


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_every_admin_control_works_in_the_browser(server, viewport):
    set_up_bob_booking_today(server)
    errors = []
    with playwright_sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(viewport=viewport)
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{server}/admin")
            expect = playwright_sync.expect

            # Sign in: a wrong password is refused, and the reason is visible outside the sign-in form.
            expect(page.locator("#sign-in")).to_be_visible()
            page.get_by_label("Username").fill("admin")
            page.get_by_label("Password").fill("wrong")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#status")).to_contain_text("Wrong username or password.")
            expect(page.locator("#sign-in")).to_be_visible()

            # Sign in with the right password.
            page.get_by_label("Password").fill("admin")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#panel")).to_be_visible()
            expect(page.locator("#members-list")).to_contain_text("Alice")
            expect(page.locator("#things-list")).to_contain_text("car")

            # Members: add, rename, set PIN, dismissed removal, refused removal, accepted removal.
            page.get_by_label("New member name").fill("Carol")
            page.get_by_role("button", name="Add member", exact=True).click()
            expect(page.locator("#members-list")).to_contain_text("Carol")

            click_answering(page, row(page, "members-list", "Carol").get_by_role("button", name="Rename", exact=True),
                            accept=True, text="Caroline")
            expect(page.locator("#status")).to_contain_text("Renamed to Caroline.")
            expect(page.locator("#members-list")).to_contain_text("Caroline")

            click_answering(page, row(page, "members-list", "Caroline").get_by_role("button", name="Set PIN", exact=True),
                            accept=True, text="246810")
            expect(page.locator("#status")).to_contain_text("PIN set for Caroline.")

            click_answering(page, row(page, "members-list", "Alice").get_by_role("button", name="Remove", exact=True),
                            accept=False)
            expect(page.locator("#members-list")).to_contain_text("Alice")

            click_answering(page, row(page, "members-list", "Bob").get_by_role("button", name="Remove", exact=True),
                            accept=True)
            expect(page.locator("#status")).to_contain_text("Bob is in a booking today or later")
            expect(page.locator("#members-list")).to_contain_text("Bob")

            click_answering(page, row(page, "members-list", "Caroline").get_by_role("button", name="Remove", exact=True),
                            accept=True)
            expect(page.locator("#status")).to_contain_text("Removed Caroline.")
            expect(page.locator("#members-list")).not_to_contain_text("Caroline")

            # Things: add, rename, dismissed removal, accepted removal.
            page.get_by_label("New thing name").fill("bike")
            page.get_by_role("button", name="Add thing", exact=True).click()
            expect(page.locator("#things-list")).to_contain_text("bike")

            click_answering(page, row(page, "things-list", "bike").get_by_role("button", name="Rename", exact=True),
                            accept=True, text="bicycle")
            expect(page.locator("#things-list")).to_contain_text("bicycle")

            click_answering(page, row(page, "things-list", "PS5").get_by_role("button", name="Remove", exact=True),
                            accept=False)
            expect(page.locator("#things-list")).to_contain_text("PS5")

            click_answering(page, row(page, "things-list", "bicycle").get_by_role("button", name="Remove", exact=True),
                            accept=True)
            expect(page.locator("#status")).to_contain_text("Removed bicycle.")
            expect(page.locator("#things-list")).not_to_contain_text("bicycle")

            # Sign out.
            page.get_by_role("button", name="Sign out", exact=True).click()
            expect(page.locator("#status")).to_have_text("Signed out.")
            expect(page.locator("#sign-in")).to_be_visible()
        finally:
            browser.close()

    unexpected = [message for message in errors if not EXPECTED_REFUSALS.search(message)]
    assert unexpected == [], f"console errors: {unexpected}"
