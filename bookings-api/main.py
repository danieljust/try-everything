"""Bookings backend: sign in with a PIN; create, change, cancel and drop out of bookings; list a day's bookings;
read notices about them; and typed commands, which change nothing until the Member confirms them."""

import contextlib
import datetime
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Callable, NamedTuple

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.concurrency import run_in_threadpool
from pydantic import (
    AfterValidator, BaseModel, ConfigDict, Field, StringConstraints, StrictInt, TypeAdapter, ValidationError,
    model_validator,
)

import commands
import speech

DEFAULT_DB = Path(__file__).parent / "data" / "bookings.db"
DEFAULT_ENV_FILE = Path(__file__).parent / ".env"  # read at start-up when present; real environment settings win
STATIC_DIR = Path(__file__).parent / "static"  # the admin panel's page, script and style
TLS_DIR = Path(__file__).parent / "tls"  # made by make_certificate.sh; git-ignored; only ca.crt is ever served
LOOPBACK = {"127.0.0.1", "::1"}  # the laptop itself; forwarded headers are never looked at
LOOPBACK_NAMES = {"localhost", "127.0.0.1", "::1"}  # host names the laptop answers to, whatever else is set
LAPTOP_ONLY_DOCS = ("/docs", "/redoc", "/openapi.json")  # the API's own documentation: the laptop reads it
DEFAULT_PIN_FROM_LAPTOP = (
    "This Member still has the default PIN, so signing in works only on this computer. "
    "Sign in on the laptop and change the PIN in the admin panel first."
)
UNEXPECTED_HOST = "Unexpected host name. Open the address the laptop printed."
ADMIN_FROM_LAPTOP_ONLY = (
    "The admin panel opens only on this computer while the admin password is the default. "
    "Set ADMIN_PASSWORD first."
)
DEFAULT_ADMIN_USER = "admin"  # local development only: set ADMIN_USER and ADMIN_PASSWORD before any other use
DEFAULT_ADMIN_PASSWORD = "admin"
ADMIN_COOKIE = "bookings_admin_session"
ADMIN_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; object-src 'none'; "
    "frame-ancestors 'none'"
)
ADMIN_KEY = "admin"  # the wrong-try count for the admin password; Member keys start with "member:"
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


def from_laptop(request: Request) -> bool:
    """True only for a connection from the laptop itself. The connection's own address is the only evidence."""
    return request.client is not None and request.client.host in LOOPBACK


def host_name(header: str) -> str:
    """The name part of a Host header: no port, and no brackets around an IPv6 address."""
    if header.startswith("["):
        return header[1:].split("]", 1)[0].lower()
    return header.rsplit(":", 1)[0].lower() if header.count(":") == 1 else header.lower()


class BodyLimit:
    """Refuses a request whose body is over speech.MAX_AUDIO_BYTES before any route reads it or checks a sign-in.

    A declared length over the limit is refused without reading anything. Without one (a chunked body), the bytes
    are counted as they arrive, and the request is refused once they pass the limit.
    """

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        limit = speech.MAX_AUDIO_BYTES
        declared = dict(scope.get("headers", [])).get(b"content-length", b"").decode("latin-1")
        if declared.isdigit() and int(declared) > limit:
            return await self._too_large(scope, receive, send, limit)
        seen = 0
        over = False  # set when the body passes the limit: the app is told the client went away, and its reply is dropped
        started = False  # whether a reply has gone out before the limit was reached

        async def counting_receive():
            nonlocal seen, over
            if over:
                return {"type": "http.disconnect"}
            message = await receive()
            if message["type"] == "http.request":
                seen += len(message.get("body", b""))
                if seen > limit:
                    over = True
                    return {"type": "http.disconnect"}
            return message

        async def guarded_send(message):
            nonlocal started
            if over:
                return  # the reply is the 413 below, not whatever the route made of the cut-off body
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:
            if not over:
                raise  # only the cut-off body's own error is turned into a 413
        if over and not started:
            await self._too_large(scope, receive, send, limit)

    async def _too_large(self, scope, receive, send, limit):
        reply = JSONResponse(status_code=413, content={
            "detail": f"The request is too large. The limit is {limit // (1024 * 1024)} MB."})
        await reply(scope, receive, send)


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
    """A stored booking, as the operations return it."""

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


MAX_ID = 2**63 - 1  # the largest id SQLite stores; anything bigger can never be a booking or notice
BookingId = Annotated[int, PathParam(ge=1, le=MAX_ID, description="The booking's id")]
NoticeId = Annotated[StrictInt, Field(ge=1, le=MAX_ID)]


class BookingChanges(BaseModel):
    """Any of these may be sent, and nothing else. The booking as it would be is then checked like a new one."""

    model_config = ConfigDict(extra="forbid")

    date: Date | None = None
    time: Time | None = None
    title: Title | None = None
    duration: Duration | None = None
    members: list[Name] | None = None
    things: list[Name] | None = None


class Notice(BaseModel):
    id: int
    text: str
    created_at: str
    read: bool


class MarkRead(BaseModel):
    ids: list[NoticeId] = Field(max_length=500, description="Ids of your own notices; other ids are ignored")


class CommandIn(BaseModel):
    text: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=commands.COMMAND_LIMIT),
        AfterValidator(visible_text),
    ]
    proposal: str | None = Field(None, max_length=100, description="A waiting proposal that this text corrects")


class ProposalView(BaseModel):
    id: str
    understood: str


class SpeechIn(BaseModel):
    text: str = Field(min_length=1, max_length=speech.MAX_SPOKEN_CHARACTERS)


class CommandAnswer(BaseModel):
    """Either an answer, or a proposal that changes nothing until its id is confirmed. ``refused`` means the command
    was turned down, so the text the Member typed is still wanted."""

    answer: str | None = None
    proposal: ProposalView | None = None
    refused: bool = False


@dataclass
class Proposal:
    """A change a Member asked for by command, waiting for their OK. Single use, per Member, and it expires."""

    member_id: int
    action: str  # "create", "move" or "cancel"
    payload: dict  # for a move or a cancel, the Booking's snapshot as it was when proposed
    understood: str
    typed: str  # the words that asked for it, corrections included
    expires: float


RowId = Annotated[int, PathParam(ge=1, le=MAX_ID, description="The id of a Member or Thing")]


class AdminLogin(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=200)


class AdminSignedIn(BaseModel):
    signed_in: bool


class AdminName(BaseModel):
    """A Member's or Thing's name, as the admin panel sends it."""

    name: Name


class AdminPin(BaseModel):
    pin: Pin


class AdminMember(BaseModel):
    id: int
    name: str
    has_pin: bool


class AdminThing(BaseModel):
    id: int
    name: str


@dataclass
class PinFailures:
    """Tries for one Member: when the window started, wrong PINs so far, tries being checked, and any lock."""

    window_start: float
    count: int = 0
    in_flight: int = 0
    locked_until: float | None = None


def create_app(
    db_path: Path | str | None = None,
    clock: Callable[[], float] = time.monotonic,
    router: Callable[[dict], dict] | None = None,
    tracer=None,
    transcriber=None,
    speaker=None,
) -> FastAPI:
    """The app. ``router`` and ``tracer`` default to the real model router and Langfuse, set from the environment;
    ``transcriber`` defaults to the laptop's speech model. Tests pass stand-ins. Without a tracer (no Langfuse keys),
    nothing is traced."""
    load_dotenv(os.environ.get("BOOKINGS_ENV_FILE") or DEFAULT_ENV_FILE, override=False)
    db_path = Path(db_path or os.environ.get("BOOKINGS_DB") or DEFAULT_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    router_url, router_key, command_model = commands.router_settings()
    call_router = router or (lambda body: commands.post_router(router_url, router_key, body))
    tracer = tracer if tracer is not None else commands.tracer_from_env()
    transcribe = transcriber if transcriber is not None else speech.Transcriber()
    admission = speech.Admission(limit=2)
    speaker = speaker if speaker is not None else speech.Speaker()
    speaking = speech.Admission(limit=2)
    tls_folder = Path(os.environ.get("BOOKINGS_TLS_FOLDER") or TLS_DIR)
    proposals: dict[str, Proposal] = {}  # in memory: a restart drops the proposals, so nothing is changed by them
    proposals_lock = threading.Lock()
    admin_user = os.environ.get("ADMIN_USER") or DEFAULT_ADMIN_USER  # an empty setting means the default
    admin_password = os.environ.get("ADMIN_PASSWORD") or DEFAULT_ADMIN_PASSWORD
    # Fingerprint of the admin credential: sessions made under another one are refused.
    credential = hashlib.scrypt(f"{admin_user}\0{admin_password}".encode(), salt=b"bookings-admin", **SCRYPT).hex()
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
        # A removed Member or Thing stays as a row, so past bookings still name it; removed=1 hides it.
        db.execute(
            f"CREATE TABLE IF NOT EXISTS {MEMBERS} ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL COLLATE NOCASE, "
            "pin_salt TEXT, pin_hash TEXT, removed INTEGER NOT NULL DEFAULT 0)"  # no PIN until one is set
        )
        db.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {MEMBERS}_live_name ON {MEMBERS} (name) WHERE removed = 0"
        )
        db.execute(
            f"CREATE TABLE IF NOT EXISTS {THINGS} ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL COLLATE NOCASE, "
            "removed INTEGER NOT NULL DEFAULT 0)"
        )
        db.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS {THINGS}_live_name ON {THINGS} (name) WHERE removed = 0"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS sessions ("
            "token_hash TEXT PRIMARY KEY, member_id INTEGER NOT NULL REFERENCES members(id))"
        )
        # A session is valid only while its credential (the admin username and password) is the one now set.
        db.execute(
            "CREATE TABLE IF NOT EXISTS admin_sessions (token_hash TEXT PRIMARY KEY, credential TEXT NOT NULL)"
        )
        for link in (BOOKING_MEMBERS, BOOKING_THINGS):
            db.execute(
                f"CREATE TABLE IF NOT EXISTS {link} ("
                "booking_id INTEGER NOT NULL REFERENCES bookings(id), "
                "item_id INTEGER NOT NULL, PRIMARY KEY (booking_id, item_id))"
            )
        db.execute(
            "CREATE TABLE IF NOT EXISTS notices ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, member_id INTEGER NOT NULL REFERENCES members(id), "
            "text TEXT NOT NULL, created_at TEXT NOT NULL, read INTEGER NOT NULL DEFAULT 0)"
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
    # Host names the server answers to when the LAN is set up (start_lan.sh sets them: the certificate's address and
    # name). Unset, no Host check is made, as in the tests' own client.
    lan_names = {name.strip().lower() for name in os.environ.get("BOOKINGS_ALLOWED_HOSTS", "").split(",") if name.strip()}

    @app.middleware("http")
    async def laptop_rules(request: Request, call_next):
        # The address is the connection's own; forwarded headers are never trusted, so a phone cannot claim to be the
        # laptop. The panel answers only to the laptop while its password is the default; the API documentation
        # always does; and with the LAN names set, a Host header that is neither those nor loopback is refused.
        path = request.scope["path"]
        laptop = from_laptop(request)
        if lan_names:
            if host_name(request.headers.get("host", "")) not in LOOPBACK_NAMES | lan_names:
                return JSONResponse(status_code=400, content={"detail": UNEXPECTED_HOST})
        if path in LAPTOP_ONLY_DOCS and not laptop:
            return JSONResponse(status_code=404, content={"detail": "Not found."})
        if (path == "/admin" or path.startswith("/admin/")) and admin_password == DEFAULT_ADMIN_PASSWORD:
            if not laptop:
                return JSONResponse(status_code=403, content={"detail": ADMIN_FROM_LAPTOP_ONLY})
        return await call_next(request)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=listed,
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Content-Type", "Authorization"],
        allow_credentials=True,
    )
    app.add_middleware(BodyLimit)  # added last, so it is the outermost: the size is checked before anything else

    default_pin_checks: dict[tuple[str, str], bool] = {}  # (salt, digest) -> is the PIN the default; scrypt once each

    def has_default_pin(salt: str | None, digest: str | None) -> bool:
        if digest is None or salt is None:
            return False
        key = (salt, digest)
        if key not in default_pin_checks:
            default_pin_checks[key] = pin_matches(DEFAULT_PIN, salt, digest)
        return default_pin_checks[key]

    def presented_token(request: Request) -> str | None:
        """The bearer token if one is sent, else the session cookie."""
        scheme, _, value = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
        return request.cookies.get(SESSION_COOKIE) or None

    def signed_in(request: Request) -> Member:
        """Every booking route depends on this: no valid session, no access. A Member whose PIN is still the default
        is signed in on the laptop only, so their sessions work there and nowhere else until the PIN is changed."""
        token = presented_token(request)
        row = None
        if token:
            with connect() as db:
                row = db.execute(
                    "SELECT m.id, m.name, m.pin_salt, m.pin_hash FROM sessions s JOIN members m ON m.id = s.member_id "
                    "WHERE s.token_hash = ? AND m.removed = 0",
                    (token_digest(token),),
                ).fetchone()
        if row is None:
            raise HTTPException(status_code=401, detail="Sign in first.", headers={"WWW-Authenticate": "Bearer"})
        if not from_laptop(request) and has_default_pin(row["pin_salt"], row["pin_hash"]):
            raise HTTPException(status_code=403, detail=DEFAULT_PIN_FROM_LAPTOP)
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
        key = member_key(login.member)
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
                row = find_live(db, MEMBERS, login.member)  # names match in any case, in any alphabet
            if row is not None and row["pin_hash"] is not None:
                matched = pin_matches(login.pin, row["pin_salt"], row["pin_hash"])
            else:
                pin_matches(login.pin, DUMMY_SALT, DUMMY_DIGEST)  # same work, then refuse
        finally:
            finish_attempt(key, attempt, clock(), matched)
        if not matched:
            return JSONResponse(status_code=401, content={"detail": "Wrong member or PIN."})
        if not from_laptop(request) and has_default_pin(row["pin_salt"], row["pin_hash"]):
            return JSONResponse(status_code=403, content={"detail": DEFAULT_PIN_FROM_LAPTOP})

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
        return place_booking(maker, booking)

    def place_booking(maker: Member, booking: NewBooking) -> Booking | JSONResponse:
        """Books it, or refuses it with the reason. The route and a confirmed command both come here."""
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the clash check and the insert see the same bookings
            member_ids, unknown = lookup(db, MEMBERS, booking.members)
            if unknown:
                return unknown_name("members", unknown)
            thing_ids, unknown = lookup(db, THINGS, booking.things)
            if unknown:
                return unknown_name("things", unknown)

            clash = clash_for(db, booking.date, booking.time, booking.duration, member_ids, thing_ids)
            if clash is not None:
                return clash

            cursor = db.execute(
                "INSERT INTO bookings (date, time, title, duration, made_by_id) VALUES (?, ?, ?, ?, ?)",
                (booking.date, booking.time, booking.title, booking.duration, maker.id),
            )
            booking_id = cursor.lastrowid
            attach_items(db, booking_id, member_ids, thing_ids)
            notify_all(db, maker, member_ids, f"booked {describe(booking.title, booking.date, booking.time)}.")
        return Booking(
            id=booking_id, date=booking.date, time=booking.time, title=booking.title, duration=booking.duration,
            members=list(member_ids.values()), things=list(thing_ids.values()), made_by=maker.name,
        )

    @app.get("/bookings", responses={401: {"description": "Not signed in."}})
    def list_bookings(
        day_from: Annotated[Date, Query(alias="dayFrom")], day_to: Annotated[Date, Query(alias="dayTo")],
        _: Member = Depends(signed_in),
    ) -> list[Booking]:
        """The Bookings from dayFrom to dayTo, both included, in order of date and time."""
        if day_to < day_from:
            raise HTTPException(422, "dayTo must not be before dayFrom")
        with connect() as db:
            db.execute("BEGIN")  # one snapshot: the rows and their members and things are read together
            rows = db.execute(
                "SELECT b.id, b.date, b.time, b.title, b.duration, m.name AS made_by FROM bookings b "
                "JOIN members m ON m.id = b.made_by_id WHERE b.date BETWEEN ? AND ? ORDER BY b.date, b.time, b.id",
                (day_from, day_to),
            ).fetchall()
            bookings = []
            for row in rows:
                members, things = attached(db, row["id"])
                bookings.append(Booking(
                    **{key: row[key] for key in ("id", "date", "time", "title", "duration", "made_by")},
                    members=list(members.values()), things=list(things.values()),
                ))
        return bookings

    @app.patch(
        "/bookings/{booking_id}",
        response_model=Booking,
        responses={
            401: {"description": "Not signed in."},
            403: {"description": "Not a member of the booking and not the one who made it."},
            404: {"description": "No such booking."},
            409: {"model": Clash, "description": "A shared member or thing is busy in an overlapping booking."},
            422: {"description": "The booking as it would be is not valid, so nothing changed."},
        },
    )
    def change_booking(
        booking_id: BookingId, changes: BookingChanges, actor: Member = Depends(signed_in)
    ) -> Booking | JSONResponse:
        return revise_booking(actor, booking_id, changes)

    def revise_booking(
        actor: Member, booking_id: int, changes: BookingChanges, expected: dict | None = None
    ) -> Booking | JSONResponse:
        """Changes a booking, or refuses it with the reason. The route and a confirmed command both come here.

        ``expected`` is the snapshot a confirmed command was shown: if the booking is not as it was, nothing changes.
        """
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the access check, the clash check and the write see the same data
            current, members, things = booking_for(db, booking_id, actor)
            if expected is not None and expected != snapshot_now(current, members, things):
                return JSONResponse(status_code=409, content={"detail": CHANGED_SINCE})
            merged = {
                "date": current["date"], "time": current["time"], "title": current["title"],
                "duration": current["duration"], "members": list(members.values()), "things": list(things.values()),
            }
            merged.update({field: getattr(changes, field) for field in changes.model_fields_set})
            try:
                wanted = NewBooking.model_validate(merged)
            except ValidationError as error:
                return invalid_body(error)
            # Members and things not sent keep their stored ids, so a removed one stays, and a name added again
            # later cannot take the booking over.
            if "members" in changes.model_fields_set:
                member_ids, unknown = lookup(db, MEMBERS, wanted.members)
                if unknown:
                    return unknown_name("members", unknown)
            else:
                member_ids = members
            if "things" in changes.model_fields_set:
                thing_ids, unknown = lookup(db, THINGS, wanted.things)
                if unknown:
                    return unknown_name("things", unknown)
            else:
                thing_ids = things
            clash = clash_for(db, wanted.date, wanted.time, wanted.duration, member_ids, thing_ids, ignore=booking_id)
            if clash is not None:
                return clash

            before = (current["date"], current["time"], current["title"], current["duration"],
                      sorted(members), sorted(things))
            after = (wanted.date, wanted.time, wanted.title, wanted.duration,
                     sorted(member_ids), sorted(thing_ids))
            if before != after:
                db.execute(
                    "UPDATE bookings SET date = ?, time = ?, title = ?, duration = ? WHERE id = ?",
                    (wanted.date, wanted.time, wanted.title, wanted.duration, booking_id),
                )
                db.execute(f"DELETE FROM {BOOKING_MEMBERS} WHERE booking_id = ?", (booking_id,))
                db.execute(f"DELETE FROM {BOOKING_THINGS} WHERE booking_id = ?", (booking_id,))
                attach_items(db, booking_id, member_ids, thing_ids)
                notify(db, actor, change_texts(current, members, wanted, member_ids))
            return booking_view(db, booking_id)

    @app.delete(
        "/bookings/{booking_id}",
        status_code=204,
        responses={
            401: {"description": "Not signed in."},
            403: {"description": "Not a member of the booking and not the one who made it."},
            404: {"description": "No such booking."},
        },
    )
    def cancel_booking(booking_id: BookingId, actor: Member = Depends(signed_in)) -> Response:
        cancel_for(actor, booking_id)
        return Response(status_code=204)

    def cancel_for(actor: Member, booking_id: int, expected: dict | None = None) -> None:
        """Removes a booking for everyone, or raises 403, 404 or 409. The route and a confirmed command both come here."""
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current, members, things = booking_for(db, booking_id, actor)
            if expected is not None and expected != snapshot_now(current, members, things):
                raise HTTPException(status_code=409, detail=CHANGED_SINCE)
            notify_all(
                db, actor, involved(members, current),
                f"cancelled {describe(current['title'], current['date'], current['time'])}.",
            )
            remove_booking(db, booking_id)

    @app.post(
        "/bookings/{booking_id}/drop-out",
        status_code=204,
        responses={
            401: {"description": "Not signed in."},
            403: {"description": "Not a member of this booking."},
            404: {"description": "No such booking."},
        },
    )
    def drop_out(booking_id: BookingId, actor: Member = Depends(signed_in)) -> Response:
        """The Member leaves. The booking stays for the others; if nobody is left it is cancelled.

        The Member who made it is told too, even when they are not in it.
        """
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            current, members, _ = booking_for(db, booking_id, actor)
            if actor.id not in members:
                raise HTTPException(status_code=403, detail="Only a member of this booking can drop out of it.")
            notify_all(
                db, actor, involved(members, current),
                f"dropped out of {describe(current['title'], current['date'], current['time'])}.",
            )
            if len(members) == 1:
                remove_booking(db, booking_id)
            else:
                db.execute(
                    f"DELETE FROM {BOOKING_MEMBERS} WHERE booking_id = ? AND item_id = ?", (booking_id, actor.id)
                )
        return Response(status_code=204)

    @app.get("/notices", response_model=list[Notice], responses={401: {"description": "Not signed in."}})
    def list_notices(member: Member = Depends(signed_in)) -> list[Notice]:
        """Your notices, newest first."""
        with connect() as db:
            rows = db.execute(
                "SELECT id, text, created_at, read FROM notices WHERE member_id = ? ORDER BY id DESC",
                (member.id,),
            ).fetchall()
        return [
            Notice(id=row["id"], text=row["text"], created_at=row["created_at"], read=bool(row["read"]))
            for row in rows
        ]

    @app.post("/notices/read", status_code=204, responses={401: {"description": "Not signed in."}})
    def mark_notices_read(body: MarkRead, member: Member = Depends(signed_in)) -> Response:
        """Marks your own notices as read. Ids that are not yours are ignored."""
        if body.ids:
            marks = ", ".join("?" for _ in body.ids)
            with connect() as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    f"UPDATE notices SET read = 1 WHERE member_id = ? AND id IN ({marks})",
                    (member.id, *body.ids),
                )
        return Response(status_code=204)

    @app.get("/members", responses={401: {"description": "Not signed in."}})
    def list_members(_: Member = Depends(signed_in)) -> list[str]:
        with connect() as db:
            rows = db.execute(
                f"SELECT name FROM {MEMBERS} WHERE removed = 0 ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [row["name"] for row in rows]

    @app.get("/things", responses={401: {"description": "Not signed in."}})
    def list_things(_: Member = Depends(signed_in)) -> list[str]:
        with connect() as db:
            rows = db.execute(
                f"SELECT name FROM {THINGS} WHERE removed = 0 ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [row["name"] for row in rows]

    # Typed commands. The model only picks a tool (commands.py). The backend writes every reply, finds the booking
    # itself, and changes Bookings only through the same code as the routes above, and only after the Member's OK.

    def remember(member: Member, action: str, payload: dict, understood: str, typed: str) -> CommandAnswer:
        proposal_id = secrets.token_urlsafe(16)
        now = clock()
        with proposals_lock:
            for key in [key for key, held in proposals.items() if now >= held.expires]:
                del proposals[key]
            proposals[proposal_id] = Proposal(
                member_id=member.id, action=action, payload=payload, understood=understood, typed=typed,
                expires=now + commands.PROPOSAL_SECONDS,
            )
        return CommandAnswer(proposal=ProposalView(id=proposal_id, understood=understood))

    def take_proposal(proposal_id: str, member: Member) -> Proposal:
        """The Member's own proposal, removed so that it is used once. Anything else is a 404."""
        with proposals_lock:
            held = proposals.get(proposal_id)
            if held is None or held.member_id != member.id:
                raise HTTPException(status_code=404, detail="No such proposal. Ask again.")
            del proposals[proposal_id]
        if clock() >= held.expires:
            raise HTTPException(status_code=404, detail="That proposal has expired. Ask again.")
        return held

    def waiting_proposal(proposal_id: str, member: Member) -> Proposal:
        """The Member's own proposal, left where it is. Anything else is a 404."""
        with proposals_lock:
            held = proposals.get(proposal_id)
        if held is None or held.member_id != member.id or clock() >= held.expires:
            raise HTTPException(status_code=404, detail="That proposal is no longer waiting. Say it all again.")
        return held

    def unavailable(message: str) -> JSONResponse:
        return JSONResponse(status_code=503, content={"detail": commands.refusal_text(message)})

    def refused(status: int, reason: str) -> JSONResponse:
        return JSONResponse(status_code=status, content={"detail": commands.refusal_text(reason)})

    def refusal_reason(response: JSONResponse) -> str:
        """The words a booking route's refusal carries: a clash names who is busy and where, else its detail."""
        content = json.loads(response.body)
        if "clashing_booking" in content:
            other = content["clashing_booking"]
            return (f"Clash: {', '.join(content['busy'])} busy in '{other['title']}' "
                    f"({other['time']}, {other['duration']} min, made by {other['made_by']})")
        detail = content.get("detail")
        if isinstance(detail, list):
            return "; ".join(problem["msg"].removeprefix("Value error, ") for problem in detail)
        return str(detail)

    def day_of(value) -> str:
        try:
            return TypeAdapter(Date).validate_python(value)
        except ValidationError:
            raise commands.Unclear(commands.refusal_text("That is not a real day")) from None

    def problems(error: ValidationError) -> str:
        return commands.refusal_text("; ".join(
            f"{'/'.join(str(part) for part in problem['loc']) or 'value'}: "
            f"{problem['msg'].removeprefix('Value error, ')}"
            for problem in error.errors()
        ))

    def snapshot_of(booking: Booking) -> dict:
        return {"date": booking.date, "time": booking.time, "title": booking.title, "duration": booking.duration,
                "members": sorted(booking.members), "things": sorted(booking.things)}

    def may_act(member: Member, booking: Booking) -> bool:
        """A Member of the booking, or the one who made it: the same rule as the routes."""
        return member.name in booking.members or booking.made_by == member.name

    def target_booking(member: Member, arguments: dict, date_key: str, title_key: str, time_key: str) -> Booking:
        """The one booking a move or a cancel means, among those this Member may act on. Otherwise Unclear."""
        day = day_of(arguments.get(date_key))
        title = arguments.get(title_key)
        if not isinstance(title, str) or not title.strip():
            raise commands.Unclear(commands.refusal_text("Which Booking? Give its title"))
        at = arguments.get(time_key)
        if at is not None and commands.clock_minutes(at) is None:
            raise commands.Unclear(commands.refusal_text("That is not a time"))
        same = [
            booking for booking in list_bookings(day, day, member)
            if commands.same_words(booking.title, title)
            and (at is None or commands.clock_minutes(booking.time) == commands.clock_minutes(at))
        ]
        when = f" at {at}" if at else ""
        if not same:
            raise commands.Unclear(commands.refusal_text(
                f"No Booking called '{title.strip()}' on {commands.day_text(day)}{when}"))
        mine = [booking for booking in same if may_act(member, booking)]
        if not mine:
            raise commands.Unclear(commands.refusal_text(
                "Only a member of that Booking or the one who made it can change it"))
        if len(mine) > 1:
            listed = "; ".join(
                f"{booking.time} {commands.with_text(booking.members, booking.things)}, made by {booking.made_by}"
                for booking in mine
            )
            raise commands.Unclear(commands.refusal_text(
                f"More than one Booking is called '{title.strip()}' on {commands.day_text(day)}: {listed}. "
                "Say which one, with its time"
            ))
        return mine[0]

    def list_argument(arguments: dict, key: str) -> list[str]:
        """A list of names. Empty entries mean nothing was given."""
        value = arguments.get(key)
        if value is None:
            return []
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            raise commands.Unclear(commands.refusal_text(f"{key} must be a list of names"))
        return [item.strip() for item in value if item.strip()]

    def text_argument(arguments: dict, key: str) -> str | None:
        """Text. An empty string means nothing was given."""
        value = arguments.get(key)
        if value is None:
            return None
        if not isinstance(value, str):
            raise commands.Unclear(commands.refusal_text(f"{key} must be text"))
        return value.strip() or None

    def edit_names(db, table: str, current: dict, adds: list[str], removes: list[str], kind: str) -> dict:
        """The Members or Things after adding and removing names: {id: stored name}. Refuses what cannot be done."""
        add_found, unknown = lookup(db, table, adds) if adds else ({}, None)
        if unknown is not None:
            raise commands.Unclear(commands.refusal_text(f"{unknown} is not on the list of {kind}"))
        remove_found, unknown = lookup(db, table, removes) if removes else ({}, None)
        if unknown is not None:
            raise commands.Unclear(commands.refusal_text(f"{unknown} is not on the list of {kind}"))
        if len(add_found) != len(adds):
            raise commands.Unclear(commands.refusal_text(f"A {kind[:-1]} is named twice"))
        for item_id, name in add_found.items():
            if item_id in current:
                raise commands.Unclear(commands.refusal_text(f"{name} is already in this Booking"))
        for item_id, name in remove_found.items():
            if item_id not in current:
                raise commands.Unclear(commands.refusal_text(f"{name} is not in this Booking"))
        after = {item_id: name for item_id, name in current.items() if item_id not in remove_found}
        after.update(add_found)
        return dict(sorted(after.items()))

    def plan_move(booking: Booking, arguments: dict) -> tuple[dict, list]:
        """What a move changes, as the booking routes take it, and each change as it was and as it will be.

        Refuses, before any proposal, a move that changes nothing, ends after midnight, adds someone already in,
        removes someone not in, leaves no Member, or names someone not on the list. Permissions and clashes are
        checked again at confirm, by the booking routes themselves.
        """
        new_date = text_argument(arguments, "new_date")
        new_time = text_argument(arguments, "new_time")
        new_title = text_argument(arguments, "new_title")
        duration = arguments.get("duration")
        if duration in ("", None, []):
            duration = None
        changes: dict = {}
        lines: list[tuple[str, str, str]] = []
        if new_date is not None and new_date != booking.date:
            changes["date"] = new_date
            lines.append(("date", booking.date, new_date))
        if new_time is not None:
            minutes = commands.clock_minutes(new_time)
            if minutes is None:
                raise commands.Unclear(commands.refusal_text("That is not a time"))
            new_time = f"{minutes // 60:02d}:{minutes % 60:02d}"
            if new_time != booking.time:
                changes["time"] = new_time
                lines.append(("time", booking.time, new_time))
        if new_title is not None and new_title != booking.title:
            changes["title"] = new_title
            lines.append(("title", booking.title, new_title))
        if duration is not None and duration != booking.duration:
            changes["duration"] = duration
            lines.append(("duration", f"{booking.duration} min", f"{duration} min"))
        with connect() as db:
            members_now, things_now = attached(db, booking.id)
            members_after = edit_names(db, MEMBERS, members_now, list_argument(arguments, "add_members"),
                                       list_argument(arguments, "remove_members"), "Members")
            if not members_after:
                raise commands.Unclear(commands.refusal_text("A Booking needs at least one Member"))
            if set(members_after) != set(members_now):
                changes["members"] = list(members_after.values())
                lines.append(("members", ", ".join(members_now.values()), ", ".join(members_after.values())))
            things_after = edit_names(db, THINGS, things_now, list_argument(arguments, "add_things"),
                                      list_argument(arguments, "remove_things"), "Things")
            if set(things_after) != set(things_now):
                changes["things"] = list(things_after.values())
                lines.append(("things", ", ".join(things_now.values()) or "none",
                              ", ".join(things_after.values()) or "none"))
        if not changes:
            raise commands.Unclear(commands.refusal_text("That changes nothing"))
        try:
            BookingChanges.model_validate(changes)
            NewBooking.model_validate({
                "date": changes.get("date", booking.date), "time": changes.get("time", booking.time),
                "title": changes.get("title", booking.title), "duration": changes.get("duration", booking.duration),
                "members": changes.get("members", booking.members), "things": changes.get("things", booking.things),
            })
        except ValidationError as error:
            raise commands.Unclear(problems(error)) from None
        return changes, lines

    def with_guests_in_title(arguments: dict, typed: str) -> dict:
        """A person who is not a Member is a guest: taken out of the members and named in the title instead.

        Only a name the command itself holds counts. Any other unknown name stays, and is refused.
        """
        members, title = arguments.get("members"), arguments.get("title")
        if not isinstance(members, list) or not isinstance(title, str):
            return arguments
        with connect() as db:
            guests = [name for name in members if isinstance(name, str) and commands.has_words(typed, name)
                      and lookup(db, MEMBERS, [name])[1] is not None]
        if not guests:
            return arguments
        unnamed = list(dict.fromkeys(name for name in guests if not commands.has_words(title, name)))
        if unnamed:
            title = f"{title.strip()} with {' and '.join(unnamed)}"
        return {**arguments, "title": title, "members": [name for name in members if name not in guests]}

    def with_unlisted_things_in_title(arguments: dict, typed: str) -> dict:
        """Something that is not on the list of Things, such as a newspaper, does not stop a new Booking: it is taken
        out of the Things, and the title names it. A thing the command itself does not hold is only taken out.
        """
        things, title = arguments.get("things"), arguments.get("title")
        if not isinstance(things, list) or not isinstance(title, str):
            return arguments
        with connect() as db:
            unlisted = [name for name in things
                        if isinstance(name, str) and name.strip() and lookup(db, THINGS, [name])[1] is not None]
        if not unlisted:
            return arguments
        unnamed = []
        for name in unlisted:
            # The whole word typed, so that "paper" taken from "newspaper" is named as "newspaper".
            found = re.search(rf"\w*{re.escape(name.strip())}\w*", typed, re.IGNORECASE)
            if found and found[0].casefold() not in title.casefold():
                unnamed.append(found[0])
        if unnamed:
            title = f"{title.strip()} with {' and '.join(dict.fromkeys(unnamed))}"
        return {**arguments, "title": title, "things": [name for name in things if name not in unlisted]}

    def handle_command(member: Member, name: str, arguments: dict, masked: commands.Masked,
                       typed: str) -> CommandAnswer:
        arguments = commands.canonical_times(commands.restore_arguments(arguments, masked))  # real words go back here
        if name == "cannot_help":
            return CommandAnswer(answer=commands.CANNOT_HELP_TEXT, refused=True)
        if name == "list_bookings":
            day = day_of(arguments.get("date"))
            return CommandAnswer(answer=commands.list_text(day, list_bookings(day, day, member)))
        if name == "create_booking":
            arguments = with_guests_in_title(arguments, typed)
            arguments = with_unlisted_things_in_title(arguments, typed)
            if not arguments.get("members"):  # nobody named: the Member typing books it for themselves
                arguments = {**arguments, "members": [member.name]}
            try:
                booking = NewBooking.model_validate(arguments)
            except ValidationError as error:
                raise commands.Unclear(problems(error)) from None
            with connect() as db:
                member_ids, unknown = lookup(db, MEMBERS, booking.members)
                if unknown is not None:
                    raise commands.Unclear(commands.refusal_text(f"{unknown} is not on the list of Members"))
                thing_ids, unknown = lookup(db, THINGS, booking.things)
                if unknown is not None:
                    raise commands.Unclear(commands.refusal_text(f"{unknown} is not on the list of Things"))
            details = booking.model_dump()
            details["members"] = list(member_ids.values())  # the names as stored, whatever case was typed
            details["things"] = list(thing_ids.values())
            return remember(member, "create", details, commands.understood_create(details), typed)
        if name == "move_booking":
            current = target_booking(member, arguments, "current_date", "current_title", "current_time")
            changes, lines = plan_move(current, arguments)
            details = {"booking_id": current.id, "snapshot": snapshot_of(current), "changes": changes,
                       "title": current.title, "date": current.date, "time": current.time}
            understood = commands.understood_move(
                {"title": current.title, "date": current.date, "time": current.time}, lines)
            return remember(member, "move", details, understood, typed)
        if name == "cancel_booking":
            current = target_booking(member, arguments, "date", "title", "time")
            details = {"booking_id": current.id, "snapshot": snapshot_of(current), "title": current.title,
                       "date": current.date, "time": current.time,
                       "members": list(current.members), "things": list(current.things)}
            return remember(member, "cancel", details, commands.understood_cancel(details), typed)
        raise commands.Unclear(commands.refusal_text("The agent picked something it cannot do"))

    @app.post("/commands", response_model=CommandAnswer, responses={
        401: {"description": "Not signed in."},
        422: {"description": "The command is empty or longer than the limit."},
        503: {"description": "The agent could not be reached, or the command could not be prepared. Nothing was sent."},
    })
    def command(body: CommandIn, member: Member = Depends(signed_in)) -> CommandAnswer | JSONResponse:
        typed = body.text
        if body.proposal is not None:
            # A correction goes to the model as the Member's own words: what they asked for, then the change.
            typed = f"{waiting_proposal(body.proposal, member).typed}\nCorrection: {body.text}"
            if len(typed) > 4 * commands.COMMAND_LIMIT:
                return CommandAnswer(answer=commands.refusal_text("Too many changes. Cancel and say it all again"),
                                     refused=True)
        with connect() as db:
            members = [(row["id"], row["name"]) for row in db.execute(f"SELECT id, name FROM {MEMBERS}").fetchall()]
            things = [row["name"] for row in db.execute(f"SELECT name FROM {THINGS}").fetchall()]
        try:
            masked = commands.mask(typed, members, things, me=(member.id, member.name))
        except commands.MaskingFailed:
            return unavailable("The command could not be prepared for the agent")
        request = commands.request_body(command_model, masked.text, datetime.date.today(), masked.me)
        try:
            reply = call_router(request)
        except Exception:  # any failure to get a reply is the same to the Member
            reply = None
        if tracer is not None:  # the masked request and the masked reply, and nothing else
            tracer.record(input=request["messages"], output=reply, error=reply is None, model=command_model)
        if reply is None:
            return unavailable("The agent is not available right now")
        try:
            name, arguments = commands.parse_reply(reply)
            answer = handle_command(member, name, arguments, masked, typed)
            if body.proposal is not None and answer.proposal is not None:
                # The new proposal takes the old one's place. If the old one was used meanwhile, the new one goes too.
                with proposals_lock:
                    if proposals.pop(body.proposal, None) is None:
                        del proposals[answer.proposal.id]
                        return CommandAnswer(answer=commands.refusal_text("That proposal was already used"), refused=True)
            return answer
        except commands.Unclear as unclear:
            return CommandAnswer(answer=unclear.message, refused=True)
        except Exception:  # an odd reply must never be a server error; nothing has been written by now
            return CommandAnswer(answer=commands.refusal_text("The agent's answer could not be used"), refused=True)

    @app.post("/commands/{proposal_id}/confirm", response_model=CommandAnswer, responses={
        401: {"description": "Not signed in."},
        403: {"description": "Not a member of the booking and not the one who made it."},
        404: {"description": "No such proposal, it has expired, or it was already used; or no such booking."},
        409: {"description": "A shared member or thing is busy in an overlapping booking, or the booking changed since."},
        422: {"description": "The booking as it would be is not valid, so nothing changed."},
    })
    def confirm_command(proposal_id: str, member: Member = Depends(signed_in)) -> CommandAnswer | JSONResponse:
        held = take_proposal(proposal_id, member)
        try:
            if held.action == "create":
                outcome = place_booking(member, NewBooking.model_validate(held.payload))
            elif held.action == "move":
                outcome = revise_booking(member, held.payload["booking_id"],
                                         BookingChanges.model_validate(held.payload["changes"]),
                                         expected=held.payload["snapshot"])
            else:
                cancel_for(member, held.payload["booking_id"], expected=held.payload["snapshot"])
                outcome = None
        except HTTPException as error:
            return refused(error.status_code, error.detail)
        if isinstance(outcome, JSONResponse):
            return refused(outcome.status_code, refusal_reason(outcome))
        if held.action == "cancel":
            return CommandAnswer(answer=(f"Cancelled '{held.payload['title']}' on "
                                         f"{commands.day_text(held.payload['date'])} at {held.payload['time']}."))
        verb = "Booked" if held.action == "create" else "Changed"
        return CommandAnswer(answer=f"{verb} '{outcome.title}' on {commands.day_text(outcome.date)} at {outcome.time}.")

    @app.post("/commands/{proposal_id}/cancel", response_model=CommandAnswer, responses={
        401: {"description": "Not signed in."},
        404: {"description": "No such proposal, or it has expired."},
    })
    def cancel_command(proposal_id: str, member: Member = Depends(signed_in)) -> CommandAnswer:
        take_proposal(proposal_id, member)
        return CommandAnswer(answer=f"Cancelled. {commands.NOTHING_CHANGED}")

    @app.post("/transcribe", responses={
        401: {"description": "Not signed in."},
        413: {"description": "The recording is larger than the limit."},
        415: {"description": "The body is not audio."},
        422: {"description": "The recording is empty, cannot be read, or is longer than the limit."},
        503: {"description": "Speech is not set up on this laptop, or could not be done right now."},
    })
    async def transcribe_recording(request: Request, member: Member = Depends(signed_in)) -> JSONResponse:
        """The raw recording a phone browser made. It is turned into text here and nowhere else; it is not kept."""
        too_large = JSONResponse(status_code=413, content={
            "detail": f"The recording is too large. The limit is {speech.MAX_AUDIO_BYTES // (1024 * 1024)} MB."})
        media = request.headers.get("content-type", "").split(";")[0].strip().lower()
        if not media.startswith("audio/"):
            return JSONResponse(status_code=415, content={
                "detail": "Send the recording as audio, for example audio/webm or audio/mp4."})
        if not admission.enter():  # one being transcribed and one waiting: a third is refused without waiting
            return JSONResponse(status_code=503, content={
                "detail": "Speech is busy with two recordings. Try again in a moment."})
        try:
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > speech.MAX_AUDIO_BYTES:
                return too_large
            data = bytearray()
            async for chunk in request.stream():
                data.extend(chunk)
                if len(data) > speech.MAX_AUDIO_BYTES:
                    return too_large
            if not data:
                return JSONResponse(status_code=422, content={"detail": "The recording is empty. Try again."})
            try:
                text = await run_in_threadpool(transcribe, bytes(data))
            except (speech.RecordingUnreadable, speech.RecordingTooLong) as problem:
                return JSONResponse(status_code=422, content={"detail": str(problem)})
            except speech.SpeechUnavailable as problem:
                return JSONResponse(status_code=503, content={"detail": str(problem)})
            except Exception:  # never log or show what went wrong inside: it could hold the recording
                return JSONResponse(status_code=503, content={
                    "detail": "Speech could not be done right now. Try again, or type the command."})
        finally:
            admission.leave()
        return JSONResponse(content={"text": text})

    @app.get("/speech", responses={401: {"description": "Not signed in."}})
    def speech_available(member: Member = Depends(signed_in)) -> JSONResponse:
        """Whether this laptop can speak replies itself."""
        return JSONResponse(content={"available": speaker.available()})

    @app.post("/speech", response_class=Response, responses={
        200: {"content": {"audio/wav": {}}},
        401: {"description": "Not signed in."},
        503: {"description": "The laptop's voice is not set up, or is busy."},
    })
    def speak_reply(body: SpeechIn, member: Member = Depends(signed_in)) -> Response:
        """A reply as sound, made on this laptop. Neither the text nor the sound is kept."""
        if not speaking.enter():
            return JSONResponse(status_code=503, content={"detail": "The laptop's voice is busy."})
        try:
            sound = speaker(body.text)
        except speech.SpeechUnavailable as problem:
            return JSONResponse(status_code=503, content={"detail": str(problem)})
        finally:
            speaking.leave()
        return Response(content=sound, media_type="audio/wav", headers={"Cache-Control": "no-store"})

    @app.get("/ca.crt", include_in_schema=False, responses={404: {"description": "No certificate made yet."}})
    def ca_certificate() -> Response:
        """The certificate authority that phones trust, and nothing else from the tls folder."""
        path = tls_folder / "ca.crt"
        if not path.is_file():
            return JSONResponse(status_code=404, content={
                "detail": "No certificate yet. Run make_certificate.sh on this laptop first."})
        return FileResponse(path, media_type="application/x-x509-ca-cert")

    # The week view: plain files from static/, served from this origin only, with the same strict policy as the
    # admin page. Every booking it shows comes from the routes above, signed in with the Member's cookie.

    @app.get("/", include_in_schema=False)
    def week_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "week.html", media_type="text/html", headers={"Content-Security-Policy": ADMIN_CSP})

    @app.get("/week.js", include_in_schema=False)
    def week_script() -> FileResponse:
        return FileResponse(STATIC_DIR / "week.js", media_type="text/javascript")

    @app.get("/week.css", include_in_schema=False)
    def week_style() -> FileResponse:
        return FileResponse(STATIC_DIR / "week.css", media_type="text/css")

    # The week view's font, served from here so the page loads nothing from outside (SIL licence in static/fonts/).
    def font_route(name: str) -> None:
        @app.get(f"/fonts/{name}.woff2", include_in_schema=False)
        def font() -> FileResponse:
            return FileResponse(STATIC_DIR / "fonts" / f"{name}.woff2", media_type="font/woff2")

    for name in ("bricolage-grotesque-latin-wght-normal", "bricolage-grotesque-latin-ext-wght-normal"):
        font_route(name)

    # The admin panel. Its own cookie and its own sessions: a Member's session opens none of it, and an
    # admin session signs in to no Member route.

    def admin_signed_in(request: Request) -> None:
        token = request.cookies.get(ADMIN_COOKIE)
        if token:
            with connect() as db:
                row = db.execute(
                    "SELECT 1 FROM admin_sessions WHERE token_hash = ? AND credential = ?",
                    (token_digest(token), credential),
                ).fetchone()
            if row is not None:
                return
        raise HTTPException(status_code=401, detail="Sign in to the admin panel first.")

    @app.get("/admin", include_in_schema=False)
    def admin_page() -> FileResponse:
        return FileResponse(STATIC_DIR / "admin.html", headers={"Content-Security-Policy": ADMIN_CSP})

    app.mount("/admin/static", StaticFiles(directory=STATIC_DIR, check_dir=False), name="admin-static")

    @app.post("/admin/login", response_model=AdminSignedIn, responses={
        401: {"description": "Wrong username or password."},
        429: {"description": "Too many wrong passwords; wait and try again."},
    })
    def admin_login(login: AdminLogin, request: Request, response: Response) -> AdminSignedIn | JSONResponse:
        now = clock()
        forget_expired(now)
        attempt, wait = start_attempt(ADMIN_KEY, now)
        if attempt is None:
            return JSONResponse(
                status_code=429,
                content={"detail": "Too many wrong passwords. Wait a few minutes and try again."},
                headers={"Retry-After": str(wait)},
            )
        # Both are compared, so the username check does not finish sooner than the password one.
        user_ok = hmac.compare_digest(login.username.encode(), admin_user.encode())
        password_ok = hmac.compare_digest(login.password.encode(), admin_password.encode())
        matched = user_ok and password_ok
        finish_attempt(ADMIN_KEY, attempt, clock(), matched)
        if not matched:
            return JSONResponse(status_code=401, content={"detail": "Wrong username or password."})

        token = secrets.token_urlsafe(32)
        with connect() as db:
            db.execute(
                "INSERT INTO admin_sessions (token_hash, credential) VALUES (?, ?)", (token_digest(token), credential)
            )
        response.set_cookie(
            ADMIN_COOKIE, token, httponly=True, samesite="strict", secure=request.url.scheme == "https",
        )
        return AdminSignedIn(signed_in=True)

    @app.post("/admin/logout", status_code=204)
    def admin_logout(request: Request) -> Response:
        token = request.cookies.get(ADMIN_COOKIE)
        if token:
            with connect() as db:
                db.execute("DELETE FROM admin_sessions WHERE token_hash = ?", (token_digest(token),))
        reply = Response(status_code=204)
        reply.delete_cookie(ADMIN_COOKIE, path="/", httponly=True, samesite="strict",
                            secure=request.url.scheme == "https")
        return reply

    @app.get("/admin/api/members", response_model=list[AdminMember],
             responses={401: {"description": "Not signed in to the admin panel."}},
             dependencies=[Depends(admin_signed_in)])
    def admin_list_members() -> list[AdminMember]:
        with connect() as db:
            rows = db.execute(
                f"SELECT id, name, pin_hash FROM {MEMBERS} WHERE removed = 0 ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [AdminMember(id=row["id"], name=row["name"], has_pin=row["pin_hash"] is not None) for row in rows]

    @app.post("/admin/api/members", status_code=201, response_model=AdminMember,
              responses={401: {"description": "Not signed in to the admin panel."},
                         409: {"description": "That name is already on the list."}},
              dependencies=[Depends(admin_signed_in)])
    def admin_add_member(body: AdminName) -> AdminMember | JSONResponse:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the check and the insert see the same names
            if name_taken(db, MEMBERS, body.name):
                return name_conflict(body.name)
            cursor = db.execute(f"INSERT INTO {MEMBERS} (name) VALUES (?)", (body.name,))
        return AdminMember(id=cursor.lastrowid, name=body.name, has_pin=False)

    @app.patch("/admin/api/members/{member_id}", response_model=AdminMember,
               responses={401: {"description": "Not signed in to the admin panel."},
                          404: {"description": "No such member."},
                          409: {"description": "That name is already on the list."}},
               dependencies=[Depends(admin_signed_in)])
    def admin_rename_member(member_id: RowId, body: AdminName) -> AdminMember | JSONResponse:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            row = live_row(db, MEMBERS, member_id)
            if row is None:
                return no_such("member")
            if name_taken(db, MEMBERS, body.name, ignore=member_id):
                return name_conflict(body.name)
            db.execute(f"UPDATE {MEMBERS} SET name = ? WHERE id = ?", (body.name, member_id))
            pin_set = db.execute("SELECT pin_hash FROM members WHERE id = ?", (member_id,)).fetchone()["pin_hash"]
        return AdminMember(id=member_id, name=body.name, has_pin=pin_set is not None)

    @app.put("/admin/api/members/{member_id}/pin", status_code=204, response_model=None,
             responses={401: {"description": "Not signed in to the admin panel."},
                        404: {"description": "No such member."},
                        422: {"description": "The PIN is not 4 to 8 digits."}},
             dependencies=[Depends(admin_signed_in)])
    def admin_set_pin(member_id: RowId, body: AdminPin) -> Response | JSONResponse:
        """Sets the Member's PIN, ends their sessions and clears any lock on them."""
        salt = secrets.token_bytes(16)
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the booking check and the write see the same bookings
            row = live_row(db, MEMBERS, member_id)
            if row is None:
                return no_such("member")
            db.execute(
                f"UPDATE {MEMBERS} SET pin_salt = ?, pin_hash = ? WHERE id = ?",
                (salt.hex(), hash_pin(body.pin, salt), member_id),
            )
            db.execute("DELETE FROM sessions WHERE member_id = ?", (member_id,))
        with failures_lock:
            failures.pop(member_key(row["name"]), None)
        return Response(status_code=204)

    @app.delete("/admin/api/members/{member_id}", status_code=204, response_model=None,
                responses={401: {"description": "Not signed in to the admin panel."},
                           404: {"description": "No such member."},
                           409: {"description": "The member is in or made a booking today or later."}},
                dependencies=[Depends(admin_signed_in)])
    def admin_remove_member(member_id: RowId) -> Response | JSONResponse:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the booking check and the removal see the same bookings
            row = live_row(db, MEMBERS, member_id)
            if row is None:
                return no_such("member")
            if upcoming_booking_with(db, BOOKING_MEMBERS, member_id) or db.execute(
                "SELECT 1 FROM bookings WHERE made_by_id = ? AND date >= ?", (member_id, today())
            ).fetchone():
                return in_upcoming_booking(row["name"])
            db.execute(f"UPDATE {MEMBERS} SET removed = 1 WHERE id = ?", (member_id,))
            db.execute("DELETE FROM sessions WHERE member_id = ?", (member_id,))
        return Response(status_code=204)

    @app.get("/admin/api/things", response_model=list[AdminThing],
             responses={401: {"description": "Not signed in to the admin panel."}},
             dependencies=[Depends(admin_signed_in)])
    def admin_list_things() -> list[AdminThing]:
        with connect() as db:
            rows = db.execute(
                f"SELECT id, name FROM {THINGS} WHERE removed = 0 ORDER BY name COLLATE NOCASE"
            ).fetchall()
        return [AdminThing(id=row["id"], name=row["name"]) for row in rows]

    @app.post("/admin/api/things", status_code=201, response_model=AdminThing,
              responses={401: {"description": "Not signed in to the admin panel."},
                         409: {"description": "That name is already on the list."}},
              dependencies=[Depends(admin_signed_in)])
    def admin_add_thing(body: AdminName) -> AdminThing | JSONResponse:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the check and the insert see the same names
            if name_taken(db, THINGS, body.name):
                return name_conflict(body.name)
            cursor = db.execute(f"INSERT INTO {THINGS} (name) VALUES (?)", (body.name,))
        return AdminThing(id=cursor.lastrowid, name=body.name)

    @app.patch("/admin/api/things/{thing_id}", response_model=AdminThing,
               responses={401: {"description": "Not signed in to the admin panel."},
                          404: {"description": "No such thing."},
                          409: {"description": "That name is already on the list."}},
               dependencies=[Depends(admin_signed_in)])
    def admin_rename_thing(thing_id: RowId, body: AdminName) -> AdminThing | JSONResponse:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")
            if live_row(db, THINGS, thing_id) is None:
                return no_such("thing")
            if name_taken(db, THINGS, body.name, ignore=thing_id):
                return name_conflict(body.name)
            db.execute(f"UPDATE {THINGS} SET name = ? WHERE id = ?", (body.name, thing_id))
        return AdminThing(id=thing_id, name=body.name)

    @app.delete("/admin/api/things/{thing_id}", status_code=204, response_model=None,
                responses={401: {"description": "Not signed in to the admin panel."},
                           404: {"description": "No such thing."},
                           409: {"description": "The thing is in a booking today or later."}},
                dependencies=[Depends(admin_signed_in)])
    def admin_remove_thing(thing_id: RowId) -> Response | JSONResponse:
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the booking check and the removal see the same bookings
            row = live_row(db, THINGS, thing_id)
            if row is None:
                return no_such("thing")
            if upcoming_booking_with(db, BOOKING_THINGS, thing_id):
                return in_upcoming_booking(row["name"])
            db.execute(f"UPDATE {THINGS} SET removed = 1 WHERE id = ?", (thing_id,))
        return Response(status_code=204)

    return app


MEMBERS, THINGS = "members", "things"
BOOKING_MEMBERS, BOOKING_THINGS = "booking_members", "booking_things"


def name_key(name: str) -> str:
    """The form in which names are compared: casefolded, so case does not matter in any alphabet."""
    return name.casefold()


def member_key(name: str) -> str:
    """The key a Member's wrong PINs are counted under; the admin password has its own (ADMIN_KEY)."""
    return f"member:{name.casefold()}"


def today() -> str:
    """The server's local date, as the Day column stores it."""
    return datetime.date.today().isoformat()


def live_row(db, table: str, item_id: int):
    """The row of a Member or Thing that has not been removed, or None."""
    return db.execute(f"SELECT id, name FROM {table} WHERE id = ? AND removed = 0", (item_id,)).fetchone()


def live_rows(db, table: str):
    """The Members or Things not removed. Names are compared in Python, by name_key."""
    return db.execute(f"SELECT * FROM {table} WHERE removed = 0 ORDER BY id").fetchall()


def find_live(db, table: str, name: str):
    """The live row whose name is the same as ``name`` in every alphabet, or None."""
    return next((row for row in live_rows(db, table) if name_key(row["name"]) == name_key(name)), None)


def name_taken(db, table: str, name: str, ignore: int | None = None) -> bool:
    """Whether a live Member or Thing already has this name, in any case, other than the one ``ignore``."""
    other = find_live(db, table, name)
    return other is not None and other["id"] != ignore


def upcoming_booking_with(db, link_table: str, item_id: int) -> bool:
    """Whether a Member or Thing is in a booking today or later."""
    return db.execute(
        f"SELECT 1 FROM {link_table} l JOIN bookings b ON b.id = l.booking_id WHERE l.item_id = ? AND b.date >= ?",
        (item_id, today()),
    ).fetchone() is not None


def no_such(kind: str) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": f"No such {kind}."})


def name_conflict(name: str) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": f"{name} is already on the list."})


def in_upcoming_booking(name: str) -> JSONResponse:
    """The 409 for removing someone who is still needed: a booking today or later names them, or they made one."""
    return JSONResponse(status_code=409, content={
        "detail": f"{name} is in a booking today or later, or made one, so cannot be removed. "
                  "Move or cancel those bookings first.",
    })


def lookup(db, table: str, names: list[str]):
    """The ids and stored spellings of the names, each once, in stored order.

    Returns (found, None), or (None, first name that is not known). Removed names are not known.
    """
    found = {}
    for name in names:
        row = find_live(db, table, name)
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


def invalid_body(error: ValidationError) -> JSONResponse:
    """422 for a change whose resulting booking breaks the rules a new booking must follow."""
    detail = [{"type": problem["type"], "loc": ["body", *problem["loc"]], "msg": problem["msg"]} for problem in error.errors()]
    return JSONResponse(status_code=422, content={"detail": detail})


def clash_for(db, date: str, time: str, duration: int, member_ids: dict, thing_ids: dict, ignore: int | None = None):
    """The 409 for the first booking that shares a Member or Thing and overlaps this one, or None.

    ``ignore`` is the id of the booking being changed, so it never clashes with itself.
    """
    start = minutes_of(time)
    existing = db.execute(
        "SELECT b.id, b.time, b.duration, b.title, m.name AS made_by FROM bookings b "
        "JOIN members m ON m.id = b.made_by_id WHERE b.date = ? ORDER BY b.time, b.id",
        (date,),
    ).fetchall()
    for other in existing:
        if other["id"] == ignore:
            continue
        other_start = minutes_of(other["time"])
        if other_start < start + duration and start < other_start + other["duration"]:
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
    return None


def attach_items(db, booking_id: int, member_ids: dict, thing_ids: dict) -> None:
    db.executemany(
        f"INSERT INTO {BOOKING_MEMBERS} (booking_id, item_id) VALUES (?, ?)",
        [(booking_id, item_id) for item_id in member_ids],
    )
    db.executemany(
        f"INSERT INTO {BOOKING_THINGS} (booking_id, item_id) VALUES (?, ?)",
        [(booking_id, item_id) for item_id in thing_ids],
    )


def remove_booking(db, booking_id: int) -> None:
    db.execute(f"DELETE FROM {BOOKING_MEMBERS} WHERE booking_id = ?", (booking_id,))
    db.execute(f"DELETE FROM {BOOKING_THINGS} WHERE booking_id = ?", (booking_id,))
    db.execute("DELETE FROM bookings WHERE id = ?", (booking_id,))


def booking_row(db, booking_id: int):
    return db.execute(
        "SELECT b.id, b.date, b.time, b.title, b.duration, b.made_by_id, m.name AS made_by FROM bookings b "
        "JOIN members m ON m.id = b.made_by_id WHERE b.id = ?",
        (booking_id,),
    ).fetchone()


def booking_for(db, booking_id: int, actor: Member):
    """The booking's row, members and things, if the actor may act on it: a Member of it, or the one who made it.

    Raises 404 for an unknown booking and 403 for anyone else.
    """
    row = booking_row(db, booking_id)
    if row is None:
        raise HTTPException(status_code=404, detail="No such booking.")
    members, things = attached(db, booking_id)
    if actor.id not in members and actor.id != row["made_by_id"]:
        raise HTTPException(status_code=403, detail="Only a member of this booking or the one who made it can do that.")
    return row, members, things


def booking_view(db, booking_id: int) -> Booking:
    row = booking_row(db, booking_id)
    members, things = attached(db, booking_id)
    return Booking(
        id=row["id"], date=row["date"], time=row["time"], title=row["title"], duration=row["duration"],
        members=list(members.values()), things=list(things.values()), made_by=row["made_by"],
    )


CHANGED_SINCE = "The Booking changed since you asked. Ask again"


def snapshot_now(current, members: dict, things: dict) -> dict:
    """A Booking as a command proposal remembers it: what a confirm must still find before it changes anything."""
    return {
        "date": current["date"], "time": current["time"], "title": current["title"],
        "duration": current["duration"], "members": sorted(members.values()), "things": sorted(things.values()),
    }


def describe(title: str, date: str, time: str) -> str:
    return f"'{title}' on {date} at {time}"


def involved(members: dict, current) -> set[int]:
    """The Members a notice about this booking goes to: its Members and the one who made it."""
    return set(members) | {current["made_by_id"]}


def change_texts(current, old_members: dict, wanted: NewBooking, new_member_ids: dict) -> dict[int, str]:
    """What each affected Member is told about a change, by member id (the actor's name is added on send).

    A removed Member is told they were removed; an added one, that they were added; the moved date and time
    name the old ones; everyone else gets the change itself.
    """
    before, after = set(old_members), set(new_member_ids)
    moved = (current["date"], current["time"]) != (wanted.date, wanted.time)
    if moved:
        general = (f"moved {describe(wanted.title, wanted.date, wanted.time)} "
                   f"from {current['date']} at {current['time']}.")
    else:
        general = f"changed {describe(wanted.title, wanted.date, wanted.time)}."
    texts = {}
    for member_id in before | after | {current["made_by_id"]}:
        if member_id in before and member_id not in after:
            texts[member_id] = f"removed you from {describe(current['title'], current['date'], current['time'])}."
        elif member_id in after and member_id not in before:
            texts[member_id] = f"added you to {describe(wanted.title, wanted.date, wanted.time)}."
        else:
            texts[member_id] = general
    return texts


def notify(db, actor: Member, texts: dict[int, str]) -> None:
    """A notice to each Member in ``texts`` except the one who acted. The text follows the actor's name."""
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")
    db.executemany(
        "INSERT INTO notices (member_id, text, created_at, read) VALUES (?, ?, ?, 0)",
        [(member_id, f"{actor.name} {text}", now) for member_id, text in sorted(texts.items()) if member_id != actor.id],
    )


def notify_all(db, actor: Member, member_ids, text: str) -> None:
    """The same notice to each of these Members, except the one who acted."""
    notify(db, actor, {member_id: text for member_id in member_ids})
