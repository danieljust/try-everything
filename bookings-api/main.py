"""Bookings backend: sign in with a PIN, create a booking, list a day's bookings."""

import contextlib
import datetime
import hashlib
import hmac
import math
import os
import secrets
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Callable, NamedTuple

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import AfterValidator, BaseModel, Field, StringConstraints, StrictInt, model_validator

DEFAULT_DB = Path(__file__).parent / "data" / "bookings.db"
DEFAULT_CORS_ORIGINS = "http://localhost:5173"  # a Vite dev server
DEFAULT_DURATION = 30  # minutes
MINUTES_PER_DAY = 24 * 60
START_MEMBERS = ["Alice", "Bob"]  # put in a table only while that table is empty, so later edits stay
START_THINGS = ["car", "PS5"]
DEFAULT_PIN = "1234"  # local development only: start Members get it while they have no PIN
SESSION_COOKIE = "bookings_session"
SESSION_MAX_AGE = 365 * 24 * 60 * 60  # seconds; the cookie outlasts a browser restart
PIN_FAILURES_ALLOWED = 5  # wrong PINs per Member within the window before a lock
PIN_WINDOW = 300  # seconds
PIN_LOCK = 300  # seconds
SCRYPT = {"n": 2**14, "r": 8, "p": 1, "dklen": 32}


def real_calendar_date(value: str) -> str:
    """The shape is checked by the pattern; this rejects dates like 2026-02-30."""
    datetime.date.fromisoformat(value)
    return value


Date = Annotated[
    str,
    Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$", description="YYYY-MM-DD", examples=["2026-12-24"]),
    AfterValidator(real_calendar_date),
]
Time = Annotated[
    str,
    Field(pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$", description="24-hour HH:MM", examples=["12:00"]),
]


def visible_text(value: str) -> str:
    """Reject broken characters (which cannot be stored) and titles with nothing to see."""
    categories = [unicodedata.category(char) for char in value]
    if "Cs" in categories:
        raise ValueError("contains a broken Unicode character")
    if all(category[0] in "CZ" for category in categories):  # only control, format or space
        raise ValueError("must contain visible text")
    return value


Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200),
    AfterValidator(visible_text),
]


Duration = Annotated[
    StrictInt,
    Field(ge=15, description="Whole minutes, at least 15", examples=[30]),
]


def minutes_of(time: str) -> int:
    """Minutes since midnight for a validated HH:MM."""
    hours, minutes = time.split(":")
    return int(hours) * 60 + int(minutes)


Name = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=50),
    AfterValidator(visible_text),
]

Pin = Annotated[str, Field(pattern=r"^[0-9]{4,8}$", description="4 to 8 digits")]


def hash_pin(pin: str, salt: bytes) -> str:
    return hashlib.scrypt(pin.encode(), salt=salt, **SCRYPT).hex()


def pin_matches(pin: str, salt_hex: str, digest_hex: str) -> bool:
    return hmac.compare_digest(hash_pin(pin, bytes.fromhex(salt_hex)), digest_hex)


def token_digest(token: str) -> str:
    """Tokens are random and long, so a plain SHA-256 is enough to keep them out of the database."""
    return hashlib.sha256(token.encode()).hexdigest()


# Spent on an unknown Member too, so a wrong name takes as long as a wrong PIN.
DUMMY_SALT = "00" * 16
DUMMY_DIGEST = hash_pin("0000", bytes.fromhex(DUMMY_SALT))


class Login(BaseModel):
    member: Name
    pin: Pin


class SignedIn(BaseModel):
    member: str
    token: str


class Me(BaseModel):
    member: str


class Member(NamedTuple):
    id: int
    name: str


class NewBooking(BaseModel):
    date: Date
    time: Time
    title: Title
    duration: Duration = DEFAULT_DURATION
    members: Annotated[list[Name], Field(min_length=1, description="At least one member, by name")]
    things: list[Name] = Field(default_factory=list, description="Optional, by name")

    @model_validator(mode="after")
    def ends_by_midnight(self):
        if minutes_of(self.time) + self.duration > MINUTES_PER_DAY:
            raise ValueError("a booking must end by midnight of its own day; shorten it or start it earlier")
        return self


class Booking(BaseModel):
    """A stored booking, as returned by both operations."""

    id: int
    date: str
    time: str
    title: str
    duration: int
    members: list[str]
    things: list[str]
    made_by: str


class ClashingBooking(BaseModel):
    id: int
    time: str
    duration: int
    title: str
    members: list[str]
    things: list[str]
    made_by: str


class Clash(BaseModel):
    """The 409 body: the booking that is already there, and who or what is busy."""

    detail: str
    clashing_booking: ClashingBooking
    busy: list[str]


@dataclass
class PinFailures:
    """Tries for one Member: when the window started, wrong PINs so far, tries being checked, and any lock."""

    window_start: float
    count: int = 0
    in_flight: int = 0
    locked_until: float | None = None


def create_app(db_path: Path | str | None = None, clock: Callable[[], float] = time.monotonic) -> FastAPI:
    db_path = Path(db_path or os.environ.get("BOOKINGS_DB") or DEFAULT_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    failures: dict[str, PinFailures] = {}  # in memory: a restart clears the locks
    failures_lock = threading.Lock()

    @contextlib.contextmanager
    def connect():
        """One transaction on its own connection, closed afterwards."""
        with contextlib.closing(sqlite3.connect(db_path)) as db:
            db.row_factory = sqlite3.Row
            with db:  # commits, or rolls back on an error
                yield db

    with connect() as db:
        db.execute(
            "CREATE TABLE IF NOT EXISTS bookings ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, date TEXT NOT NULL, "
            "time TEXT NOT NULL, title TEXT NOT NULL, duration INTEGER NOT NULL, "
            "made_by_id INTEGER NOT NULL REFERENCES members(id))"
        )
        db.execute(
            f"CREATE TABLE IF NOT EXISTS {MEMBERS} ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE, "
            "pin_salt TEXT, pin_hash TEXT)"  # no PIN until one is set: pin_hash is NULL
        )
        db.execute(
            f"CREATE TABLE IF NOT EXISTS {THINGS} ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions ("
            "token_hash TEXT PRIMARY KEY, member_id INTEGER NOT NULL REFERENCES members(id))"
        )
        for link in (BOOKING_MEMBERS, BOOKING_THINGS):
            db.execute(
                f"CREATE TABLE IF NOT EXISTS {link} ("
                "booking_id INTEGER NOT NULL REFERENCES bookings(id), "
                "item_id INTEGER NOT NULL, PRIMARY KEY (booking_id, item_id))"
            )
        if db.execute(f"SELECT 1 FROM {MEMBERS} LIMIT 1").fetchone() is None:
            for name in START_MEMBERS:  # the start Members get the default PIN only when the table is first filled
                salt = secrets.token_bytes(16)
                db.execute(
                    f"INSERT INTO {MEMBERS} (name, pin_salt, pin_hash) VALUES (?, ?, ?)",
                    (name, salt.hex(), hash_pin(DEFAULT_PIN, salt)),
                )
        if db.execute(f"SELECT 1 FROM {THINGS} LIMIT 1").fetchone() is None:
            db.executemany(f"INSERT INTO {THINGS} (name) VALUES (?)", [(name,) for name in START_THINGS])

    app = FastAPI(title="Bookings")
    origins = os.environ.get("CORS_ORIGINS", DEFAULT_CORS_ORIGINS)
    listed = [o.strip() for o in origins.split(",") if o.strip() and o.strip() != "*"]  # a wildcard never allowed
    app.add_middleware(
        CORSMiddleware,
        allow_origins=listed,
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type", "Authorization"],
        allow_credentials=True,
    )

    def presented_token(request: Request) -> str | None:
        """The bearer token if one is sent, else the session cookie."""
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        return request.cookies.get(SESSION_COOKIE) or None

    def signed_in(request: Request) -> Member:
        """Every booking route depends on this: no valid session, no access."""
        token = presented_token(request)
        row = None
        if token:
            with connect() as db:
                row = db.execute(
                    "SELECT m.id, m.name FROM sessions s JOIN members m ON m.id = s.member_id "
                    "WHERE s.token_hash = ?",
                    (token_digest(token),),
                ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="Sign in first.", headers={"WWW-Authenticate": "Bearer"})
        return Member(row["id"], row["name"])

    def start_attempt(key: str, now: float) -> tuple[PinFailures | None, int]:
        """Reserve a try before its PIN is checked. Wrong PINs plus tries in flight never exceed the limit.

        Returns (state, 0) when the try may go ahead, or (None, seconds) when it is refused.
        """
        with failures_lock:
            state = failures.get(key)
            if state is not None and state.locked_until is not None and now < state.locked_until:
                return None, math.ceil(state.locked_until - now)
            if state is None or now - state.window_start >= PIN_WINDOW or state.locked_until is not None:
                state = PinFailures(window_start=now)  # a new window, once an old lock has run out
                failures[key] = state
            if state.count + state.in_flight >= PIN_FAILURES_ALLOWED:
                return None, 1  # refused while the tries in flight decide; not a lock
            state.in_flight += 1
            return state, 0

    def finish_attempt(key: str, state: PinFailures, now: float, matched: bool) -> None:
        with failures_lock:
            state.in_flight -= 1
            if matched:
                if state.locked_until is None:  # a success clears the count, but never a lock already set
                    state.count = 0
                return
            state.count += 1
            if state.count >= PIN_FAILURES_ALLOWED:
                state.locked_until = now + PIN_LOCK

    def forget_expired(now: float) -> None:
        """Delete counts whose window has passed, with no tries in flight and no lock still running."""
        with failures_lock:
            for key in list(failures):
                state = failures[key]
                if (
                    state.in_flight == 0
                    and now - state.window_start >= PIN_WINDOW
                    and (state.locked_until is None or now >= state.locked_until)
                ):
                    del failures[key]

    @app.post("/login", response_model=SignedIn, responses={
        401: {"description": "Wrong member or PIN."},
        429: {"description": "Too many wrong PINs for this member; wait and try again."},
    })
    def login(login: Login, request: Request, response: Response) -> SignedIn | JSONResponse:
        key = login.member.casefold()
        now = clock()
        forget_expired(now)
        attempt, wait = start_attempt(key, now)
        if attempt is None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many wrong PINs. Wait a few minutes and try again."},
                headers={"Retry-After": str(wait)},
            )
        matched = False
        try:
            with connect() as db:
                row = db.execute(
                    "SELECT id, name, pin_salt, pin_hash FROM members WHERE name = ?", (login.member,)
                ).fetchone()
            if row is not None and row["pin_hash"] is not None:
                matched = pin_matches(login.pin, row["pin_salt"], row["pin_hash"])
            else:
                pin_matches(login.pin, DUMMY_SALT, DUMMY_DIGEST)  # same work, then refuse
        finally:
            finish_attempt(key, attempt, clock(), matched)
        if not matched:
            return JSONResponse(status_code=401, content={"detail": "Wrong member or PIN."})

        token = secrets.token_urlsafe(32)
        with connect() as db:
            db.execute("INSERT INTO sessions (token_hash, member_id) VALUES (?, ?)", (token_digest(token), row["id"]))
        response.set_cookie(
            SESSION_COOKIE, token, max_age=SESSION_MAX_AGE, httponly=True, samesite="lax",
            secure=request.url.scheme == "https",
        )
        return SignedIn(member=row["name"], token=token)

    @app.post("/logout", status_code=204)
    def logout(request: Request) -> Response:
        token = presented_token(request)
        if token:
            with connect() as db:
                db.execute("DELETE FROM sessions WHERE token_hash = ?", (token_digest(token),))
        reply = Response(status_code=204)
        reply.delete_cookie(SESSION_COOKIE, path="/", httponly=True, samesite="lax",
                            secure=request.url.scheme == "https")
        return reply

    @app.get("/me")
    def me(member: Member = Depends(signed_in)) -> Me:
        return Me(member=member.name)

    @app.exception_handler(RequestValidationError)
    def invalid_request(request, error: RequestValidationError):
        # Say which field and why, without echoing the input: a broken character in it can't be sent back.
        detail = [{key: problem[key] for key in ("type", "loc", "msg")} for problem in error.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.post(
        "/bookings",
        status_code=201,
        response_model=Booking,
        responses={
            401: {"description": "Not signed in."},
            409: {"model": Clash, "description": "A shared member or thing is busy in an overlapping booking."},
        },
    )
    def create_booking(booking: NewBooking, maker: Member = Depends(signed_in)) -> Booking | JSONResponse:
        start = minutes_of(booking.time)
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the clash check and the insert see the same bookings
            member_ids, unknown = lookup(db, MEMBERS, booking.members)
            if unknown:
                return unknown_name("members", unknown)
            thing_ids, unknown = lookup(db, THINGS, booking.things)
            if unknown:
                return unknown_name("things", unknown)

            existing = db.execute(
                "SELECT b.id, b.time, b.duration, b.title, m.name AS made_by FROM bookings b "
                "JOIN members m ON m.id = b.made_by_id WHERE b.date = ? ORDER BY b.time, b.id",
                (booking.date,),
            ).fetchall()
            for other in existing:
                other_start = minutes_of(other["time"])
                if other_start < start + booking.duration and start < other_start + other["duration"]:
                    other_members, other_things = attached(db, other["id"])
                    busy = [name for item_id, name in member_ids.items() if item_id in other_members]
                    busy += [name for item_id, name in thing_ids.items() if item_id in other_things]
                    if busy:
                        clash = ClashingBooking(
                            id=other["id"], time=other["time"], duration=other["duration"], title=other["title"],
                            members=list(other_members.values()), things=list(other_things.values()),
                            made_by=other["made_by"],
                        )
                        return JSONResponse(status_code=409, content=Clash(
                            detail="A member or thing you asked for is busy in an overlapping booking.",
                            clashing_booking=clash, busy=busy,
                        ).model_dump())

            cursor = db.execute(
                "INSERT INTO bookings (date, time, title, duration, made_by_id) VALUES (?, ?, ?, ?, ?)",
                (booking.date, booking.time, booking.title, booking.duration, maker.id),
            )
            booking_id = cursor.lastrowid
            db.executemany(
                f"INSERT INTO {BOOKING_MEMBERS} (booking_id, item_id) VALUES (?, ?)",
                [(booking_id, item_id) for item_id in member_ids],
            )
            db.executemany(
                f"INSERT INTO {BOOKING_THINGS} (booking_id, item_id) VALUES (?, ?)",
                [(booking_id, item_id) for item_id in thing_ids],
            )
        return Booking(
            id=booking_id, date=booking.date, time=booking.time, title=booking.title, duration=booking.duration,
            members=list(member_ids.values()), things=list(thing_ids.values()), made_by=maker.name,
        )

    @app.get("/bookings", responses={401: {"description": "Not signed in."}})
    def list_bookings(date: Annotated[Date, Query()], _: Member = Depends(signed_in)) -> list[Booking]:
        with connect() as db:
            rows = db.execute(
                "SELECT b.id, b.date, b.time, b.title, b.duration, m.name AS made_by FROM bookings b "
                "JOIN members m ON m.id = b.made_by_id WHERE b.date = ? ORDER BY b.time, b.id",
                (date,),
            ).fetchall()
            bookings = []
            for row in rows:
                members, things = attached(db, row["id"])
                bookings.append(Booking(
                    **{key: row[key] for key in ("id", "date", "time", "title", "duration", "made_by")},
                    members=list(members.values()), things=list(things.values()),
                ))
        return bookings

    return app


MEMBERS, THINGS = "members", "things"
BOOKING_MEMBERS, BOOKING_THINGS = "booking_members", "booking_things"


def lookup(db, table: str, names: list[str]):
    """The ids and stored spellings of the names, each once, in stored order.

    Returns (found, None), or (None, first name that is not known).
    """
    found = {}
    for name in names:
        row = db.execute(f"SELECT id, name FROM {table} WHERE name = ?", (name,)).fetchone()
        if row is None:
            return None, name
        found[row["id"]] = row["name"]
    return dict(sorted(found.items())), None


def attached(db, booking_id: int):
    """The members and things of one booking, as {id: stored name}, in stored order."""
    members = db.execute(
        f"SELECT m.id, m.name FROM {BOOKING_MEMBERS} b JOIN {MEMBERS} m ON m.id = b.item_id "
        "WHERE b.booking_id = ? ORDER BY m.id",
        (booking_id,),
    ).fetchall()
    things = db.execute(
        f"SELECT t.id, t.name FROM {BOOKING_THINGS} b JOIN {THINGS} t ON t.id = b.item_id "
        "WHERE b.booking_id = ? ORDER BY t.id",
        (booking_id,),
    ).fetchall()
    return {row["id"]: row["name"] for row in members}, {row["id"]: row["name"] for row in things}


def unknown_name(field: str, name: str) -> JSONResponse:
    """422 for a member or thing that is not on the list. The name has passed the visible-text rule."""
    problem = {"type": "value_error", "loc": ["body", field], "msg": f"unknown {field[:-1]}: {name}"}
    return JSONResponse(status_code=422, content={"detail": [problem]})
