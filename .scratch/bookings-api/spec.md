# Bookings backend and voice-app integration

**Status:** ready-for-agent

## Problem Statement

I keep my appointments by saying them to a voice app, which today appends a line to a markdown file. A file can't be queried by day, can't be shared with a web page, and has no validation: a mis-heard day or time is written as-is. I want a proper place to store bookings that a web UI can read ("what's on Thursday?") and that my voice app, and later other AI clients, can write to and read from safely.

## Solution

A small backend server owns all bookings. It stores them in SQLite and exposes two operations over HTTP: create a booking, and list the bookings of one day. It validates everything it receives, because its callers include an AI model whose output cannot be trusted. The voice app becomes a client of this backend: booking by voice creates a booking through the API, and asking "what's on Friday?" reads that day's bookings through the API. A web UI can later call the same two operations from a browser.

## User Stories

1. As a person using the voice app, I want to say "book 3pm next Friday for a dentist visit" and have it saved as a real booking, so that it's stored somewhere I can query later.
2. As a person using the voice app, I want to ask "what's on Thursday?" and hear that day's bookings, so that I don't have to open anything.
3. As a person using the voice app, I want the app to tell me clearly when a booking couldn't be saved, so that I don't assume it worked.
4. As a person using the voice app, I want the app to keep working for ordinary questions when the backend is down, so that one failing service doesn't break everything.
5. As a web UI developer, I want to list all bookings of a selected day with one request, so that I can render a day view.
6. As a web UI developer, I want the list sorted by time of day, so that I can render it without sorting.
7. As a web UI developer, I want an empty list, not an error, for a day with no bookings, so that an empty day renders as empty.
8. As a web UI developer, I want every booking to carry a stable id, so that I can use it as a list key and refer to it later.
9. As a web UI developer, I want clear, field-level error messages when a request is invalid, so that I can show them to the user.
10. As a web UI developer, I want my dev server's origin to be allowed by the backend, so that the browser can call it without CORS errors.
11. As a web UI developer, I want other origins to be refused, so that arbitrary websites can't read my bookings from a browser.
12. As an AI client developer, I want dates and times to be concrete values ("2026-12-24", "12:00"), so that the backend never has to interpret "Thursday".
13. As an AI client developer, I want invalid model output rejected by the backend with a descriptive error, so that the model can correct itself and retry.
14. As a backend owner, I want the backend to be the only thing that touches the database, so that the data has one owner.
15. As a backend owner, I want the table created automatically on first start, so that setup is just "install and run".
16. As a backend owner, I want the database location configurable and git-ignored, so that real bookings never end up in version control.
17. As a backend owner, I want the server to listen only on my own machine by default, so that nothing on my network can reach unauthenticated data.
18. As a backend owner, I want the backend to need no model, no provider keys and no network access, so that it stays reliable when free model tiers are flaky.
19. As a backend owner, I want to run the backend's tests without a model or a microphone, so that they are fast and deterministic.
20. As a person using the voice app, I want a booking that overlaps an existing one to be refused, with the clashing booking named, so that I can pick another time.
20a. As a person using the voice app, I want to say how long a booking lasts, with 30 minutes assumed when I don't, so that a long activity blocks the time it really takes.
20b. As a person using the voice app, I want to book a whole day, so that a day of travel keeps other bookings out.
20c. As a person using the voice app, I want a booking that would run past midnight refused with a clear reason, so that I don't end up with a booking on two days.
20d. As a backend owner, I want a script that fills the database with fake bookings through the backend, so that I can try the list operation and a web UI with data.
21. As a voice-app owner, I want the backend's address to be configurable, so that I can move it later without code changes.
22. As a voice-app owner, I want booking and listing failures traced as errors in my tracing, so that I can see what went wrong in a turn.
23. As a future maintainer, I want the README to explain setup, running, the two operations with examples, and the configuration, so that I can start it cold.
24. As a future maintainer, I want the old file-based calendar kept only as a historical example, so that nothing writes to it anymore.

## Implementation Decisions

- **Two deliverables, in order.** First a standalone backend as its own project, then the voice-app integration. The voice app is a client of the backend; the backend never calls the voice app or any AI service.
- **Booking shape.** A booking has a server-generated integer `id`, a `date` ("YYYY-MM-DD"), a `time` ("HH:MM", 24-hour, the start), a `duration` in whole minutes and a `title` (1 to 200 characters). Dates and times are wall-clock values on the clock of the machine that records the booking: no timezone is stored or interpreted. Vocabulary follows `GLOSSARY.md` (Booking, Duration, Day).
- **Create operation.** `POST /bookings` takes `date`, `time`, `title` and an optional `duration` (whole minutes, default 30, at least 15). On success it returns status 201 and the created booking including its `id` and `duration`. A missing required field, a date that is not a real calendar date, a time that is not a valid 24-hour time, an empty or over-long title, a `duration` that is not a whole number or is under 15, or a booking whose start plus duration passes midnight of its own day returns status 422 with a descriptive message. A whole-day booking is `time` 00:00 with `duration` 1440; the backend has no separate concept for it, and the AI client turns "the whole day" into those values. Past dates are allowed.
- **Overlap rule.** A booking occupies its start up to, but not including, its end, so bookings may touch end to start. If a new booking overlaps any existing one on the same day, the response is status 409 with the clashing booking (its `id`, `time`, `duration` and `title`) in the body, and nothing is stored. There is no idempotency check: a retried request that succeeded the first time now returns 409 on the retry.
- **List operation.** `GET /bookings?date=YYYY-MM-DD`. The `date` parameter is required; a missing or invalid one returns 422. The response is a JSON list of that day's bookings, each with its `duration`, sorted by time and then by id, and an empty list when there are none.
- **Scope.** Only those two operations. No edit, delete, get-by-id, or health check.
- **Seed script.** `bookings-api/seed.py`, standard library only, creates about 10 fake bookings through the running backend over HTTP, on days relative to today and including one whole-day booking. A 409 is reported as "already there" and the script carries on; it deletes nothing. Dropping the database is a manual step: delete the file.
- **Existing data.** The current database file is throwaway and has no duration column. It is deleted by hand before the new backend runs; there is still no migration.
- **Stack.** Python 3.12 with FastAPI and uvicorn; the standard library `sqlite3` with no ORM; its own virtual environment and requirements file. It must install on an Intel Mac.
- **Storage.** One table. It is created on startup if missing. No migrations. The database file path comes from the `BOOKINGS_DB` setting and defaults to a git-ignored data folder.
- **Network.** The backend listens on `127.0.0.1` port 8000 and has no authentication in this version. CORS allows only the origins listed in the `CORS_ORIGINS` setting, which defaults to `http://localhost:5173`.
- **Date resolution.** Relative days ("Thursday", "next Friday") are resolved by the AI client before calling the backend, never by the backend.
- **Voice-app integration.** The calendar tool is renamed `add_booking` (the old name `add_calendar_event` is retired). It takes `date`, `time`, `title` and an optional `duration` in minutes, and calls the create operation instead of writing the markdown file. A 409 is returned to the model as text naming the clashing booking, and the app does not retry on its own. A new `list_bookings` tool takes a `date` and calls the list operation. Both return their result, or the error, to the model as text; a backend that is down, slow or returns an error must never crash the voice app. The backend's address comes from the `BOOKINGS_API_URL` setting in the voice app's environment file, defaulting to `http://127.0.0.1:8000`, and is documented in the example environment file. The tool descriptions tell the model to look up the current time first for relative days, to give `duration` in minutes, and that "all day" means 00:00 with 1440 minutes. HTTP calls use the standard library, so the voice app gains no new dependency. Failed tool calls continue to be marked as errors in the tracing.
- **The old calendar file.** The markdown calendar file stays in the repository as a historical example and is no longer written to.
- **Separate AI server.** Out of this spec. The voice app remains the AI client. The backend's contract is the only thing a future AI server will need.

## Testing Decisions

- **What makes a good test here:** it checks external behavior only: what a caller sends and what comes back. It does not reach into the database code or helper functions, so those can change without breaking tests.
- **Backend seam: the HTTP API.** Tests call the create and list operations through FastAPI's test client against a real app with a temporary database file, never the real data file. They cover: create then fetch; sorting by time then id; an empty day; a booking on another day not appearing; every validation failure; overlap refused with 409 and the clashing booking, back-to-back accepted, a booking inside another refused, a 1-minute overlap refused; duration default, minimum and the midnight rule, including a 00:00 booking of 1440 minutes accepted and a 13:00 booking of 1440 refused; unique ids; the CORS allow-list (an allowed origin gets headers, a disallowed one does not); and the table being created on a fresh database.
- **Voice-app seam: the existing tool runner** (`run_tool(name, arguments)`). Tests call it with `add_calendar_event` and `list_bookings` against a small stand-in HTTP server, covering success, backend unreachable, a 422 response, a 409 clash, and a timeout. Each failure returns error text and does not raise.
- **End-to-end check.** Because a stand-in server can drift from the real backend, the voice-app ticket also requires one documented manual check against the real backend: book something by voice, see it returned by the list operation, and ask for it by voice.
- **Prior art:** the repository has no automated tests yet, so these set the convention. The tool runner already returns errors as text, which the new tests rely on.

## Out of Scope

- Editing, deleting, or fetching a single booking.
- Authentication and anything beyond a localhost-only server.
- Timezones (bookings are zone-blind wall-clock values; per-calendar timezones are future work), bookings that cross midnight, and recurring events.
- Users, boards or calendars, and a per-user or per-board overlap rule: the overlap rule is global for now.
- Idempotency keys or duplicate prevention for retried requests.
- Database migrations.
- A separate AI server, and the web UI itself.
- Any change to the speech, model or router code in the voice app.

## Further Notes

- A retried model call whose first attempt succeeded now gets a 409 naming the booking it already created, which the model can read as success. The overlap rule is what prevents duplicates.
- Because times carry no zone, a booking made in one timezone and listed from another reads at the same wall-clock time. This is accepted for now.
- Future: when a whole-day request clashes with existing bookings, the model should tell the user what is already on that day. The 409 body already carries the data; the missing piece is the voice app's wording.
- The model in use sometimes sends malformed tool arguments, such as an empty-key object or a sentence instead of an expression. The backend's strict validation, and the tool returning error text to the model, are what let the model correct itself.
- The voice app lives on its own branch with a pull request that is not yet open. The integration work builds on that branch.
