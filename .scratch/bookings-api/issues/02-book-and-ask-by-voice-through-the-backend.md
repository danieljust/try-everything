# 02: Book and ask by voice through the backend

**What to build:** the voice app stores and reads bookings through the backend instead of the markdown calendar. Saying "book 3pm next Friday for a dentist visit" creates a real booking, and asking "what's on Friday?" reads that day's bookings aloud. When the backend is down or returns an error, the app tells the user instead of crashing.

**Spec:** `.scratch/bookings-api/spec.md` (the contract, decisions and testing seams are defined there).

**Blocked by:** 01: Book and list a day over HTTP (a running backend is needed to test against). This work also builds on the voice app's branch, whose pull request is not yet open.

**Status:** ready-for-human

- [x] Tests are written first, at the existing tool-runner seam (`run_tool` with a tool name and the model's JSON arguments), against a small stand-in HTTP server. They need no microphone, model or router.
- [x] `add_calendar_event` takes `date` ("YYYY-MM-DD") and `time` ("HH:MM") instead of `day`, calls the backend's create operation, and returns the created booking to the model as text. It no longer writes the markdown calendar file.
- [x] A new `list_bookings` tool takes a `date`, calls the backend's list operation, and returns that day's bookings (or a clear "none") as text.
- [x] Both tool descriptions tell the model to look up the current time first for relative days, and to send concrete dates.
- [x] The backend address comes from `BOOKINGS_API_URL` in the voice app's environment file, defaulting to `http://127.0.0.1:8000`, and the example environment file documents it.
- [x] Backend unreachable, a 422 response and a timeout each return error text from the tool and never raise or crash the app. Each has a test.
- [x] Failed booking or listing calls are still marked as errors in the Langfuse tracing, and successful ones as normal tool observations.
- [x] HTTP calls use the standard library, so no new dependency is added.
- [x] The README's tools section is updated for both tools and the new setting. The markdown calendar file stays in the repo as a historical example.
- [ ] Manual end-to-end check against the real backend, documented in the ticket's comments: book something by voice, see it returned by the backend's list operation, then ask for it by voice and hear it.
- [x] Nothing outside the spec is changed: no speech, model or router code.

## Comments

Implemented test-first at the `run_tool` seam. 20 tests pass.

**End-to-end against the real backend and router, with typed text (2026-12-21):**
- "Book 3pm next Friday for a dentist visit" called `add_calendar_event` with 2026-12-25 15:00; the list operation returned it.
- "What's on next Friday?" called `list_bookings` and answered with the dentist visit.
- With the backend stopped, the tool returned "Error: can't reach the bookings service", the model said it couldn't retrieve the schedule, and Langfuse showed that tool call as ERROR.

**Still to do by a human:** the same check by voice (microphone in, spoken answer out). That is the one unticked criterion.

**Review (standards and spec), fixed:** a timed-out or 5xx booking is now reported as possibly saved; a non-list reply is no longer read as an empty day; a cut-off error reply no longer escapes; an empty `BOOKINGS_API_URL` means the default; server failures are no longer worded as rejected requests.
