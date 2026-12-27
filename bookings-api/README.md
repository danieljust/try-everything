# bookings-api

A small REST server that stores bookings in SQLite. It creates a booking, changes it, cancels it, and lists the bookings of a range of days. Each booking is for one or more Members and may use Things. A web UI or an AI client (such as the voice app in `../voice-try`) calls it over HTTP. Each Member signs in with a PIN, and every booking records who made it. Members are told, in notices, when someone else books, changes, cancels or leaves a booking that includes them.

Only this server touches the database. Clients go through the API. The bookings themselves need no model, no provider keys and no internet. Typed commands (below) are the one part that calls a model, through a local router, and they are optional.

## Setup

Python 3.12. From this folder:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

`requirements.txt` has what the server needs: FastAPI, uvicorn, and for typed commands Presidio with its spaCy English model, Langfuse and python-dotenv. The model is installed from its GitHub release by its exact URL, so the first install needs the internet. `requirements-dev.txt` adds the test tools, including Playwright for the browser tests (it uses the installed Google Chrome and never needs `playwright install`).

To set typed commands up, copy `.env.example` to `.env` in this folder and fill in the values you need (see Typed commands). `.env` is git-ignored.

## Run

```bash
.venv/bin/uvicorn main:create_app --factory --host 127.0.0.1 --port 8000
```

**Upgrading from the version without durations:** delete `data/bookings.db` by hand before the first start. The old table has no `duration` column, and with the old file every request returns `500`. There is no migration, so existing bookings are lost. A new file is created on start.

**Upgrading from the version without members and things:** delete `data/bookings.db` by hand as well. Bookings made before members existed have no members, so they cannot clash with anything.

**Upgrading from the version without sign-in:** delete `data/bookings.db` by hand as well. The new tables hold PINs and sessions, and bookings now record who made them. There is no migration, so existing bookings are lost. A new file is created on start.

**Upgrading from the version without changes and notices:** nothing to do. The `notices` table is created on start, and existing bookings stay as they are.

**Upgrading from the version without the admin panel:** delete `data/bookings.db` by hand as well. Members and Things get a `removed` flag, names are unique only among those not removed, and there is a table for admin sessions. There is no migration, so existing bookings are lost. A new file is created on start.

It listens on `127.0.0.1:8000`, so only this machine can reach it. Interactive API docs are at http://127.0.0.1:8000/docs.

**Local development only:** the start Members, `Alice` and `Bob`, have the PIN `1234` until a PIN is set for them. That default is for local development and must not be used anywhere else.

## Test

```bash
.venv/bin/pytest
```

The tests run in six processes at once (`pytest.ini`); add `-n 0` to run them one at a time. While working, you can run only the tests your changes can affect:

```bash
.venv/bin/python test_changed.py
```

It picks test files from the files changed since the last commit, and runs everything for a file it has no rule for, such as `main.py`. Run the whole suite before committing.

Tests go through the HTTP API with a temporary database. They never touch `data/bookings.db`.

`tests/test_admin_browser.py` starts the server on a free port with a temporary database, and drives the Google Chrome installed on this Mac (`chromium.launch(channel="chrome")`) through the admin panel. It is skipped, with the reason shown, if Chrome is not at `/Applications/Google Chrome.app`. It needs no browser download, so do not run `playwright install`.

`tests/test_week_browser.py` does the same for the week view, at desktop width and at 390px. It clicks every button and control, fixes the browser's clock to a known week, and fails on any console or page error that is not an expected refusal. `tests/test_week_view.py` checks what the server sends for `/` and the rules the page's files follow.

`tests/test_voice_browser.py` clicks Talk, Send now, Skip reply, End voice mode and Mute replies in Chrome, at desktop and at 390px, against a stand-in speech model and a stand-in router. Chrome's fake microphone does not answer headless, so the microphone there is a tone from the page's own audio graph, which MediaRecorder encodes as it would a microphone. `speechSynthesis` is replaced by a stub that records what would be read aloud, and with which voice. The test covers the refusals (no https, refused or missing microphone, no recorder, empty and unreadable recordings), sign-out releasing the microphone, and refusals and failures being read out, a noisy room, and replies that are not read aloud without a local voice.

`tests/test_speech.py` and `tests/test_transcribe.py` test the recording path: decoding, the length and size limits, one model load for all callers, that nothing is written to disk or logged, and that a recording is never sent to the router. One test transcribes words spoken by macOS `say` with the real base.en model from the cache; it is skipped when the model is not there.

`tests/test_lan.py` checks that a phone reaches the week view and sign-in, that the admin panel answers only to the laptop while the password is the default (forwarded headers do not count), and that only `ca.crt` is ever served from `tls/`. `tests/test_tls_script.py` runs `make_certificate.sh` in a temporary folder and checks the chain with the system openssl, the names, the lifetime and the file modes.

`tests/test_commands.py` tests typed commands at the router seam: a stand-in router records every request, and a fake Langfuse records every trace. The privacy test runs real Presidio and a real HTTP stand-in router, and asserts that no Member name is in anything sent. `tests/test_commands_browser.py` clicks every command control in Chrome against a stand-in router. The test environment never reaches a real router or Langfuse, even when this machine has their keys: `tests/conftest.py` points the router at a closed port, removes the Langfuse keys, and reads no `.env` file.

## API

Every route below except `POST /login` needs a sign-in. Without one the answer is `401`.

### Sign in

```bash
# Run these from this folder. The cookie jar .cookies.txt is git-ignored.
curl -s -c .cookies.txt -X POST http://127.0.0.1:8000/login \
  -H "Content-Type: application/json" \
  -d '{"member": "Alice", "pin": "1234"}'
```

Returns `200` with the Member and a token, and sets the same token as a session cookie:

```json
{"member": "Alice", "token": "b7Qz..."}
```

A `PIN` is 4 to 8 digits. A wrong member and a wrong PIN both return `401` with the same message. After 5 wrong PINs for one Member within 5 minutes, that Member gets `429` for 5 minutes, even with the right PIN. Tries that are being checked at the same moment count toward the 5, so parallel guesses cannot get past the limit. A right PIN clears the count, but never ends a lock that is already set. Member names are matched regardless of case, so `aLiCe` shares `Alice`'s count. The locks are kept in memory, so a restart clears them.

Later requests send the cookie jar, as the examples below do (`-b .cookies.txt`). Or send the token from the reply as a Bearer header, by copying it into `TOKEN` first:

```bash
curl -s -b .cookies.txt "http://127.0.0.1:8000/me"
# or, with the token copied from the sign-in reply:
TOKEN=b7Qz...
curl -s -H "Authorization: Bearer $TOKEN" "http://127.0.0.1:8000/me"
```

- `GET /me` returns `{"member": "Alice"}` for the signed-in Member.
- `POST /logout` ends that session and returns `204`. It works without a sign-in too.

A session lasts until `POST /logout`. Tokens are random, and the database holds only their hashes, so a session survives a restart of the server. PINs are stored as salted `scrypt` hashes. Only the hashes are kept.

### `POST /bookings`

The signed-in Member makes the booking, and it is recorded as `made_by`. That Member may book for anyone, and does not need to be in the booking.

```bash
curl -s -b .cookies.txt -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan", "duration": 90, "members": ["Alice", "Bob"], "things": ["car"]}'
```

Returns `201`:

```json
{"id": 1, "date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan", "duration": 90, "members": ["Alice", "Bob"], "things": ["car"], "made_by": "Alice"}
```

| Field | Rule |
|---|---|
| `date` | A real calendar date as `YYYY-MM-DD`. Past dates are fine. |
| `time` | 24-hour `HH:MM` with two digits, for example `09:30`. |
| `title` | 1 to 200 characters after trimming spaces, with some visible text. |
| `duration` | Optional. Whole minutes, at least `15`. Defaults to `30`. |
| `members` | Required. A non-empty list of Member names. |
| `things` | Optional. A list of Thing names. Defaults to `[]`. |

`id` is chosen by the server. Anything invalid, including a member or thing that is not on the list, returns `422`. Its `detail` lists each problem with a `loc` that names the field, for example `["body", "duration"]`. The midnight rule is about the booking as a whole, so its `loc` is `["body"]`.

### Members and things

A Member is a person in the family, and a Thing is something shared, such as the car. Both are looked up by name. The names match regardless of case, and each booking returns them as stored: `"bob"` is saved as `Bob`. A name repeated in one list counts once.

The start lists are Members `Alice` and `Bob`, and Things `car` and `PS5`. They are kept in the database. A table is filled with its start names only while it is empty, so a name removed or renamed by hand stays so after a restart. A name that is not on the list returns `422`, and nothing is stored. A booking needs at least one Member; a Thing cannot be booked alone, so `members` is required even when `things` is given.

`GET /members` and `GET /things` list the names, sorted, for a signed-in Member, so a web UI can offer them:

```bash
curl -s -b .cookies.txt "http://127.0.0.1:8000/members"
curl -s -b .cookies.txt "http://127.0.0.1:8000/things"
```

Each returns a JSON list of names, for example `["Alice", "Bob"]` and `["car", "PS5"]`.

### Durations

A booking lasts `duration` minutes from its `time`. Omit `duration` for 30 minutes. A value that is not a whole number (such as `30.5`, `"60"` or `true`), or is under 15, returns `422`.

A booking must end by midnight of its own day. Bookings never cross midnight:

```bash
curl -s -b .cookies.txt -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-24", "time": "13:00", "title": "Late dinner", "duration": 1440, "members": ["Alice"]}'
```

Returns `422`:

```json
{"detail": [{"type": "value_error", "loc": ["body"], "msg": "Value error, a booking must end by midnight of its own day; shorten it or start it earlier"}]}
```

A whole-day booking is `time` `00:00` with `duration` `1440`, which is accepted:

```bash
curl -s -b .cookies.txt -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-31", "time": "00:00", "title": "Trip to Lisbon", "duration": 1440, "members": ["Alice", "Bob"]}'
```

Returns `201`:

```json
{"id": 2, "date": "2026-12-31", "time": "00:00", "title": "Trip to Lisbon", "duration": 1440, "members": ["Alice", "Bob"], "things": [], "made_by": "Alice"}
```

### Overlaps

Bookings on the same day clash only when they overlap in time and share a Member or a Thing. A booking occupies its start up to, but not including, its end, so one may start exactly when another ends. Different Members can be busy at the same time, but a Thing cannot be in two overlapping bookings. A booking that clashes returns `409` and nothing is stored. The body names the clashing booking, and `busy` lists the shared Members and Things. Using the lunch booking from above (`12:00`, 90 minutes, Alice and Bob, the car), Alice booking a coffee at `12:30`:

```bash
curl -s -b .cookies.txt -X POST http://127.0.0.1:8000/bookings \
  -H "Content-Type: application/json" \
  -d '{"date": "2026-12-24", "time": "12:30", "title": "Coffee", "members": ["Alice"]}'
```

Returns `409`:

```json
{"detail": "A member or thing you asked for is busy in an overlapping booking.", "clashing_booking": {"id": 1, "time": "12:00", "duration": 90, "title": "Lunch with Stefan", "members": ["Alice", "Bob"], "things": ["car"], "made_by": "Alice"}, "busy": ["Alice"]}
```

Overlaps are checked on the same day only.

### `GET /bookings?dayFrom=YYYY-MM-DD&dayTo=YYYY-MM-DD`

```bash
curl -s -b .cookies.txt "http://127.0.0.1:8000/bookings?dayFrom=2026-12-24&dayTo=2026-12-24"
```

Returns `200` and a JSON list of the bookings from `dayFrom` to `dayTo`, both days included, each with its `date`, `duration`, `members`, `things` and `made_by`, sorted by date and then time. For one day, give the same date twice. A range with no bookings returns `[]`. A missing or invalid date, or a `dayTo` before `dayFrom`, returns `422`, and no sign-in returns `401`.

Dates and times are plain local values: no timezone. Callers turn "next Friday" into a real date before calling.

### `PATCH /bookings/{id}`

Send any of `date`, `time`, `duration`, `title`, `members` and `things`. Fields left out keep their values. The booking as it would be after the change follows the same rules as a new one: the field rules, the midnight rule, at least one Member, and the overlap rule. The booking's own current time never clashes with its new time. A clash returns the same `409` as a create, and nothing changes. A value that breaks a rule returns `422`, and nothing changes. A change that sets a field to `null` is a `422`.

Only a Member of the booking, or the Member who made it, may change it. Anyone else gets `403`. An unknown `id` returns `404`, and no sign-in returns `401`. A field that is not one of the six above, such as `made_by`, returns `422`, and so does an `id` that is below `1` or above `9223372036854775807`. `made_by` never changes. The response is the booking, as the `POST` returns it.

```bash
curl -s -b .cookies.txt -X PATCH http://127.0.0.1:8000/bookings/1 \
  -H "Content-Type: application/json" \
  -d '{"time": "13:00", "duration": 60}'
```

Returns `200`:

```json
{"id": 1, "date": "2026-12-24", "time": "13:00", "title": "Lunch with Stefan", "duration": 60, "members": ["Alice", "Bob"], "things": ["car"], "made_by": "Alice"}
```

### `DELETE /bookings/{id}`

Cancels the booking for everyone. Same permissions and errors as `PATCH`. Returns `204` with no body. Cancelling it again returns `404`. The walkthrough at the end of this section cancels a booking.

### `POST /bookings/{id}/drop-out`

The signed-in Member leaves the booking, and it stays for the other Members. If the last Member leaves, the booking is cancelled. Returns `204` with no body. Only a Member of the booking may drop out: anyone else gets `403`, including the Member who made it if they are not in it. Once a Member has dropped out, they can no longer change the booking, unless they made it: the maker can always change it.

```bash
curl -s -b .cookies.txt -X POST http://127.0.0.1:8000/bookings/2/drop-out
```

### Notices: `GET /notices` and `POST /notices/read`

When a booking is made, changed, cancelled or left, each Member it affects gets a notice, except the Member who acted. A change affects the Members it had before it and the Members it has after it. The Member who made the booking is also told of a change, a cancellation or a drop-out, even when they are not in it. A Member who was removed is told so, and one who was added is told that too. A change that moves the booking names its old date and time. A change that changes nothing, and a request that is refused, creates no notice. A notice names who did what, the title, the date and the time.

`GET /notices` lists the signed-in Member's notices, newest first, as `{id, text, created_at, read}`:

```bash
curl -s -b .cookies.txt "http://127.0.0.1:8000/notices"
```

`POST /notices/read` marks your own notices as read, given their `ids`. Ids that are not yours are ignored. It returns `204`.

```bash
curl -s -o /dev/null -w "%{http_code}\n" -b .cookies.txt -X POST http://127.0.0.1:8000/notices/read \
  -H "Content-Type: application/json" \
  -d '{"ids": [1, 2]}'
```

### Trying the changes in order

These run after the lunch (`id` 1) and the Lisbon trip (`id` 2) above, in this order, from a fresh database. Bob signs in with a token so that the cookie jar stays Alice's. Alice changes the lunch, and Bob is told of it:

```bash
curl -s -b .cookies.txt -X PATCH http://127.0.0.1:8000/bookings/1 \
  -H "Content-Type: application/json" -d '{"time": "13:00", "duration": 60}'
```

Returns the lunch at `13:00` for 60 minutes. Then Bob signs in and reads his notices:

```bash
BOB_TOKEN=$(curl -s -X POST http://127.0.0.1:8000/login -H "Content-Type: application/json" \
  -d '{"member": "Bob", "pin": "1234"}' | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])')
curl -s -H "Authorization: Bearer $BOB_TOKEN" "http://127.0.0.1:8000/notices"
```

```json
[{"id": 3, "text": "Alice moved 'Lunch with Stefan' on 2026-12-24 at 13:00 from 2026-12-24 at 12:00.", "created_at": "2026-12-24T03:28:11+00:00", "read": false},
 {"id": 2, "text": "Alice booked 'Trip to Lisbon' on 2026-12-31 at 00:00.", "created_at": "2026-12-24T03:28:11+00:00", "read": false},
 {"id": 1, "text": "Alice booked 'Lunch with Stefan' on 2026-12-24 at 12:00.", "created_at": "2026-12-24T03:28:11+00:00", "read": false}]
```

The `created_at` values are the server's clock in UTC. Bob marks the changed lunch (`id` 3) as read, then drops out of the Lisbon trip. Each returns `204`:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://127.0.0.1:8000/notices/read \
  -H "Authorization: Bearer $BOB_TOKEN" -H "Content-Type: application/json" -d '{"ids": [3]}'
curl -s -o /dev/null -w "%{http_code}\n" -X POST http://127.0.0.1:8000/bookings/2/drop-out \
  -H "Authorization: Bearer $BOB_TOKEN"
```

Bob is no longer in the Lisbon trip, so he cannot cancel it: he gets `403`. Alice made it, so she can, and she gets `204`. The day is then empty:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X DELETE http://127.0.0.1:8000/bookings/2 -H "Authorization: Bearer $BOB_TOKEN"
curl -s -o /dev/null -w "%{http_code}\n" -b .cookies.txt -X DELETE http://127.0.0.1:8000/bookings/2
curl -s -b .cookies.txt "http://127.0.0.1:8000/bookings?dayFrom=2026-12-31&dayTo=2026-12-31"
```

The three lines print `403`, `204` and `[]`. Alice, as maker, was told when Bob dropped out. Bob, who had left, was not told that she cancelled:

```bash
curl -s -b .cookies.txt "http://127.0.0.1:8000/notices"
```

```json
[{"id": 4, "text": "Bob dropped out of 'Trip to Lisbon' on 2026-12-31 at 00:00.", "created_at": "2026-12-24T03:28:11+00:00", "read": false}]
```

Finally, the lists for the web UI:

```bash
curl -s -b .cookies.txt "http://127.0.0.1:8000/members"
curl -s -b .cookies.txt "http://127.0.0.1:8000/things"
```

Return `["Alice", "Bob"]` and `["car", "PS5"]`.

## Admin panel

**Local development only.** The default username and password are `admin` and `admin`. Anyone who can reach the server and knows them can use the panel, so set `ADMIN_USER` and `ADMIN_PASSWORD` to other values before any other use.

Open http://127.0.0.1:8000/admin and sign in. The page is plain HTML with its own script and style from `static/`, with no build step and no outside files. It lists Members and Things, and it can:

- add a Member or a Thing;
- rename a Member or a Thing;
- set a Member's PIN (4 to 8 digits). This ends that Member's sessions and clears any lock on them;
- remove a Member or a Thing.

Names are unique in any case, in any alphabet, so `alice` cannot be added while `Alice` is listed (`409`).

**Keep other settings in step.** After renaming a Member or changing their PIN, update the settings that name them: `BOOKINGS_MEMBER` and `BOOKINGS_PIN` in the voice app's `.env` (`../voice-try`), and the `--member` and `--pin` flags of `seed.py`. The backend does not know those settings, so they are not changed for you.

A Member or Thing that is in a Booking today or later cannot be removed, and neither can a Member who made one. That is refused with `409` and a message naming the item. "Today" is the server's local date. Removing is a mark, not a delete: past Bookings still show the name, but the removed Member cannot sign in or be booked, and the name is free to add again.

The admin sign-in uses its own cookie, `bookings_admin_session`, which is HttpOnly and SameSite=Strict. The session is stored only as a hash, and it is valid only for the admin username and password it was made with: change `ADMIN_USER` or `ADMIN_PASSWORD` and every admin session ends. An empty `ADMIN_USER` or `ADMIN_PASSWORD` means the default. A Member's session opens none of the admin panel, and an admin session opens none of the Member routes. The admin password gets the same lock as a PIN: 5 wrong tries within 5 minutes block it for 5 minutes, even for the right password.

The panel's API is under `/admin/api`, with `POST /admin/login`, `POST /admin/logout` and the Member and Thing routes. The routes are listed in the interactive docs at http://127.0.0.1:8000/docs.

## Week view

The family's web page. With the server running, open http://127.0.0.1:8000/ in a browser on this machine. It is plain HTML, CSS and JavaScript from `static/`, with no build step and nothing from the internet.

- **Sign in** with your Member name and PIN (for local development, `Alice` or `Bob` with `1234`). The browser stays signed in after a reload, until you press **Sign out**. If your session ends, the sign-in form comes back with a message. If another tab signs in as someone else, this page switches to that Member when you come back to it.
- **The week** opens on the current Monday to Sunday, worked out from this computer's date, and is the first thing on the page. **Previous week**, **This week** and **Next week** move through the weeks. **This week** keeps following the calendar, so a page left open on the current week moves on by itself. Each day lists everyone's Bookings. Tick **Only mine** to show just the Bookings you are in. The page refreshes when you come back to it.
- **New booking** opens the form behind its button. It takes a date, a time, a duration in minutes (an empty box means 30), a title, the Members and the Things. Tick **Whole day** for a booking from 00:00 that lasts 1440 minutes (it shows as "All day"); untick it and the time and duration come back as they were. A clash is shown next to the form and names who or what is busy and in which Booking. A refused value, such as a duration under 15, is shown the same way.
- **Ask the agent** takes a typed command (see Typed commands). **Enter** or **Send** sends it (**Shift+Enter** starts a new line) and empties the box; the text comes back only if it could not be sent. It shows the reply, and for a create, move or cancel it shows what was understood with **Confirm** and **Cancel**. Nothing changes until Confirm.
- **Notices** are collapsed under their unread count. Open them to see the list (it scrolls), and **Mark as read** clears one.
- **Edit** opens a form under a Booking, with its own values. Only changed fields are sent. A Member or Thing that has since been removed from the family stays shown, disabled. If a change to the Members or Things would take a removed one off the Booking, the page says so and asks you to save again to confirm.
- **Cancel booking** asks first, and removes the Booking for everyone. **Drop out** leaves a Booking you are in, and the rest of its Members keep it. Edit and Cancel show for the Members of a Booking and the Member who made it. Drop out shows only for Members of it.
- Typed values in the New booking form and in an open edit form are kept when the week changes, when you press Only mine, or when the page refreshes. A button is switched off while its request is sent. A failed request (no connection, or the server refusing it) is shown in a message next to what you were doing, and the week stays as it was.

The server still listens on `127.0.0.1`, so only this machine can open the page. To use it from a phone on home Wi-Fi, see **Phones on home Wi-Fi** below.

- **Talk** (the microphone button) starts voice mode, which lasts until you tap **End voice mode**. While it records, live bars that move with your voice take the place of the box and **Send** (with reduced motion on, the bars stand still and light up instead), and a line says whether it is listening, working or replying. Nothing waits for **Send**: once you have been quiet for 2 seconds, when you tap **Send now**, or after 60 seconds, what you said is turned into text on the laptop and sent. Every reply is read out, refusals and failures too, and then it listens again; tap **Skip reply** to cut the reading short. When a proposal is waiting, say **yes** or **confirm** to make it, **no** or **cancel** to discard it, or say what to change ("make it 2 pm") to get a new proposal. Only those exact words confirm: silence, noise and unclear phrases change nothing. **Confirm** and **Cancel** still work. Voice mode also ends by itself after 30 seconds with nothing said, or after three recordings in a row that could not be turned into text, and a recording is thrown away if you end voice mode or the page is hidden or left. If there is no microphone, the browser has refused it, or the page is not https, the reply says so and nothing is sent.
- **Mute replies** turns off reading aloud. On a phone it appears in voice mode, and the bar holds one round button: the microphone, which becomes **Send** once something is typed. Replies in voice mode are read aloud with a voice on this device (a downloaded Enhanced or Premium one is used first), and shown either way. If the Kokoro files are on the laptop (`../voice-try/README.md`, about 354 MB) and `kokoro-onnx` is installed, the laptop speaks the replies instead, in a more natural voice; neither the text nor the sound is kept or leaves the home network, and the device voice stands in if it fails. With neither, replies are shown only, and the page says so. Typed commands are never read aloud.

## Typed commands

A Member types a command in plain English, in the week view's **Ask the agent** box or with `POST /commands`. The agent shows what it understood, and changes nothing until the Member confirms.

- **Look-ups** (what is on a day) are answered at once.
- **Create, move and cancel** come back as a proposal: the understood change, with an id. **Confirm** makes it and **Cancel** discards it. A proposal belongs to the Member who asked for it, works once, and expires after 5 minutes. A move shows each change as it was and as it will be (`members Alice -> Alice, Bob`). Moves add or remove Members and Things, and a move that changes nothing, ends after midnight, adds someone already in, removes someone not in, or leaves no Member is refused before a proposal is made. A proposal remembers the Booking as it was; if it has changed when Confirm is pressed, nothing is done. Confirming runs the same code as the booking routes, so permissions and clashes are checked again, and a refusal names who or what is busy.
- A create that names no Member books for the Member typing, who is also included when the command says 'with' someone. The model sees only a placeholder for that Member, never their name.
- A person who is not a Member ("lunch with Trevor") is a guest: the create keeps them out of the Members and names them in the title (**Lunch with Trevor**). It is booked for the Member typing unless other Members are named. They are not added to the Member list.
- Something that is not on the list of Things (a newspaper) does not stop a new Booking: it is left out of the Things and named in the title. A move that adds or removes an unlisted thing is still refused.\n- If several Bookings match, the agent asks which one, with their times.
- The model is shown only the masked command, and it answers with one tool call (create, move, cancel, list, or cannot help). The backend finds the Booking, checks it, and writes every reply. Booking data, listings and results are never sent to the model.
- A correction is `POST /commands` with `{"text": ..., "proposal": id}`. The model is sent the words that asked for the proposal, then the correction; no booking data. A new proposal replaces the old one, and anything else leaves it waiting.
- The routes are `POST /commands` with `{"text": ...}`, which answers with either `answer` or `proposal` (`id` and `understood`), then `POST /commands/{id}/confirm` and `POST /commands/{id}/cancel`. All need a signed-in Member.
- Each command makes one request to the router. A router that is down, a model answer that cannot be read, an unknown name (other than a guest or an unlisted thing in a new booking) or a command over 500 characters is refused with a clear message, and nothing changes.

**The router.** The model is reached through the FreeLLMAPI router that the voice app uses (`../voice-try/README.md`). Start FreeLLMAPI, then set `FREELLMAPI_API_KEY` to its unified key. `ROUTER_URL` defaults to `http://127.0.0.1:3001/v1/chat/completions` and `COMMAND_MODEL` to `auto:voice`, the same chain the voice app uses. The model also gets today's date and weekday, so it can work out "Friday".

**What is masked before anything leaves this machine.** Spans are found in the original text: Presidio (with its English spaCy model) finds person names, email addresses, credit card numbers, IBAN codes and IP addresses, and a phone pattern finds phone numbers in plain forms such as `+44 7700 900123` and `555-0134` (a calendar date is never one). Every name in the Member list, including removed Members, is matched by its letters alone, in any case and form (Weiß, WEISS), with separators, possessives, glued names (`AliceandBob`) and trailing letters (`Bobs`) all still matching; a part of a multi-word name (`Bob` in `Bob Smith`) counts as that Member. Overlapping spans become one, as wide as all of them, and each is replaced once, so the result does not depend on the order things are found. Over-masking is accepted; leaking a name is not. The placeholders are put back locally, in the arguments of the tool the model picked: a name goes back to the Member's name as stored, and a title keeps the words as the Member typed them. A placeholder that comes back without its brackets, or one this command did not make, is refused. If masking fails for any reason, nothing is sent and the Member is told so.

**What is not masked.** Booking titles are not masked, so a title such as "dentist" reaches the model and Langfuse. Dates, times and durations are not masked, and neither are Thing names such as the car or the PS5. Presidio is not perfect: in testing it missed a lower-case name in "lunch with mark and tom". A person name that is neither a Member nor found by Presidio can reach the model in the clear. Add a name to the Member list and it is masked from then on.

**Langfuse.** Set `LANGFUSE_PUBLIC_KEY` and `LANGFUSE_SECRET_KEY` (and `LANGFUSE_BASE_URL` for a self-hosted server) to trace. Each model call is traced with only the masked request and the masked reply. Restored text and exception messages are never traced. Without the keys nothing is traced.

**Settings.** The backend reads `bookings-api/.env` when it starts, if the file is there, and the real environment wins over it. `BOOKINGS_ENV_FILE` points it at another file. Proposals are kept in memory, so a restart drops them, and nothing is changed by a dropped proposal.

## Phones on home Wi-Fi

### Start or restart, once set up

From this folder. The router must be running for voice and typed commands (see [Typed commands](#typed-commands)).

```bash
./start_lan.sh
```

To restart, for example after the code changes, press Ctrl-C in the server's Terminal window and run it again. If you cannot find that window, this stops whatever is listening on port 8443 and starts the server:

```bash
kill $(lsof -ti tcp:8443 -sTCP:LISTEN) 2>/dev/null; sleep 2; ./start_lan.sh
```

Then reload the page on the phone. If `start_lan.sh` says the address is no longer on this computer (the Wi-Fi address changed), make a new certificate for the current one, then start:

```bash
./make_certificate.sh "$(ipconfig getifaddr en0)" "$(scutil --get LocalHostName).local" && ./start_lan.sh
```

The first time, follow the steps below.

Phones reach the server over https on the home Wi-Fi, with a certificate this laptop makes for itself. Browsers allow the microphone only on https pages, so Talk needs this set-up. Nothing goes to the internet: the certificate authority (CA) is made and kept on this laptop.

**Development values.** The start Members' PIN `1234` and the admin panel's `admin` / `admin` are for local development only. Anyone on the home Wi-Fi who knows them can sign in as those Members or open the admin panel. Set `ADMIN_USER` and `ADMIN_PASSWORD` before any other use.

**Set the PINs first.** While a Member's PIN is still `1234`, that Member can sign in only on this laptop, and their open sessions stop working on the Wi-Fi. A phone that tries is told to change the PIN in the admin panel. So before a phone is set up, start the normal server (see [Run](#run)), open http://127.0.0.1:8000/admin on the laptop, and give each Member a new PIN. Use that address: the server from `start_lan.sh` sees even this laptop as coming from the Wi-Fi.

**The API documentation** (`/docs`, `/redoc`, `/openapi.json`) is for this laptop only. The server answers only to the LAN address, its `.local` name, `localhost` and the loopback addresses; any other host name in the request is refused with `400`.

**The admin panel is for this laptop only while its password is the default.** `/admin` and `/admin/api` answer only to requests that come from this laptop itself, and say so to a phone (`403`). Forwarded headers are never trusted. Once `ADMIN_PASSWORD` is changed, the panel answers on the Wi-Fi too, behind its own sign-in.

**1. Find the laptop's address and name** (on the laptop, on the home Wi-Fi):

```bash
ipconfig getifaddr en0                 # the Wi-Fi address, e.g. 192.168.1.20
scutil --get LocalHostName             # the name, so the address is <name>.local
```

If `en0` prints nothing, use the Wi-Fi network's address from System Settings. Phones use the address, so give the laptop a fixed one in the router if it changes.

**2. Make the certificates** (once, and again when the address changes; the CA is kept, so phones keep trusting it):

```bash
cd bookings-api
./make_certificate.sh 192.168.1.20 bookings-laptop.local
```

This writes four files into the git-ignored `bookings-api/tls/` folder: `ca.key` and `server.key` (mode `0600`, never served), `ca.crt` and `server.crt`. The server certificate is for the address, `localhost` and the name, and lasts 397 days. It prints the CA's SHA-256 fingerprint; keep it to check the phone against.

The certificate authority (CA) is limited: it can sign only server certificates (`pathlen:0`), and only for `localhost`, `*.local` names and private IP addresses (127, 10, 172.16 to 172.31 and 192.168). The script accepts only a private address. It never changes the mode of a folder that already exists. It refuses to replace a CA: a `ca.key` without a `ca.crt`, or a `ca.crt` made before these limits, must be moved out of `tls/` by hand first, and then the phones need the new `ca.crt`.

**Keep `ca.key` private.** Anyone holding it can make a certificate that a phone which trusts this CA accepts for any name in those ranges. Keep it on this laptop, do not copy it, and never share the folder. Only `ca.crt` goes to a phone.

**3. Start the server on the Wi-Fi:**

```bash
./start_lan.sh                         # https://192.168.1.20:8443/ on the Wi-Fi, and here at the same address
```

The server listens on the certificate's address only, so it is not reachable on other addresses, and `https://localhost:8443/` is not served. The laptop uses the same address as the phones. `start_lan.sh` refuses to start if that address is no longer one of this computer's addresses (the Wi-Fi address changed): make a new certificate for the new address first. It reads no forwarded headers and is started with `--no-proxy-headers`. Stop it with Ctrl-C. The Terminal window must stay open while the family uses it.

**4a. iPhone (Safari)**

1. Open `https://192.168.1.20:8443/ca.crt`. Safari warns that the connection is not private, because the CA is not trusted yet. Choose **Show Details**, then **visit this website**, once, to download the CA. Tap **Allow** when asked to download the profile.
2. Settings, **General**, **VPN & Device Management**: open the downloaded profile **Family Bookings local CA** and tap **Install**. Enter the passcode.
3. Settings, **General**, **About**, **Certificate Trust Settings**: turn on full trust for **Family Bookings local CA**.
4. Open `https://192.168.1.20:8443/` in Safari. It opens without a warning. Sign in with a Member's PIN. The first tap of **Talk** asks for the microphone: allow it.

**4b. Android (Chrome)**

1. Open `https://192.168.1.20:8443/ca.crt`. Chrome shows a warning, because the CA is not trusted yet. Choose **Advanced**, then **Proceed**, once. The file `ca.crt` downloads.
2. Settings, **Security** (on some phones **Security & privacy**), **More security settings**, **Encryption & credentials**, **Install a certificate**, **CA certificate**. Choose **Install anyway** and pick `ca.crt` from Downloads. Menu names differ by Android version and maker.
3. Open `https://192.168.1.20:8443/`. It opens without a warning. Sign in. The first tap of **Talk** asks for the microphone: allow it.

**The fingerprint check is required.** Before you trust the CA on a phone, look at its SHA-256 fingerprint on the phone (iPhone: the profile's **Certificate** details; Android: the certificate's details in the install or security screen) and check that it matches the one `make_certificate.sh` printed. Do not trust the CA until it does. The first download happens over a connection the phone cannot check yet, so do it on the home Wi-Fi only.

**Remove the CA from a phone** when the family stops using the server, or if `ca.key` may have been exposed (then also make a new CA, after moving the old `tls/` folder away). iPhone: Settings, **General**, **VPN & Device Management**, open **Family Bookings local CA**, and tap **Remove Profile**. Android: Settings, **Security**, **More security settings**, **Encryption & credentials**, **Trusted credentials** (or **User credentials**), open **Family Bookings local CA**, and remove it. Menu names differ by Android version and maker.

**What Talk does with the voice.** The phone records the command and sends the recording to this laptop only. The laptop turns it into text with faster-whisper's `base.en` model, which is in the local Hugging Face cache and is not downloaded by the app. The recording is held in memory, is never written to disk or logged, and is not sent to any remote service. Recordings are limited to 5 MB and 60 seconds. The text then goes through the command flow, so the masking and the Confirm step are the same as for a typed command.

**Limits.** Speech is English only. Replies are read aloud only with a voice on the device that speaks them: a voice that sends the text to a remote service is never used. Every request body is limited to 5 MB, and the server transcribes at most two recordings at a time; a third waits for nothing and is refused at once. The certificate lasts 397 days; make a new one before it runs out.

## Seed script

`seed.py` fills a running server with about 10 fake bookings, on days relative to today, including one whole-day booking. It uses only the Python standard library and talks to the server over HTTP. It signs in first, as `Alice` with PIN `1234` unless `--member` and `--pin` say otherwise:

```bash
python3 seed.py                                  # the server at http://127.0.0.1:8000
python3 seed.py http://127.0.0.1:8001            # or another address
python3 seed.py --member Bob --pin 4321          # sign in as another Member
```

A wrong member or PIN stops the script before anything is booked.

A booking that already clashes with one is reported as `already there` and the script carries on. The script deletes nothing. To start again with an empty database, stop the server and delete the database file by hand.

## Settings

Set these as environment variables before starting the server.

| Variable | Default | Meaning |
|---|---|---|
| `BOOKINGS_DB` | `data/bookings.db` in this folder (git-ignored) | The SQLite file. The folder and the table are created on first start. |
| `CORS_ORIGINS` | `http://localhost:5173` | Comma-separated browser origins allowed to call the API, with credentials (the session cookie and the `Authorization` header). Others get no CORS headers. |
| `ADMIN_USER` | `admin` | The admin panel's username. Local development only: set your own before any other use. |
| `ADMIN_PASSWORD` | `admin` | The admin panel's password. Local development only: set your own before any other use. |
| `ROUTER_URL` | `http://127.0.0.1:3001/v1/chat/completions` | The model router that typed commands use. |
| `FREELLMAPI_API_KEY` | none | The router's unified key. Without it, typed commands report that the agent is not available. |
| `COMMAND_MODEL` | `auto:voice` | The router's model chain for typed commands. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY` | none | Both are needed to trace typed commands. Without them nothing is traced. |
| `LANGFUSE_BASE_URL` | `https://cloud.langfuse.com` | Where the traces go. |
| `BOOKINGS_ENV_FILE` | `.env` in this folder | The file read at start-up for the settings above. Environment variables win over it. |
| `BOOKINGS_TLS_FOLDER` | `tls/` in this folder | Where `make_certificate.sh` put the certificates. Only `ca.crt` is served, at `/ca.crt`. |

## Not included

Fetching one booking, a health check, timezones, bookings that cross midnight, overlap checks across days, calendars, and repeating bookings. Typed commands do not drop out of a Booking, and their titles are not masked. Members and Things are managed in the admin panel above, and PINs are set there too. A session has no expiry other than logout. Notices are read through the API only: no push, email or other messages.
