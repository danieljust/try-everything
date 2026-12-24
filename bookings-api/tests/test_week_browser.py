"""Browser test of the week view: a real server on a free port, driven by the installed Google Chrome.

The browser's clock is fixed to Wednesday 23 December 2026, so the week is Monday 21 to Sunday 27 December.
Every button and control is clicked: sign in (wrong and right PIN), week navigation, only mine, notices (mark
read), create (with a whole-day option, a clash, and a refused duration), edit (saved, and a clash in the edit
form, closed), drop out, cancel (dismissed, then accepted), sign out, and an expired session. It runs at desktop
and at 390px, and checks there is no sideways scrolling on the phone. Any console error or page error that is
not an expected refusal fails the test.
"""

import http.cookiejar
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime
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
EXPECTED_REFUSALS = re.compile(r"status of (401|403|409|422|429) ")

WEDNESDAY = datetime(2026, 12, 23, 10, 0)  # the browser's clock: this week is 21 to 27 December 2026
PAST_WEDNESDAY = datetime(2020, 1, 8, 10, 0)  # for the test with a removed Member: the week of 6 January 2020


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    """Starts the backend with a temporary database on a free port, and stops it afterwards."""
    port = free_port()
    env = {**os.environ, "BOOKINGS_DB": str(tmp_path / "week.db")}
    env.pop("ADMIN_PASSWORD", None)
    env.pop("ADMIN_USER", None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(port)],
        cwd=PROJECT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{base}/", timeout=1)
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
    """A plain HTTP call, used to set up bookings the browser then acts on."""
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


def token_for(base, member, pin="1234"):
    status, signed = api(base, "POST", "/login", {"member": member, "pin": pin})
    assert status == 200, status
    return signed["token"]


def admin_api(base):
    """An opener that keeps the admin session cookie, for the admin panel's routes."""
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    body = json.dumps({"username": "admin", "password": "admin"}).encode()
    opener.open(urllib.request.Request(f"{base}/admin/login", data=body, headers={"Content-Type": "application/json"}))
    return opener


def admin_call(opener, base, method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(f"{base}{path}", data=data, method=method, headers={"Content-Type": "application/json"})
    with opener.open(request) as reply:
        return json.loads(reply.read() or b"null")


def book(base, token, date, time, title, members, things=(), duration=None):
    body = {"date": date, "time": time, "title": title, "members": list(members), "things": list(things)}
    if duration is not None:
        body["duration"] = duration
    status, created = api(base, "POST", "/bookings", body, token=token)
    assert status == 201, (status, title)
    return created


def click_answering(page, locator, accept):
    """Clicks, and answers the confirm dialog the click opens: accept it, or dismiss it."""

    def answer(dialog):
        if accept:
            dialog.accept()
        else:
            dialog.dismiss()

    page.once("dialog", answer)
    locator.click()


def booking_item(page, title):
    """The list item of one booking, by its exact title."""
    exact = re.compile(rf"^{re.escape(title)}$")
    return page.locator("li.booking").filter(has=page.locator(".title", has_text=exact))


def day(page, date):
    return page.locator(f'section.day[data-date="{date}"]')


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def set_up_week(base):
    """The bookings the browser test starts from. Alice is the signed-in Member in the test."""
    alice = token_for(base, "Alice")
    bob = token_for(base, "Bob")
    book(base, alice, "2026-12-21", "12:00", "Lunch with Stefan", ["Alice", "Bob"], ["car"], duration=90)
    book(base, bob, "2026-12-21", "16:00", "Car wash", ["Alice", "Bob"], ["car"], duration=60)  # Alice's first notice
    book(base, bob, "2026-12-23", "09:00", "Dentist", ["Bob"], duration=30)  # Alice sees it, but it is not hers
    book(base, alice, "2026-12-24", "10:00", "Haircut", ["Bob"], duration=60)  # Alice made it for Bob


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_every_week_view_control_works_in_the_browser(server, viewport):
    set_up_week(server)
    errors = []
    with playwright_sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            context = browser.new_context(viewport=viewport)
            page = context.new_page()
            page.clock.set_fixed_time(WEDNESDAY)
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{server}/")
            expect = playwright_sync.expect

            # Before sign-in: only the sign-in form.
            expect(page.locator("#sign-in")).to_be_visible()
            expect(page.locator("#app")).to_be_hidden()

            # A wrong PIN is refused, and the reason is shown on the sign-in form.
            page.get_by_label("Member name").fill("Alice")
            page.get_by_label("PIN", exact=True).fill("9999")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#status")).to_contain_text("Wrong member or PIN.")
            expect(page.locator("#sign-in")).to_be_visible()

            # Sign in with the right PIN. The app opens on this week, for everyone.
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#app")).to_be_visible()
            expect(page.locator("#sign-in")).to_be_hidden()
            expect(page.locator("#who")).to_have_text("Alice")
            expect(page.locator("#week-range")).to_have_text(
                "Monday 21 December 2026 to Sunday 27 December 2026")
            for date, heading in [
                ("2026-12-21", "Monday 21 December 2026"),
                ("2026-12-22", "Tuesday 22 December 2026"),
                ("2026-12-23", "Wednesday 23 December 2026"),
                ("2026-12-24", "Thursday 24 December 2026"),
                ("2026-12-25", "Friday 25 December 2026"),
                ("2026-12-26", "Saturday 26 December 2026"),
                ("2026-12-27", "Sunday 27 December 2026"),
            ]:
                expect(day(page, date).locator("h2")).to_have_text(heading)
            expect(day(page, "2026-12-22")).to_contain_text("Nothing booked.")
            expect(booking_item(page, "Lunch with Stefan")).to_be_visible()
            expect(booking_item(page, "Car wash")).to_be_visible()
            expect(booking_item(page, "Dentist")).to_be_visible()
            expect(booking_item(page, "Haircut")).to_be_visible()
            if viewport == PHONE:
                assert no_sideways_scroll(page), "the week must fit the phone width with no sideways scroll"

            # Who may do what: Alice made Haircut and is not in Dentist; she is in Lunch and Car wash.
            dentist = booking_item(page, "Dentist")
            expect(dentist.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
            expect(dentist.get_by_role("button", name="Cancel booking", exact=True)).to_have_count(0)
            expect(dentist.get_by_role("button", name="Drop out", exact=True)).to_have_count(0)
            haircut = booking_item(page, "Haircut")
            expect(haircut.get_by_role("button", name="Edit", exact=True)).to_be_visible()
            expect(haircut.get_by_role("button", name="Cancel booking", exact=True)).to_be_visible()
            expect(haircut.get_by_role("button", name="Drop out", exact=True)).to_have_count(0)
            lunch = booking_item(page, "Lunch with Stefan")
            expect(lunch.get_by_role("button", name="Edit", exact=True)).to_be_visible()
            expect(lunch.get_by_role("button", name="Cancel booking", exact=True)).to_be_visible()
            expect(lunch.get_by_role("button", name="Drop out", exact=True)).to_be_visible()

            # Next, previous and this week.
            page.get_by_role("button", name="Next week", exact=True).click()
            expect(page.locator("#week-range")).to_have_text(
                "Monday 28 December 2026 to Sunday 3 January 2027")
            expect(day(page, "2026-12-28").locator("h2")).to_have_text("Monday 28 December 2026")
            expect(booking_item(page, "Lunch with Stefan")).to_have_count(0)
            page.get_by_role("button", name="Previous week", exact=True).click()
            expect(page.locator("#week-range")).to_have_text(
                "Monday 21 December 2026 to Sunday 27 December 2026")
            expect(booking_item(page, "Lunch with Stefan")).to_be_visible()
            page.get_by_role("button", name="Next week", exact=True).click()
            page.get_by_role("button", name="This week", exact=True).click()
            expect(page.locator("#week-range")).to_have_text(
                "Monday 21 December 2026 to Sunday 27 December 2026")

            # Only mine: the Bookings Alice is in. Dentist (Bob only) and Haircut (Bob only) are hidden.
            only_mine = page.get_by_label("Only mine")
            only_mine.check()
            expect(booking_item(page, "Dentist")).to_have_count(0)
            expect(booking_item(page, "Haircut")).to_have_count(0)
            expect(booking_item(page, "Lunch with Stefan")).to_be_visible()
            expect(booking_item(page, "Car wash")).to_be_visible()
            only_mine.uncheck()
            expect(booking_item(page, "Dentist")).to_be_visible()
            expect(booking_item(page, "Haircut")).to_be_visible()

            # Notices: one unread, from Bob's Car wash. Mark it read.
            expect(page.locator("#notices-count")).to_have_text("1 unread")
            expect(page.locator("#notice-list")).to_contain_text("Bob booked 'Car wash'")
            page.locator("#notice-list li").filter(has_text="Bob booked 'Car wash'").get_by_role(
                "button", name="Mark as read", exact=True).click()
            expect(page.locator("#notices-count")).to_have_text("0 unread")
            expect(page.get_by_role("button", name="Mark as read", exact=True)).to_have_count(0)

            # Create a booking: Tuesday, 18:00 for 45 minutes, for Alice.
            form = page.locator("#new-booking")
            form.get_by_label("Date", exact=True).fill("2026-12-22")
            form.get_by_label("Time", exact=True).fill("18:00")
            form.get_by_label("Duration (minutes)").fill("45")
            form.get_by_label("Title", exact=True).fill("Piano")
            form.get_by_label("Alice", exact=True).check()
            form.get_by_role("button", name="Book", exact=True).click()
            expect(form.locator(".form-message")).to_have_text("Booked 'Piano'.")
            expect(day(page, "2026-12-22").locator("li.booking").filter(has_text="Piano")).to_be_visible()
            expect(day(page, "2026-12-22")).to_contain_text("18:00")

            # Whole day: Saturday, 24 hours from midnight. The time and duration are fixed while it is on.
            form.get_by_label("Date", exact=True).fill("2026-12-26")
            form.get_by_label("Title", exact=True).fill("Ski trip")
            form.get_by_label("Whole day").check()
            expect(form.get_by_label("Time", exact=True)).to_be_disabled()
            expect(form.get_by_label("Duration (minutes)")).to_be_disabled()
            form.get_by_role("button", name="Book", exact=True).click()
            expect(form.locator(".form-message")).to_have_text("Booked 'Ski trip'.")
            expect(day(page, "2026-12-26").locator("li.booking").filter(has_text="Ski trip")).to_contain_text("All day")
            form.get_by_label("Whole day").uncheck()
            expect(form.get_by_label("Time", exact=True)).to_be_enabled()
            expect(form.get_by_label("Duration (minutes)")).to_be_enabled()

            # A clash: Bob and the car at 13:00 on Monday overlap Lunch with Stefan (12:00 for 90 minutes).
            form.get_by_label("Date", exact=True).fill("2026-12-21")
            form.get_by_label("Time", exact=True).fill("13:00")
            form.get_by_label("Duration (minutes)").fill("30")
            form.get_by_label("Title", exact=True).fill("Drive")
            form.get_by_label("Alice", exact=True).uncheck()
            form.get_by_label("Bob", exact=True).check()
            form.get_by_label("car", exact=True).check()
            form.get_by_role("button", name="Book", exact=True).click()
            clash = form.locator(".form-message")
            expect(clash).to_contain_text("Bob")
            expect(clash).to_contain_text("car")
            expect(clash).to_contain_text("Lunch with Stefan")
            expect(clash).to_contain_text("12:00")
            expect(booking_item(page, "Drive")).to_have_count(0)

            # Refused by the rules, not by a clash: a duration under 15 minutes.
            form.get_by_label("Date", exact=True).fill("2026-12-22")
            form.get_by_label("Time", exact=True).fill("20:00")
            form.get_by_label("Duration (minutes)").fill("10")
            form.get_by_label("Title", exact=True).fill("Quick")
            form.get_by_label("Bob", exact=True).uncheck()
            form.get_by_label("car", exact=True).uncheck()
            form.get_by_label("Alice", exact=True).check()
            form.get_by_role("button", name="Book", exact=True).click()
            expect(form.locator(".form-message")).to_contain_text("greater than or equal to 15")
            expect(booking_item(page, "Quick")).to_have_count(0)

            # Edit Haircut: a new title and time, saved. The item closes its form.
            haircut = booking_item(page, "Haircut")
            haircut.get_by_role("button", name="Edit", exact=True).click()
            edit = haircut.locator("form.edit-form")
            expect(edit).to_be_visible()
            edit.get_by_label("Title", exact=True).fill("Haircut and beard")
            edit.get_by_label("Time", exact=True).fill("11:00")
            edit.get_by_role("button", name="Save changes", exact=True).click()
            expect(booking_item(page, "Haircut and beard")).to_contain_text("11:00")
            expect(booking_item(page, "Haircut and beard").locator("form.edit-form")).to_be_hidden()

            # Edit a clash: Lunch moved to 15:30 would overlap Car wash (Alice, Bob and the car). It is refused,
            # the message is shown in the edit form, and Cancel edit closes it with Lunch unchanged.
            lunch = booking_item(page, "Lunch with Stefan")
            lunch.get_by_role("button", name="Edit", exact=True).click()
            edit = lunch.locator("form.edit-form")
            edit.get_by_label("Time", exact=True).fill("15:30")
            edit.get_by_role("button", name="Save changes", exact=True).click()
            expect(edit.locator(".form-message")).to_contain_text("Car wash")
            expect(edit.locator(".form-message")).to_contain_text("car")
            edit.get_by_role("button", name="Cancel edit", exact=True).click()
            expect(edit).to_be_hidden()
            expect(booking_item(page, "Lunch with Stefan")).to_contain_text("12:00")

            # Drop out of Car wash: Alice stays out of it, Bob keeps it, and Alice loses its buttons.
            car_wash = booking_item(page, "Car wash")
            car_wash.get_by_role("button", name="Drop out", exact=True).click()
            expect(car_wash.get_by_role("button", name="Drop out", exact=True)).to_have_count(0)
            expect(car_wash.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
            expect(car_wash.get_by_role("button", name="Cancel booking", exact=True)).to_have_count(0)
            expect(car_wash).to_be_visible()

            # Cancel Haircut: refused on the dialog first (it stays), then accepted (it goes).
            haircut = booking_item(page, "Haircut and beard")
            click_answering(page, haircut.get_by_role("button", name="Cancel booking", exact=True), accept=False)
            expect(booking_item(page, "Haircut and beard")).to_be_visible()
            click_answering(page, booking_item(page, "Haircut and beard").get_by_role(
                "button", name="Cancel booking", exact=True), accept=True)
            expect(booking_item(page, "Haircut and beard")).to_have_count(0)

            # Sign out: back to the sign-in form, and the week is hidden.
            page.get_by_role("button", name="Sign out", exact=True).click()
            expect(page.locator("#sign-in")).to_be_visible()
            expect(page.locator("#app")).to_be_hidden()

            # An expired session: signed in again, the cookies go, and the next request is refused.
            page.get_by_label("Member name").fill("Alice")
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#app")).to_be_visible()
            context.clear_cookies()
            page.get_by_role("button", name="Next week", exact=True).click()
            expect(page.locator("#sign-in")).to_be_visible()
            expect(page.locator("#status")).to_contain_text("Your session has ended")
            if viewport == PHONE:
                assert no_sideways_scroll(page), "the sign-in form must fit the phone width too"
        finally:
            browser.close()

    unexpected = [message for message in errors if not EXPECTED_REFUSALS.search(message)]
    assert unexpected == [], f"console errors: {unexpected}"


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_a_removed_member_does_not_stop_the_other_fields_being_edited(server, viewport):
    """A Member removed from the family stays in an old Booking. Editing its title must still work."""
    admin = admin_api(server)
    carol = admin_call(admin, server, "POST", "/admin/api/members", {"name": "Carol"})
    alice = token_for(server, "Alice")
    book(server, alice, "2020-01-07", "10:00", "Old walk", ["Alice", "Carol"])
    admin_call(admin, server, "DELETE", f"/admin/api/members/{carol['id']}")

    errors = []
    with playwright_sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(viewport=viewport)
            page.clock.set_fixed_time(PAST_WEDNESDAY)
            page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(f"{server}/")
            page.get_by_label("Member name").fill("Alice")
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            playwright_sync.expect(page.locator("#week-range")).to_have_text(
                "Monday 6 January 2020 to Sunday 12 January 2020")

            walk = booking_item(page, "Old walk")
            expect = playwright_sync.expect
            expect(walk).to_contain_text("Carol")
            walk.get_by_role("button", name="Edit", exact=True).click()
            edit = walk.locator("form.edit-form")
            expect(edit.get_by_label("Carol")).to_be_disabled()  # shown as removed, and kept as it is
            edit.get_by_label("Title", exact=True).fill("Old walk, renamed")
            edit.get_by_role("button", name="Save changes", exact=True).click()
            expect(booking_item(page, "Old walk, renamed")).to_contain_text("Carol")
            expect(booking_item(page, "Old walk, renamed").locator("form.edit-form")).to_be_hidden()
        finally:
            browser.close()

    unexpected = [message for message in errors if not EXPECTED_REFUSALS.search(message)]
    assert unexpected == [], f"console errors: {unexpected}"
