import json
import socket

import pytest

from voice import run_tool

LUNCH = {"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan"}


def test_booking_posts_to_the_backend_and_reports_what_was_saved(backend):
    backend.status, backend.reply = 201, {"id": 7, **LUNCH}

    result = run_tool("add_calendar_event", json.dumps(LUNCH))

    assert backend.requests == [("POST", "/bookings", LUNCH)]
    assert result == "Booked: 2026-12-24 12:00 Lunch with Stefan (id 7)"


def test_listing_asks_the_backend_for_that_day_and_reads_the_bookings_in_order(backend):
    backend.reply = [
        {"id": 2, "date": "2026-12-24", "time": "09:00", "title": "Standup"},
        {"id": 1, **LUNCH},
    ]

    result = run_tool("list_bookings", '{"date": "2026-12-24"}')

    assert backend.requests == [("GET", "/bookings?date=2026-12-24", None)]
    assert result == "Bookings on 2026-12-24: 09:00 Standup; 12:00 Lunch with Stefan"


def test_listing_an_empty_day_says_so(backend):
    backend.reply = []

    assert run_tool("list_bookings", '{"date": "2026-12-25"}') == "No bookings on 2026-12-25."


CALLS = [("add_calendar_event", json.dumps(LUNCH)), ("list_bookings", '{"date": "2026-12-24"}')]


@pytest.mark.parametrize("tool, arguments", CALLS)
def test_a_rejected_request_is_reported_with_the_backends_reason(backend, tool, arguments):
    backend.status = 422
    backend.reply = {"detail": [{"loc": ["body", "time"], "msg": "String should match pattern"}]}

    result = run_tool(tool, arguments)

    assert result == "Error: the bookings service rejected the request (422): time: String should match pattern"


@pytest.mark.parametrize("tool, arguments", CALLS)
def test_a_backend_that_is_not_running_is_reported(monkeypatch, tool, arguments):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setenv("BOOKINGS_API_URL", f"http://127.0.0.1:{port}")  # nothing is listening there now

    result = run_tool(tool, arguments)

    assert result.startswith("Error: can't reach the bookings service")


UNSURE = "the booking may or may not have been saved. Check with list_bookings before trying again."


def test_a_listing_that_is_too_slow_is_reported(backend, monkeypatch):
    monkeypatch.setattr("voice.BOOKINGS_TIMEOUT", 0.2)
    backend.delay = 0.6

    assert run_tool(*CALLS[1]).startswith("Error: can't reach the bookings service")


def test_a_booking_that_times_out_is_not_reported_as_unsaved(backend, monkeypatch):
    monkeypatch.setattr("voice.BOOKINGS_TIMEOUT", 0.2)
    backend.delay = 0.6

    result = run_tool(*CALLS[0])

    assert result.startswith("Error:") and result.endswith(UNSURE)


@pytest.mark.parametrize("status, reply", [(500, {}), (201, {"something": "else"})])
def test_a_booking_with_a_failed_or_odd_reply_may_have_been_saved(backend, status, reply):
    backend.status, backend.reply = status, reply

    result = run_tool(*CALLS[0])

    assert result.startswith("Error:") and result.endswith(UNSURE)


def test_a_server_failure_is_not_blamed_on_the_request(backend):
    backend.status, backend.reply = 500, {}

    result = run_tool(*CALLS[1])

    assert result.startswith("Error: the bookings service failed (500)")


@pytest.mark.parametrize("reply", [{}, "", {"detail": "x"}, None])
def test_a_listing_reply_that_is_not_a_list_is_an_error_not_an_empty_day(backend, reply):
    backend.reply = reply

    assert run_tool(*CALLS[1]).startswith("Error:")


@pytest.mark.parametrize("status", [200, 422])
def test_a_reply_that_is_cut_short_is_an_error_not_a_crash(backend, status):
    backend.status, backend.cut_short = status, True

    assert run_tool(*CALLS[1]).startswith("Error:")


def test_an_empty_address_setting_means_the_default(backend, monkeypatch):
    monkeypatch.setattr("voice.DEFAULT_BOOKINGS_API_URL", backend.url)
    monkeypatch.setenv("BOOKINGS_API_URL", "")

    assert run_tool(*CALLS[1]).startswith("No bookings")


def test_an_unexpected_reply_is_an_error_not_a_crash(backend):
    backend.status, backend.reply = 201, {"something": "else"}

    assert run_tool("add_calendar_event", json.dumps(LUNCH)).startswith("Error:")
