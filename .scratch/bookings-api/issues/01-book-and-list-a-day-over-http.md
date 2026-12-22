# 01: Book and list a day over HTTP

**What to build:** a standalone bookings backend. A caller can create a booking and then list all bookings of a chosen day, over HTTP, with the data kept in SQLite. Invalid input is rejected with clear messages, a browser dev server can call it, and a newcomer can set it up and run it from the README. This is the whole backend as one demoable slice.

**Spec:** `.scratch/bookings-api/spec.md` (the contract, decisions and testing seams are defined there).

**Blocked by:** None (can start immediately)

**Status:** ready-for-agent

- [ ] Tests are written first, through the HTTP seam only (FastAPI test client against a real app and a temporary database file, never the real data file), and every criterion below is covered by a test unless marked "manual".
- [ ] Creating a booking with a date, time and title returns 201 and the booking, including a server-generated integer id. Ids are unique.
- [ ] Listing with a required `date` returns only that day's bookings as a JSON list, sorted by time and then id. A booking on another day never appears. A day with no bookings returns an empty list.
- [ ] Invalid requests return 422 with a descriptive message: missing field, a date that is not a real calendar date, a time that is not a valid 24-hour "HH:MM", an empty title, a title over 200 characters, and a missing or invalid `date` on listing.
- [ ] Past dates are accepted. Two bookings at the same date and time are both accepted.
- [ ] The table is created automatically on a fresh database.
- [ ] The database path comes from `BOOKINGS_DB` and defaults to a git-ignored data folder. A test proves the tests never touch the default file.
- [ ] CORS allows only the origins in `CORS_ORIGINS`, defaulting to `http://localhost:5173`. An allowed origin receives CORS headers and a disallowed one does not.
- [ ] The server runs with uvicorn on `127.0.0.1` port 8000. Manual: `curl` a create and a list against the running server and see the booking returned.
- [ ] The project has its own folder, virtual environment instructions and requirements file (FastAPI, uvicorn, pytest and the test client's dependency). It installs on Python 3.12 on an Intel Mac, and the full test suite passes.
- [ ] The README covers setup, the run command, both operations with example requests and responses, the settings (`BOOKINGS_DB`, `CORS_ORIGINS`), and the rule that only the backend touches the database.
- [ ] Nothing outside the spec is added: no edit, delete, get-by-id, health check, authentication, timezones or durations.
