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
  -d '{"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan"}'
```

Returns `201`:

```json
{"id": 1, "date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan"}
```

| Field | Rule |
|---|---|
| `date` | A real calendar date as `YYYY-MM-DD`. Past dates are fine. |
| `time` | 24-hour `HH:MM` with two digits, for example `09:30`. |
| `title` | 1 to 200 characters after trimming spaces, with some visible text. |

`id` is chosen by the server. Two bookings at the same date and time are both kept. Anything invalid returns `422` with a message naming the field.

### `GET /bookings?date=YYYY-MM-DD`

```bash
curl -s "http://127.0.0.1:8000/bookings?date=2026-12-24"
```

Returns `200` and a JSON list of that day's bookings, sorted by time and then id. A day with no bookings returns `[]`. A missing or invalid `date` returns `422`.

Dates and times are plain local values: no timezone, no duration. Callers turn "next Friday" into a real date before calling.

## Settings

Set these as environment variables before starting the server.

| Variable | Default | Meaning |
|---|---|---|
| `BOOKINGS_DB` | `data/bookings.db` in this folder (git-ignored) | The SQLite file. The folder and the table are created on first start. |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated browser origins allowed to call the API. Others get no CORS headers. |

## Not included

Edit, delete, fetch one booking, a health check, authentication, timezones, durations and conflict checks.
