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
from zoneinfo import ZoneInfo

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
        for _ in range(300):  # up to 30 s: a loaded machine starts slowly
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
    """Clicks, and answers the confirm dialog the click opens: accept it, or dismiss it. Waits for that dialog."""
    with page.expect_event("dialog") as event:
        locator.click()
    if accept:
        event.value.accept()
    else:
        event.value.dismiss()


def booking_item(page, title):
    """The list item of one booking, by its exact title."""
    exact = re.compile(rf"^{re.escape(title)}$")
    return page.locator("li.booking").filter(has=page.locator(".title", has_text=exact))


def day(page, date):
    return page.locator(f'section.day[data-date="{date}"]')


def show_day(page, date):
    """Enlarges a day. On a phone only the enlarged day is on screen, and the strip picks it."""
    strip = page.locator(f'#day-strip button[data-date="{date}"]')
    if strip.is_visible():
        strip.click()
    else:
        day(page, date).locator(".day-button").click()


def open_booking(page, title):
    """Taps a Booking, as a person does to reach its details and buttons. An open one is left open."""
    item = booking_item(page, title)
    playwright_sync.expect(item).to_have_count(1)
    show_day(page, item.evaluate("node => node.closest('.day').dataset.date"))
    opener = item.locator("button.opener")
    if opener.get_attribute("aria-expanded") == "false":
        opener.click()
    return item


def on_its_day(page, title):
    """The list item of a Booking, after enlarging its day."""
    item = booking_item(page, title)
    playwright_sync.expect(item).to_have_count(1)
    show_day(page, item.evaluate("node => node.closest('.day').dataset.date"))
    return item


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
            expect(on_its_day(page, "Lunch with Stefan")).to_be_visible()
            expect(on_its_day(page, "Car wash")).to_be_visible()
            expect(on_its_day(page, "Dentist")).to_be_visible()
            expect(on_its_day(page, "Haircut")).to_be_visible()
            if viewport == PHONE:
                assert no_sideways_scroll(page), "the week must fit the phone width with no sideways scroll"

            # Who may do what: Alice made Haircut and is not in Dentist; she is in Lunch and Car wash.
            dentist = open_booking(page, "Dentist")
            expect(dentist.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
            expect(dentist.get_by_role("button", name="Cancel booking", exact=True)).to_have_count(0)
            expect(dentist.get_by_role("button", name="Drop out", exact=True)).to_have_count(0)
            haircut = open_booking(page, "Haircut")
            expect(haircut.get_by_role("button", name="Edit", exact=True)).to_be_visible()
            expect(haircut.get_by_role("button", name="Cancel booking", exact=True)).to_be_visible()
            expect(haircut.get_by_role("button", name="Drop out", exact=True)).to_have_count(0)
            lunch = open_booking(page, "Lunch with Stefan")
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
            expect(on_its_day(page, "Lunch with Stefan")).to_be_visible()
            page.get_by_role("button", name="Next week", exact=True).click()
            page.get_by_role("button", name="This week", exact=True).click()
            expect(page.locator("#week-range")).to_have_text(
                "Monday 21 December 2026 to Sunday 27 December 2026")

            # Only mine: the Bookings Alice is in. Dentist (Bob only) and Haircut (Bob only) are hidden.
            only_mine = page.get_by_label("Only mine")
            only_mine.check()
            expect(booking_item(page, "Dentist")).to_have_count(0)
            expect(booking_item(page, "Haircut")).to_have_count(0)
            expect(on_its_day(page, "Lunch with Stefan")).to_be_visible()
            expect(on_its_day(page, "Car wash")).to_be_visible()
            only_mine.uncheck()
            expect(on_its_day(page, "Dentist")).to_be_visible()
            expect(on_its_day(page, "Haircut")).to_be_visible()

            # Notices: one unread, from Bob's Car wash. They are collapsed until opened. Mark it read.
            expect(page.locator("#notices-count")).to_have_text("1 unread")
            jump = page.get_by_role("button", name="1 new notice", exact=True)
            jump.click()  # the count at the top opens the list below the week
            expect(page.locator("#notice-list")).to_be_in_viewport()
            expect(page.locator("#notice-list")).to_contain_text("Bob booked 'Car wash'")
            page.locator("#notice-list li").filter(has_text="Bob booked 'Car wash'").get_by_role(
                "button", name="Mark as read", exact=True).click()
            expect(page.locator("#notices-count")).to_have_text("0 unread")
            expect(page.locator("#unread-jump")).to_be_hidden()
            expect(page.get_by_role("button", name="Mark as read", exact=True)).to_have_count(0)

            # Create a booking: Tuesday, 18:00 for 45 minutes, for Alice. The form opens behind its button.
            page.get_by_role("button", name="New booking", exact=True).click()
            form = page.locator("#new-booking")
            form.get_by_label("Date", exact=True).fill("2026-12-22")
            form.get_by_label("Time", exact=True).fill("18:00")
            form.get_by_label("Duration (minutes)").fill("45")
            form.get_by_label("Title", exact=True).fill("Piano")
            form.get_by_label("Alice", exact=True).check()
            form.get_by_role("button", name="Book", exact=True).click()
            expect(form.locator(".form-message")).to_have_text("Booked 'Piano'.")
            expect(form.locator(".form-message.done")).to_have_count(1)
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
            expect(form.locator(".form-message.done")).to_have_count(0)  # a refusal is not styled as a success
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
            haircut = open_booking(page, "Haircut")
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
            lunch = open_booking(page, "Lunch with Stefan")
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
            car_wash = open_booking(page, "Car wash")
            car_wash.get_by_role("button", name="Drop out", exact=True).click()
            expect(car_wash.get_by_role("button", name="Drop out", exact=True)).to_have_count(0)
            expect(car_wash.get_by_role("button", name="Edit", exact=True)).to_have_count(0)
            expect(car_wash.get_by_role("button", name="Cancel booking", exact=True)).to_have_count(0)
            expect(car_wash).to_be_visible()

            # Cancel Haircut: refused on the dialog first (it stays), then accepted (it goes).
            haircut = open_booking(page, "Haircut and beard")
            click_answering(page, haircut.get_by_role("button", name="Cancel booking", exact=True), accept=False)
            expect(on_its_day(page, "Haircut and beard")).to_be_visible()
            click_answering(page, booking_item(page, "Haircut and beard").get_by_role(
                "button", name="Cancel booking", exact=True), accept=True)
            expect(booking_item(page, "Haircut and beard")).to_have_count(0)

            # Sign out: back to the sign-in form, and the week is hidden.
            page.get_by_role("button", name="Sign out", exact=True).click()
            expect(page.locator("#sign-in")).to_be_visible()
            expect(page.locator("#app")).to_be_hidden()

            # An expired session: signed in again, the first load finishes, then the cookies go and the next request
            # is refused.
            page.get_by_label("Member name").fill("Alice")
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            expect(page.locator("#app")).to_be_visible()
            expect(on_its_day(page, "Lunch with Stefan")).to_be_visible()
            expect(page.locator("#notices-count")).to_have_text("0 unread")
            page.wait_for_load_state("networkidle")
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

            walk = open_booking(page, "Old walk")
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


@pytest.fixture
def make_page(server):
    """Opens the week page in a fresh browser: at a viewport, a browser clock and a timezone of the test's choice.

    Any console error or page error that is not an expected refusal fails the test that used it.
    """
    errors = []
    aborts = {"allowed": False}
    cm = playwright_sync.sync_playwright()
    playwright = cm.__enter__()
    browser = playwright.chromium.launch(channel="chrome", headless=True)

    def make(viewport=DESKTOP, clock=WEDNESDAY, timezone_id=None, before_load=None, allow_aborts=False):
        aborts["allowed"] = aborts["allowed"] or allow_aborts  # a test that aborts requests on purpose says so
        context = browser.new_context(viewport=viewport, timezone_id=timezone_id)
        page = context.new_page()
        page.clock.set_fixed_time(clock)
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        if before_load:
            before_load(page)
        page.goto(f"{server}/")
        return page

    try:
        yield make
    finally:
        browser.close()
        cm.__exit__(None, None, None)
    unexpected = [
        message for message in errors
        if not EXPECTED_REFUSALS.search(message) and not (aborts["allowed"] and "ERR_FAILED" in message)
    ]
    assert unexpected == [], f"console errors: {unexpected}"


def sign_in(page, member="Alice", pin="1234"):
    page.get_by_label("Member name").fill(member)
    page.get_by_label("PIN", exact=True).fill(pin)
    page.get_by_role("button", name="Sign in", exact=True).click()
    playwright_sync.expect(page.locator("#app")).to_be_visible()


def week_range(page):
    return page.locator("#week-range")


MONDAY_21_TO_SUNDAY_27 = "Monday 21 December 2026 to Sunday 27 December 2026"


def test_today_is_on_the_first_screen_at_phone_width(make_page, server):
    set_up_week(server)
    page = make_page(viewport=PHONE)
    sign_in(page)
    expect = playwright_sync.expect
    expect(day(page, "2026-12-23").locator("h2")).to_be_visible()
    heading = day(page, "2026-12-23").locator("h2").bounding_box()
    dentist = booking_item(page, "Dentist").bounding_box()
    assert heading["y"] + heading["height"] < PHONE["height"], "today's heading must be on the first screen"
    assert dentist["y"] + dentist["height"] < PHONE["height"], "today's first booking must be on the first screen"
    assert no_sideways_scroll(page)


def test_today_is_enlarged_and_tapping_another_day_takes_its_place(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    today, thursday = day(page, "2026-12-23"), day(page, "2026-12-24")
    expect(today).to_have_class(re.compile(r"\bselected\b"))
    wide = today.bounding_box()["width"]
    assert wide > 2 * thursday.bounding_box()["width"]
    expect(page.get_by_role("button", name="Edit", exact=True)).to_have_count(0)  # behind a tap

    thursday.locator(".day-button").click()
    expect(thursday).to_have_class(re.compile(r"\bselected\b"))
    expect(today).not_to_have_class(re.compile(r"\bselected\b"))
    page.wait_for_timeout(400)  # the columns glide
    assert thursday.bounding_box()["width"] > 2 * today.bounding_box()["width"]

    haircut = booking_item(page, "Haircut")
    haircut.locator("button.opener").click()
    expect(haircut.get_by_role("button", name="Edit", exact=True)).to_be_visible()
    haircut.locator("button.opener").click()
    expect(haircut.get_by_role("button", name="Edit", exact=True)).to_be_hidden()


@pytest.mark.parametrize("width", [900, 1280])
def test_the_edit_form_is_wide_enough_at_desktop_widths(make_page, server, width):
    set_up_week(server)
    page = make_page(viewport={"width": width, "height": 800})
    sign_in(page)
    lunch = open_booking(page, "Lunch with Stefan")
    lunch.get_by_role("button", name="Edit", exact=True).click()
    title = lunch.locator("form.edit-form").get_by_label("Title", exact=True).bounding_box()
    assert title["width"] >= 300, f"the edit form's title input is squeezed to {title['width']}px"
    assert no_sideways_scroll(page)


def test_week_change_keeps_typed_values_in_the_new_booking_and_open_edit_forms(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    page.get_by_role("button", name="New booking", exact=True).click()
    form = page.locator("#new-booking")
    form.get_by_label("Title", exact=True).fill("Draft")
    form.get_by_label("Bob", exact=True).check()
    haircut = open_booking(page, "Haircut")
    haircut.get_by_role("button", name="Edit", exact=True).click()
    haircut.locator("form.edit-form").get_by_label("Title", exact=True).fill("Haircut typed")

    page.get_by_role("button", name="Next week", exact=True).click()
    expect(week_range(page)).to_have_text("Monday 28 December 2026 to Sunday 3 January 2027")
    page.get_by_role("button", name="Previous week", exact=True).click()
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    expect(form.get_by_label("Title", exact=True)).to_have_value("Draft")
    expect(form.get_by_label("Bob", exact=True)).to_be_checked()
    expect(booking_item(page, "Haircut").locator("form.edit-form")).to_be_visible()
    expect(booking_item(page, "Haircut").locator("form.edit-form").get_by_label("Title", exact=True)).to_have_value(
        "Haircut typed")


def test_only_mine_keeps_typed_values_in_the_new_booking_and_open_edit_forms(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    page.get_by_role("button", name="New booking", exact=True).click()
    form = page.locator("#new-booking")
    form.get_by_label("Title", exact=True).fill("Draft two")
    haircut = open_booking(page, "Haircut")
    haircut.get_by_role("button", name="Edit", exact=True).click()
    haircut.locator("form.edit-form").get_by_label("Title", exact=True).fill("Haircut kept")

    page.get_by_label("Only mine").check()
    expect(booking_item(page, "Haircut")).to_have_count(0)
    page.get_by_label("Only mine").uncheck()
    expect(form.get_by_label("Title", exact=True)).to_have_value("Draft two")
    expect(booking_item(page, "Haircut").locator("form.edit-form").get_by_label("Title", exact=True)).to_have_value(
        "Haircut kept")


def test_whole_day_untick_restores_the_previous_time_and_duration(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    page.get_by_role("button", name="New booking", exact=True).click()
    form = page.locator("#new-booking")
    form.get_by_label("Time", exact=True).fill("18:00")
    form.get_by_label("Duration (minutes)").fill("45")
    form.get_by_label("Whole day").check()
    expect(form.get_by_label("Duration (minutes)")).to_have_value("1440")
    form.get_by_label("Whole day").uncheck()
    expect(form.get_by_label("Time", exact=True)).to_have_value("18:00")
    expect(form.get_by_label("Duration (minutes)")).to_have_value("45")

    lunch = open_booking(page, "Lunch with Stefan")
    lunch.get_by_role("button", name="Edit", exact=True).click()
    edit = lunch.locator("form.edit-form")
    edit.get_by_label("Whole day").check()
    edit.get_by_label("Whole day").uncheck()
    expect(edit.get_by_label("Time", exact=True)).to_have_value("12:00")
    expect(edit.get_by_label("Duration (minutes)")).to_have_value("90")


def test_sign_out_clears_the_week_and_a_late_load_cannot_bring_it_back(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    page.get_by_role("button", name="New booking", exact=True).click()
    page.locator("#new-booking").get_by_label("Title", exact=True).fill("Left over")

    held = []
    page.route(lambda url: "dayFrom=2026-12-28" in url, lambda route: held.append(route))
    page.get_by_role("button", name="Next week", exact=True).click()
    expect(page.locator("#days")).to_be_visible()
    page.get_by_role("button", name="Sign out", exact=True).click()
    expect(page.locator("#sign-in")).to_be_visible()
    expect(page.locator("#status")).to_have_text("Signed out.")
    expect(page.locator("section.day")).to_have_count(0)
    expect(page.locator("#notice-list li")).to_have_count(0)
    expect(page.locator("#notices-count")).to_have_text("0 unread")

    # The load that was still in flight now answers with someone else's booking. It must not appear.
    stale = json.dumps([{"id": 999, "date": "2026-12-28", "time": "08:00", "title": "STALE", "duration": 30,
                         "members": ["Bob"], "things": [], "made_by": "Bob"}])
    for route in held:
        route.fulfill(status=200, content_type="application/json", body=stale)
    page.wait_for_timeout(300)
    expect(page.locator("#status")).to_have_text("Signed out.")
    expect(page.get_by_text("STALE")).to_have_count(0)
    expect(page.locator("section.day")).to_have_count(0)

    sign_in(page)
    expect(page.locator("#new-booking").get_by_label("Title", exact=True)).to_have_value("")


def test_a_failed_request_shows_a_message_and_keeps_the_old_week(make_page, server):
    set_up_week(server)
    page = make_page(allow_aborts=True)
    sign_in(page)
    expect = playwright_sync.expect
    status = page.locator("#status")

    page.route(lambda url: "dayFrom=2026-12-28" in url, lambda route: route.abort())
    page.get_by_role("button", name="Next week", exact=True).click()
    expect(status).to_contain_text("Cannot reach the server")
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    expect(on_its_day(page, "Lunch with Stefan")).to_be_visible()
    page.unroute(lambda url: "dayFrom=2026-12-28" in url)

    page.route(lambda url: url.endswith("/bookings") and True, lambda route: route.abort())
    page.get_by_role("button", name="New booking", exact=True).click()
    form = page.locator("#new-booking")
    form.get_by_label("Date", exact=True).fill("2026-12-22")
    form.get_by_label("Time", exact=True).fill("18:00")
    form.get_by_label("Title", exact=True).fill("Offline")
    form.get_by_role("button", name="Book", exact=True).click()
    expect(form.locator(".form-message")).to_contain_text("Cannot reach the server")
    page.unroute(lambda url: url.endswith("/bookings"))

    page.locator("#notices summary").click()
    page.route(lambda url: url.endswith("/notices/read"), lambda route: route.abort())
    page.get_by_role("button", name="Mark as read", exact=True).click()
    expect(status).to_contain_text("Cannot reach the server")


def test_a_failed_sign_in_check_on_open_is_shown(make_page, server):
    page = make_page(allow_aborts=True,
                     before_load=lambda p: p.route(lambda url: url.endswith("/me"), lambda route: route.abort()))
    playwright_sync.expect(page.locator("#status")).to_contain_text("Cannot reach the server")
    playwright_sync.expect(page.locator("#sign-in")).to_be_visible()


@pytest.mark.parametrize("clock", [datetime(2026, 12, 27, 10, 0), datetime(2026, 12, 21, 0, 30)],
                         ids=["sunday", "monday-just-after-midnight"])
def test_sunday_and_monday_open_on_the_right_week(make_page, server, clock):
    set_up_week(server)
    page = make_page(clock=clock)
    sign_in(page)
    playwright_sync.expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    page.get_by_role("button", name="Next week", exact=True).click()
    page.get_by_role("button", name="This week", exact=True).click()
    playwright_sync.expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)


def test_far_from_utc_near_midnight_each_booking_lands_on_its_own_day(make_page, server):
    alice = token_for(server, "Alice")
    bob = token_for(server, "Bob")
    book(server, bob, "2026-12-27", "09:00", "Sunday run", ["Bob"])
    book(server, alice, "2026-12-21", "09:00", "Monday run", ["Alice"])
    zone = "Pacific/Kiritimati"  # UTC+14: late Sunday evening here is still Sunday, and far from UTC
    page = make_page(clock=datetime(2026, 12, 27, 23, 30, tzinfo=ZoneInfo(zone)), timezone_id=zone)
    sign_in(page)
    expect = playwright_sync.expect
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    expect(day(page, "2026-12-27").locator("li.booking").filter(has_text="Sunday run")).to_be_visible()
    expect(day(page, "2026-12-21").locator("li.booking").filter(has_text="Monday run")).to_be_visible()


def test_a_delayed_old_response_cannot_replace_a_newer_week(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    held = []
    stale = json.dumps([{"id": 998, "date": "2026-12-28", "time": "08:00", "title": "OLD ANSWER", "duration": 30,
                         "members": ["Bob"], "things": [], "made_by": "Bob"}])

    def hold_first(route):
        if held:
            route.continue_()
        else:
            held.append(route)  # the first answer for the week of 28 December is delayed

    page.route(lambda url: "dayFrom=2026-12-28" in url, hold_first)
    page.get_by_role("button", name="Next week", exact=True).click()  # its answer is held back
    page.get_by_role("button", name="Previous week", exact=True).click()
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    page.get_by_role("button", name="Next week", exact=True).click()
    expect(week_range(page)).to_have_text("Monday 28 December 2026 to Sunday 3 January 2027")
    expect(day(page, "2026-12-28").locator("h2")).to_have_text("Monday 28 December 2026")
    held[0].fulfill(status=200, content_type="application/json", body=stale)
    page.wait_for_timeout(300)
    expect(week_range(page)).to_have_text("Monday 28 December 2026 to Sunday 3 January 2027")
    expect(page.get_by_text("OLD ANSWER")).to_have_count(0)


def test_buttons_are_disabled_while_a_request_is_in_flight(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    held = []

    def hold_post(route):
        if route.request.method == "POST":
            held.append(route)
        else:
            route.continue_()

    page.route(lambda url: url.endswith("/bookings"), hold_post)
    page.get_by_role("button", name="New booking", exact=True).click()
    form = page.locator("#new-booking")
    form.get_by_label("Date", exact=True).fill("2026-12-22")
    form.get_by_label("Time", exact=True).fill("18:00")
    form.get_by_label("Title", exact=True).fill("Held")
    form.get_by_role("button", name="Book", exact=True).click()
    for _ in range(200):  # the request is sent after the page checks the session, so wait for it to be held
        if held:
            break
        page.wait_for_timeout(25)
    assert held, "the booking request was never sent"
    expect(form.get_by_role("button", name="Book", exact=True)).to_be_disabled()
    for route in held:
        route.continue_()
    expect(form.get_by_role("button", name="Book", exact=True)).to_be_enabled()
    expect(form.locator(".form-message")).to_have_text("Booked 'Held'.")


def test_a_second_tab_signed_in_as_someone_else_is_picked_up_on_focus(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    other = page.context.new_page()
    other.clock.set_fixed_time(WEDNESDAY)
    other.goto(f"{server}/")
    expect(other.locator("#app")).to_be_visible()  # the cookie is shared, so the other tab starts as Alice
    other.get_by_role("button", name="Sign out", exact=True).click()
    expect(other.locator("#sign-in")).to_be_visible()
    sign_in(other, "Bob")
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(page.locator("#who")).to_have_text("Bob")
    dentist = open_booking(page, "Dentist")
    expect(dentist.get_by_role("button", name="Cancel booking", exact=True)).to_be_visible()


def test_focus_refreshes_and_follows_into_the_new_week_when_showing_this_week(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    alice = token_for(server, "Alice")
    book(server, alice, "2026-12-22", "07:00", "Early bird", ["Alice"])
    page.clock.set_fixed_time(datetime(2026, 12, 28, 10, 0))
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(week_range(page)).to_have_text("Monday 28 December 2026 to Sunday 3 January 2027")

    page.get_by_role("button", name="Previous week", exact=True).click()
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    page.clock.set_fixed_time(datetime(2026, 12, 29, 10, 0))
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(week_range(page)).to_have_text(MONDAY_21_TO_SUNDAY_27)
    expect(on_its_day(page, "Early bird")).to_be_visible()


def test_a_reload_keeps_the_member_signed_in_and_a_sign_out_stays_signed_out(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    page.reload()
    expect(page.locator("#app")).to_be_visible()
    expect(page.locator("#who")).to_have_text("Alice")
    page.get_by_role("button", name="Sign out", exact=True).click()
    expect(page.locator("#sign-in")).to_be_visible()
    page.reload()
    expect(page.locator("#sign-in")).to_be_visible()
    expect(page.locator("#app")).to_be_hidden()


def test_an_empty_duration_means_thirty_minutes(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    page.get_by_role("button", name="New booking", exact=True).click()
    form = page.locator("#new-booking")
    form.get_by_label("Date", exact=True).fill("2026-12-22")
    form.get_by_label("Time", exact=True).fill("09:00")
    form.get_by_label("Duration (minutes)").fill("")
    form.get_by_label("Title", exact=True).fill("Default length")
    form.get_by_role("button", name="Book", exact=True).click()
    expect(day(page, "2026-12-22").locator("li.booking").filter(has_text="Default length")).to_contain_text(
        "09:00 to 09:30 (30 min)")


def test_editing_members_and_things_saves_the_change(make_page, server):
    set_up_week(server)
    page = make_page()
    sign_in(page)
    expect = playwright_sync.expect
    lunch = open_booking(page, "Lunch with Stefan")
    lunch.get_by_role("button", name="Edit", exact=True).click()
    edit = lunch.locator("form.edit-form")
    edit.get_by_label("Bob", exact=True).uncheck()
    edit.get_by_label("car", exact=True).uncheck()
    edit.get_by_role("button", name="Save changes", exact=True).click()
    expect(booking_item(page, "Lunch with Stefan").locator(".people")).to_have_text("With Alice. Made by Alice.")


def test_editing_members_of_a_booking_with_a_removed_member_warns_before_saving(make_page, server):
    admin = admin_api(server)
    carol = admin_call(admin, server, "POST", "/admin/api/members", {"name": "Carol"})
    alice = token_for(server, "Alice")
    book(server, alice, "2020-01-07", "10:00", "Old walk", ["Alice", "Carol"])
    admin_call(admin, server, "DELETE", f"/admin/api/members/{carol['id']}")
    page = make_page(clock=PAST_WEDNESDAY)
    sign_in(page)
    expect = playwright_sync.expect
    walk = open_booking(page, "Old walk")
    walk.get_by_role("button", name="Edit", exact=True).click()
    edit = walk.locator("form.edit-form")
    edit.get_by_label("Bob", exact=True).check()
    edit.get_by_role("button", name="Save changes", exact=True).click()
    expect(edit.locator(".form-message")).to_contain_text("Carol was removed")
    expect(edit.locator(".form-message")).to_contain_text("Save changes again")
    expect(booking_item(page, "Old walk")).to_contain_text("With Alice, Carol.")
    edit.get_by_role("button", name="Save changes", exact=True).click()
    expect(booking_item(page, "Old walk").locator(".people")).to_have_text("With Alice, Bob. Made by Alice.")
