# 01: Book and list a day over HTTP

**What to build:** a standalone bookings backend. A caller can create a booking and then list all bookings of a chosen day, over HTTP, with the data kept in SQLite. Invalid input is rejected with clear messages, a browser dev server can call it, and a newcomer can set it up and run it from the README. This is the whole backend as one demoable slice.

**Spec:** `.scratch/bookings-api/spec.md` (the contract, decisions and testing seams are defined there).

**Blocked by:** None (can start immediately)

**Status:** resolved

- [x] Tests are written first, through the HTTP seam only (FastAPI test client against a real app and a temporary database file, never the real data file), and every criterion below is covered by a test unless marked "manual".
- [x] Creating a booking with a date, time and title returns 201 and the booking, including a server-generated integer id. Ids are unique.
- [x] Listing with a required `date` returns only that day's bookings as a JSON list, sorted by time and then id. A booking on another day never appears. A day with no bookings returns an empty list.
- [x] Invalid requests return 422 with a descriptive message: missing field, a date that is not a real calendar date, a time that is not a valid 24-hour "HH:MM", an empty title, a title over 200 characters, and a missing or invalid `date` on listing.
- [x] Past dates are accepted. Two bookings at the same date and time are both accepted.
- [x] The table is created automatically on a fresh database.
- [x] The database path comes from `BOOKINGS_DB` and defaults to a git-ignored data folder. A test proves the tests never touch the default file.
- [x] CORS allows only the origins in `CORS_ORIGINS`, defaulting to `http://localhost:5173`. An allowed origin receives CORS headers and a disallowed one does not.
- [x] The server runs with uvicorn on `127.0.0.1` port 8000. Manual: `curl` a create and a list against the running server and see the booking returned.
- [x] The project has its own folder, virtual environment instructions and requirements file (FastAPI, uvicorn, pytest and the test client's dependency). It installs on Python 3.12 on an Intel Mac, and the full test suite passes.
- [x] The README covers setup, the run command, both operations with example requests and responses, the settings (`BOOKINGS_DB`, `CORS_ORIGINS`), and the rule that only the backend touches the database.
- [x] Nothing outside the spec is added: no edit, delete, get-by-id, health check, authentication, timezones or durations.

## Comments

Implemented test-first at the HTTP seam in `bookings-api/`.

- Tests: 35 passed, also after a fresh install from `requirements-dev.txt` on Python 3.12, Intel Mac.
- Manual: `curl` create, list and an invalid time against uvicorn on 127.0.0.1:8000 (scratch database) returned 201, 200 and 422.
- Review (standards and spec): fixed non-ASCII digits accepted in `time`, a 500 on a broken Unicode character in `title`, invisible titles accepted, unclosed SQLite connections, and two missing database-path tests.
- Left as is: unknown extra fields are ignored (the spec is silent), and titles are trimmed before the length check (documented in the README).
- Test client dependency is `httpx2`, because Starlette deprecates `httpx` there.
