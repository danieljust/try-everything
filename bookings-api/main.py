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


class NewBooking(BaseModel):
    date: Date
    time: Time
    title: Title
    duration: Duration = DEFAULT_DURATION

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


class ClashingBooking(BaseModel):
    id: int
    time: str
    duration: int
    title: str


class Clash(BaseModel):
    """The 409 body: the booking that is already there."""

    detail: str
    clashing_booking: ClashingBooking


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
        responses={409: {"model": Clash, "description": "Overlaps an existing booking on the same day."}},
    )
    def create_booking(booking: NewBooking) -> Booking | JSONResponse:
        start = minutes_of(booking.time)
        with connect() as db:
            db.execute("BEGIN IMMEDIATE")  # the overlap check and the insert see the same bookings
            existing = db.execute(
                "SELECT id, time, duration, title FROM bookings WHERE date = ? ORDER BY time, id",
                (booking.date,),
            ).fetchall()
            for other in existing:
                other_start = minutes_of(other["time"])
                if other_start < start + booking.duration and start < other_start + other["duration"]:
                    clash = {key: other[key] for key in ("id", "time", "duration", "title")}
                    return JSONResponse(status_code=409, content=Clash(
                        detail="This overlaps an existing booking.", clashing_booking=clash,
                    ).model_dump())
            cursor = db.execute(
                "INSERT INTO bookings (date, time, title, duration) VALUES (?, ?, ?, ?)",
                (booking.date, booking.time, booking.title, booking.duration),
            )
        return Booking(id=cursor.lastrowid, **booking.model_dump())

    @app.get("/bookings")
    def list_bookings(date: Annotated[Date, Query()]) -> list[Booking]:
        with connect() as db:
            rows = db.execute(
                "SELECT id, date, time, title, duration FROM bookings WHERE date = ? ORDER BY time, id", (date,)
            ).fetchall()
        return [Booking(**row) for row in rows]

    return app
