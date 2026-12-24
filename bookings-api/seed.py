"""Fill a running bookings backend with fake bookings, over HTTP.

Usage: python3 seed.py [BASE_URL]   (default http://127.0.0.1:8000)

Standard library only. Creates bookings on days relative to today. A 409 means the
booking already clashes with one there, so it is reported and skipped. Nothing is deleted.
"""

import datetime
import json
import sys
import urllib.error
import urllib.request

DEFAULT_BASE_URL = "http://127.0.0.1:8000"

# (days from today, time, duration in minutes, title). Duration 1440 at 00:00 is a whole-day booking.
SAMPLES = [
    (0, "09:00", 30, "Standup"),
    (0, "12:00", 60, "Lunch with Stefan"),
    (1, "00:00", 1440, "Trip to Lisbon"),
    (2, "15:00", 45, "Dentist visit"),
    (2, "16:00", 90, "Team planning"),
    (3, "08:30", 30, "Gym"),
    (5, "11:00", 60, "Design review"),
    (6, "18:00", 120, "Dinner with friends"),
    (7, "09:30", 30, "Call the accountant"),
    (9, "14:00", 30, "Coffee with Maria"),
]


def post_booking(base_url, date, time, duration, title):
    body = json.dumps({"date": date, "time": time, "duration": duration, "title": title}).encode()
    request = urllib.request.Request(
        f"{base_url}/bookings", data=body, headers={"Content-Type": "application/json"}, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            return response.status, json.loads(response.read())
    except urllib.error.HTTPError as error:
        return error.code, error.read().decode(errors="replace")


def main(base_url):
    today = datetime.date.today()
    for days, time, duration, title in SAMPLES:
        date = (today + datetime.timedelta(days=days)).isoformat()
        status, payload = post_booking(base_url, date, time, duration, title)
        label = f"{date} {time} ({duration} min) {title}"
        if status == 201:
            print(f"created  {label}")
        elif status == 409:
            print(f"already there  {label}")
        else:
            print(f"failed ({status})  {label}: {payload}")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_BASE_URL)
