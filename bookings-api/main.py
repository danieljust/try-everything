"""Bookings backend: create a booking, list a day's bookings."""

import contextlib
import datetime
import os
import sqlite3
import unicodedata
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Query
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


class ClashingBooking(BaseModel):
    id: int
    time: str
    duration: int
    title: str
    members: list[str]
    things: list[str]


class Clash(BaseModel):
    """The 409 body: the booking that is already there, and who or what is busy."""

    detail: str
    clashing_booking: ClashingBooking
    busy: list[str]


def create_app(db_path: Path | str | None = None) -> FastAPI:
    db_path = Path(db_path or os.environ.get("BOOKINGS_DB") or DEFAULT_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)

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
            "time TEXT NOT NULL, title TEXT NOT NULL, duration INTEGER NOT NULL)"
        )
        for table in (MEMBERS, THINGS):
            db.execute(
                f"CREATE TABLE IF NOT EXISTS {table} ("
                "id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE COLLATE NOCASE)"
            )
        for link in (BOOKING_MEMBERS, BOOKING_THINGS):
            db.execute(
                f"CREATE TABLE IF NOT EXISTS {link} ("
                "booking_id INTEGER NOT NULL REFERENCES bookings(id), "
                "item_id INTEGER NOT NULL, PRIMARY KEY (booking_id, item_id))"
            )
        for table, names in ((MEMBERS, START_MEMBERS), (THINGS, START_THINGS)):
            if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone() is None:
                db.executemany(f"INSERT INTO {table} (name) VALUES (?)", [(name,) for name in names])

    app = FastAPI(title="Bookings")
    origins = os.environ.get("CORS_ORIGINS", DEFAULT_CORS_ORIGINS)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[o.strip() for o in origins.split(",") if o.strip()],
        allow_methods=["GET", "POST"],
        allow_headers=["Content-Type"],
    )

    @app.exception_handler(RequestValidationError)
    def invalid_request(request, error: RequestValidationError):
        # Say which field and why, without echoing the input: a broken character in it can't be sent back.
        detail = [{key: problem[key] for key in ("type", "loc", "msg")} for problem in error.errors()]
        return JSONResponse(status_code=422, content={"detail": detail})

    @app.post(
        "/bookings",
        status_code=201,
        response_model=Booking,
        responses={409: {"model": Clash, "description": "A shared member or thing is busy in an overlapping booking."}},
    )
    def create_booking(booking: NewBooking) -> Booking | JSONResponse:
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
                "SELECT id, time, duration, title FROM bookings WHERE date = ? ORDER BY time, id",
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
                        )
                        return JSONResponse(status_code=409, content=Clash(
                            detail="A member or thing you asked for is busy in an overlapping booking.",
                            clashing_booking=clash, busy=busy,
                        ).model_dump())

            cursor = db.execute(
                "INSERT INTO bookings (date, time, title, duration) VALUES (?, ?, ?, ?)",
                (booking.date, booking.time, booking.title, booking.duration),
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
            members=list(member_ids.values()), things=list(thing_ids.values()),
        )

    @app.get("/bookings")
    def list_bookings(date: Annotated[Date, Query()]) -> list[Booking]:
        with connect() as db:
            rows = db.execute(
                "SELECT id, date, time, title, duration FROM bookings WHERE date = ? ORDER BY time, id", (date,)
            ).fetchall()
            bookings = []
            for row in rows:
                members, things = attached(db, row["id"])
                bookings.append(Booking(
                    **{key: row[key] for key in ("id", "date", "time", "title", "duration")},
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
