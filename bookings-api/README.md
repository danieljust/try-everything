# bookings-api

A small REST server that stores bookings in SQLite. It does two things: create a booking, and list the bookings of one day. A web UI or an AI client (such as the voice app in `../voice-try`) calls it over HTTP.

Only this server touches the database. Clients go through the API. The server needs no model, no provider keys and no internet.

## Setup

Python 3.12. From this folder:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

`requirements.txt` has only what the server needs (FastAPI, uvicorn). `requirements-dev.txt` adds the test tools.

## Run

```bash
.venv/bin/uvicorn main:create_app --factory --host 127.0.0.1 --port 8000
```

**Upgrading from the version without durations:** delete `data/bookings.db` by hand before the first start. The old table has no `duration` column, and with the old file every request returns `500`. There is no migration, so existing bookings are lost. A new file is created on start.

It listens on `127.0.0.1:8000`, so only this machine can reach it. There is no login in this version. Interactive API docs are at http://127.0.0.1:8000/docs.

## Test

```bash
.venv/bin/pytest
```

Tests go through the HTTP API with a temporary database. They never touch `data/bookings.db`.

## API

### `POST /bookings`

```bash
curl -s -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan", "duration": 90}'
```

Returns `201`:

```json
{"id": 1, "date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan", "duration": 90}
```

| Field | Rule |
|---|---|
| `date` | A real calendar date as `YYYY-MM-DD`. Past dates are fine. |
| `time` | 24-hour `HH:MM` with two digits, for example `09:30`. |
| `title` | 1 to 200 characters after trimming spaces, with some visible text. |
| `duration` | Optional. Whole minutes, at least `15`. Defaults to `30`. |

`id` is chosen by the server. Anything invalid returns `422`. Its `detail` lists each problem with a `loc` that names the field, for example `["body", "duration"]`. The midnight rule is about the booking as a whole, so its `loc` is `["body"]`.

### Durations

A booking lasts `duration` minutes from its `time`. Omit `duration` for 30 minutes. A value that is not a whole number (such as `30.5`, `"60"` or `true`), or is under 15, returns `422`.

A booking must end by midnight of its own day. Bookings never cross midnight:

```bash
curl -s -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-24", "time": "13:00", "title": "Late dinner", "duration": 1440}'
```

Returns `422`:

```json
{"detail": [{"type": "value_error", "loc": ["body"], "msg": "Value error, a booking must end by midnight of its own day; shorten it or start it earlier"}]}
```

A whole-day booking is `time` `00:00` with `duration` `1440`, which is accepted:

```bash
curl -s -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-31", "time": "00:00", "title": "Trip to Lisbon", "duration": 1440}'
```

Returns `201`:

```json
{"id": 2, "date": "2026-12-31", "time": "00:00", "title": "Trip to Lisbon", "duration": 1440}
```

### Overlaps

Two bookings on the same day may not overlap. A booking occupies its start up to, but not including, its end, so one may start exactly when another ends. A booking that overlaps an existing one returns `409` and nothing is stored. The body names the clashing booking. Using the lunch booking from above (`12:00`, 90 minutes):

```bash
curl -s -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-24", "time": "12:30", "title": "Coffee", "duration": 30}'
```

Returns `409`:

```json
{"detail": "This overlaps an existing booking.", "clashing_booking": {"id": 1, "time": "12:00", "duration": 90, "title": "Lunch with Stefan"}}
```

Overlaps are checked on the same day only, and the rule is global: there are no users or calendars yet.

### `GET /bookings?date=YYYY-MM-DD`

```bash
curl -s "http://127.0.0.1:8000/bookings?date=2026-12-24"
```

Returns `200` and a JSON list of that day's bookings, each with its `duration`, sorted by time. A day with no bookings returns `[]`. A missing or invalid `date` returns `422`.

Dates and times are plain local values: no timezone. Callers turn "next Friday" into a real date before calling.

## Seed script

`seed.py` fills a running server with about 10 fake bookings, on days relative to today, including one whole-day booking. It uses only the Python standard library and talks to the server over HTTP:

```bash
python3 seed.py                       # the server at http://127.0.0.1:8000
python3 seed.py http://127.0.0.1:8001 # or another address
```

A booking that already clashes with one is reported as `already there` and the script carries on. The script deletes nothing. To start again with an empty database, stop the server and delete the database file by hand.

## Settings

Set these as environment variables before starting the server.

| Variable | Default | Meaning |
|---|---|---|
| `BOOKINGS_DB` | `data/bookings.db` in this folder (git-ignored) | The SQLite file. The folder and the table are created on first start. |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated browser origins allowed to call the API. Others get no CORS headers. |

## Not included

Edit, delete, fetch one booking, a health check, authentication, timezones, bookings that cross midnight, and overlap checks across days, users or calendars.
