"""Fill a running bookings backend with fake bookings, over HTTP.

Usage: python3 seed.py [BASE_URL]   (default http://127.0.0.1:8000)

Standard library only. Creates bookings on days relative to today. A 409 means the
booking already clashes with one there, so it is reported and skipped. Nothing is deleted.
Exits 1 if the backend cannot be reached or any booking fails for another reason.
"""

import datetime
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_BASE_URL = "http://127.0.0.1:8000"
TIMEOUT_SECONDS = 5

# (days from today, time, duration in minutes, title, members, things).
# Duration 1440 at 00:00 is a whole-day booking. Names are the start Members and Things of the backend.
SAMPLES = [
    (0, "09:00", 30, "Standup", ["Alice"], []),
    (0, "12:00", 60, "Lunch with Stefan", ["Alice", "Bob"], []),
    (1, "00:00", 1440, "Trip to Lisbon", ["Alice", "Bob"], []),
    (2, "15:00", 45, "Dentist visit", ["Bob"], []),
    (2, "16:00", 90, "Team planning", ["Alice"], []),
    (3, "08:30", 30, "Gym", ["Bob"], ["car"]),
    (5, "11:00", 60, "Design review", ["Alice"], []),
    (6, "18:00", 120, "Movie night", ["Alice", "Bob"], ["PS5"]),
    (7, "09:30", 30, "Call the accountant", ["Bob"], []),
    (9, "14:00", 30, "Coffee with Maria", ["Alice"], ["car"]),
]


class Unreachable(Exception):
    """The backend cannot be contacted: refused, unknown host, or no answer in time."""


def normalise(base_url):
    """Return the base URL without a trailing slash, or exit with a one-line message."""
    parts = urllib.parse.urlsplit(base_url.strip())
    if parts.scheme not in ("http", "https") or not parts.netloc:
        sys.exit(f"seed: invalid URL {base_url!r}: expected http://HOST:PORT")
    return base_url.strip().rstrip("/")


def post_booking(base_url, date, time, duration, title, members, things):
    body = json.dumps({
        "date": date, "time": time, "duration": duration, "title": title, "members": members, "things": things,
    }).encode()
    request = urllib.request.Request(
        f"{base_url}/bookings", data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")
    except (urllib.error.URLError, socket.timeout, TimeoutError, ConnectionError) as error:
        raise Unreachable(str(getattr(error, "reason", error))) from None


def describe_clash(payload):
    try:
        clash = json.loads(payload)["clashing_booking"]
    except (ValueError, KeyError, TypeError):
        return "an existing booking"
    return f"{clash['time']} ({clash['duration']} min) {clash['title']} (id {clash['id']})"


def main(base_url):
    base_url = normalise(base_url)
    today = datetime.date.today()
    failures = 0
    for days, time, duration, title, members, things in SAMPLES:
        date = (today + datetime.timedelta(days=days)).isoformat()
        label = f"{date} {time} ({duration} min) {title}"
        try:
            status, payload = post_booking(base_url, date, time, duration, title, members, things)
        except Unreachable as error:
            sys.exit(f"seed: cannot reach the backend at {base_url} ({error}); is it running?")
        if status == 201:
            print(f"created  {label}")
        elif status == 409:
            print(f"already there  {label}; clashes with {describe_clash(payload)}")
        else:
            failures += 1
            print(f"failed ({status})  {label}: {payload}")
    if failures:
        sys.exit(f"seed: {failures} booking(s) failed")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BASE_URL)
