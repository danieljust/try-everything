"""Browser test of the command box: a real server on a free port, a stand-in router on another, and the installed
Google Chrome. Every new control is clicked: Send (answer, proposal, refusal, router down), Confirm, Cancel, and the
buttons that are switched off while a request is in flight. It runs at desktop and at 390px, and checks there is no
sideways scrolling on the phone. Any console error that is not an expected refusal fails the test.
"""

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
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
PLACEHOLDER = re.compile(r"<[A-Z_]+[0-9a-f]{6}_\d+>")
# Refusals the test asks for on purpose: the browser logs each as a console error, and only these are allowed.
# 401 is the page asking, before sign-in, whether anyone is signed in; the other codes are the refusals asked for.
EXPECTED_REFUSALS = re.compile(r"status of (401|404|409|503) ")
FUTURE = "2027-03-01"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def tool_reply(name, arguments):
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [{
        "id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}}]}


def answer_for(masked):
    """What the stand-in model picks, from the masked command it is shown. It works only with placeholders."""
    found = PLACEHOLDER.findall(masked)
    lowered = masked.lower()
    if "router is down" in lowered:
        return None  # the stand-in answers with an error
    if "slow" in lowered:
        time.sleep(1.5)
    if lowered.startswith("what is on"):
        return tool_reply("list_bookings", {"date": FUTURE})
    if lowered.startswith("cancel"):
        title = "Nothing" if "nothing" in lowered else "Lunch"
        return tool_reply("cancel_booking", {"date": FUTURE, "title": title})
    if lowered.startswith("move"):
        return tool_reply("move_booking", {"current_date": FUTURE, "current_title": "Lunch", "new_time": "13:00"})
    return tool_reply("create_booking", {
        "date": FUTURE, "time": "12:00", "title": "Lunch", "members": found[:1],
    })


@pytest.fixture
def router():
    """The stand-in router: it answers the command box's requests, and the test can see what it was sent."""
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            answer = answer_for(body["messages"][-1]["content"])
            if answer is None:
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = json.dumps(answer).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.seen = seen
    yield server
    server.shutdown()


@pytest.fixture
def server(tmp_path, router):
    """Starts the backend with a temporary database, pointed at the stand-in router, and stops it afterwards."""
    port = free_port()
    env = {**os.environ, "BOOKINGS_DB": str(tmp_path / "commands.db"),
           "ROUTER_URL": f"http://127.0.0.1:{router.server_port}/v1/chat/completions",
           "FREELLMAPI_API_KEY": "test-key-not-real", "BOOKINGS_ENV_FILE": str(tmp_path / "no-such.env")}
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "ADMIN_PASSWORD", "ADMIN_USER"):
        env.pop(name, None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(port)],
        cwd=PROJECT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):  # up to 30 s: a loaded machine starts slowly
            try:
                urllib.request.urlopen(f"{base}/", timeout=1)
                break
            except urllib.error.HTTPError:
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        else:
            pytest.fail("the server did not start")
        yield base
    finally:
        process.terminate()
        process.wait(timeout=10)


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_every_command_control_works_in_the_browser(server, router, viewport):
    errors = []
    with playwright_sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_context(viewport=viewport).new_page()
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{server}/")
            expect = playwright_sync.expect
            send = page.locator("#command-send")
            confirm = page.locator("#command-confirm")
            cancel = page.locator("#command-cancel")
            reply = page.locator("#command-reply")

            page.get_by_label("Member name").fill("Alice")
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#app")).to_be_visible()
            expect(page.locator("#command-proposal")).to_be_hidden()

            # A lookup is answered at once, with no OK asked, and changes nothing.
            page.get_by_label("Command").fill(f"what is on {FUTURE}")
            send.click()
            # The first command on a fresh server loads the name-finding model, which is slow on a busy machine.
            expect(reply).to_contain_text("No Bookings on", timeout=30000)
            expect(page.locator("#command-proposal")).to_be_hidden()

            # A create is shown with what was understood; nothing is booked until Confirm.
            page.get_by_label("Command").fill("lunch with Bob at noon")
            send.click()
            expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'")
            expect(page.locator("#command-understood")).to_contain_text("Nothing changes until you confirm.")
            expect(confirm).to_be_visible()
            expect(cancel).to_be_visible()
            expect(page.get_by_label("Command")).to_have_value("")
            assert "Bob" not in json.dumps(router.seen)  # the model was only shown a placeholder

            # Cancel discards the proposal; the booking is not made.
            cancel.click()
            expect(page.locator("#command-proposal")).to_be_hidden()
            expect(reply).to_have_text("Cancelled. Nothing was changed.")

            # Confirm makes it, once.
            page.get_by_label("Command").fill("lunch with Bob at noon")
            send.click()
            expect(confirm).to_be_visible()
            confirm.click()
            expect(reply).to_contain_text("Booked 'Lunch'")
            expect(page.locator("#command-proposal")).to_be_hidden()
            expect(send).to_be_enabled()

            # A move and a cancel go through the same way.
            page.get_by_label("Command").fill("cancel lunch")
            send.click()
            expect(page.locator("#command-understood")).to_contain_text("Cancel 'Lunch'")
            confirm.click()
            expect(reply).to_contain_text("Cancelled 'Lunch'")

            # The router being down is a clear message, and nothing changes.
            page.get_by_label("Command").fill("router is down, lunch")
            send.click()
            expect(reply).to_contain_text("The agent is not available right now. Nothing was changed.")
            expect(page.get_by_label("Command")).to_have_value("router is down, lunch")  # not sent, so it comes back

            # Shift+Enter starts a new line; Enter sends, and the box is emptied at once, before the reply.
            box = page.get_by_label("Command")
            box.fill("slow what is on")
            box.press("Shift+Enter")
            expect(box).to_have_value("slow what is on\n")
            sent = len(router.seen)
            box.press("Enter")
            expect(box).to_have_value("")
            expect(send).to_be_disabled()
            box.fill("again")
            box.press("Enter")  # ignored while one command is in flight
            expect(send).to_be_enabled(timeout=10000)
            assert len(router.seen) == sent + 1
            expect(box).to_have_value("again")

            # While a request is in flight, the command controls are switched off.
            page.get_by_label("Command").fill("slow lunch at noon")
            send.click()
            expect(send).to_be_disabled()
            expect(confirm).to_be_disabled()
            expect(cancel).to_be_disabled()
            expect(send).to_be_enabled(timeout=10000)
            expect(confirm).to_be_visible()
            expect(confirm).to_be_enabled()
            confirm.click()
            expect(reply).to_contain_text("Booked 'Lunch'")

            # A refusal shows its reason, and the box is emptied all the same.
            page.get_by_label("Command").fill("cancel nothing")
            send.click()
            expect(reply).to_contain_text("No Booking called 'Nothing'")
            expect(page.get_by_label("Command")).to_have_value("")

            # A new command takes the place of a proposal still waiting, which can no longer be confirmed here.
            page.get_by_label("Command").fill("lunch with Bob at one")
            send.click()
            expect(confirm).to_be_visible()
            page.get_by_label("Command").fill(f"what is on {FUTURE}")
            send.click()
            expect(page.locator("#command-proposal")).to_be_hidden()
            expect(reply).to_contain_text("Bookings on")

            # Signing out, and signing in as another Member, clear the box, its reply and any proposal.
            page.get_by_label("Command").fill("half typed for alice")
            page.locator("#sign-out").click()
            expect(page.locator("#sign-in")).to_be_visible()
            page.get_by_label("Member name").fill("Bob")
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#app")).to_be_visible()
            expect(page.get_by_label("Command")).to_have_value("")
            expect(reply).to_have_text("")
            expect(page.locator("#command-proposal")).to_be_hidden()

            assert no_sideways_scroll(page), "the command box is wider than the phone"
        finally:
            browser.close()

    unexpected = [error for error in errors if not EXPECTED_REFUSALS.search(error)]
    assert not unexpected, unexpected
