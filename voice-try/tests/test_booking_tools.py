import json
import socket

import pytest

from voice import TOOL_SCHEMAS, TOOLS, run_tool

LUNCH = {"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan"}
LUNCH_SAVED = {"id": 7, "duration": 30, "members": ["Alice"], "things": [], **LUNCH}


def test_booking_posts_to_the_backend_and_reports_what_was_saved(backend):
    backend.status, backend.reply = 201, LUNCH_SAVED

    result = run_tool("add_booking", json.dumps(LUNCH))

    assert backend.requests == [("POST", "/bookings", {**LUNCH, "members": ["Alice"]})]
    assert result == (
        "Booked: 2026-12-24 12:00 Lunch with Stefan (30 minutes, id 7). Members: Alice. Things: none."
    )


def test_the_reply_to_a_booking_names_its_members_and_things(backend):
    backend.status = 201
    backend.reply = {"id": 7, "duration": 30, "members": ["Alice", "Bob"], "things": ["car"], **LUNCH}

    result = run_tool("add_booking", json.dumps(LUNCH))

    assert result == (
        "Booked: 2026-12-24 12:00 Lunch with Stefan (30 minutes, id 7). Members: Alice and Bob. Things: car."
    )


def test_a_duration_in_minutes_is_sent_to_the_backend(backend):
    backend.status, backend.reply = 201, {"id": 8, "duration": 60, "members": ["Alice"], "things": [], **LUNCH}
    arguments = json.dumps({**LUNCH, "duration": 60})

    result = run_tool("add_booking", arguments)

    assert backend.requests == [("POST", "/bookings", {**LUNCH, "duration": 60, "members": ["Alice"]})]
    assert result == "Booked: 2026-12-24 12:00 Lunch with Stefan (60 minutes, id 8). Members: Alice. Things: none."


def test_a_whole_day_is_booked_as_midnight_for_1440_minutes(backend):
    whole_day = {"date": "2026-12-24", "time": "00:00", "title": "Travel to Paris", "duration": 1440}
    backend.status, backend.reply = 201, {"id": 9, "members": ["Alice"], "things": [], **whole_day}

    result = run_tool("add_booking", json.dumps(whole_day))

    assert backend.requests == [("POST", "/bookings", {**whole_day, "members": ["Alice"]})]
    assert result == "Booked: 2026-12-24 00:00 Travel to Paris (1440 minutes, id 9). Members: Alice. Things: none."


def test_the_tool_is_named_add_booking_and_the_old_name_is_gone(backend):
    assert "add_booking" in TOOLS
    assert "add_calendar_event" not in TOOLS

    assert run_tool("add_calendar_event", json.dumps(LUNCH)) == "Error: unknown tool add_calendar_event"
    assert backend.requests == []


def test_the_tool_description_says_it_books_for_this_app_only_and_not_things_or_others():
    (schema,) = [s["function"] for s in TOOL_SCHEMAS if s["function"]["name"] == "add_booking"]

    assert "this app's own member" in schema["description"]
    assert "cannot" in schema["description"] and "things" in schema["description"]
    assert "other" in schema["description"]


def test_the_tool_description_tells_the_model_about_duration_and_all_day():
    (schema,) = [s["function"] for s in TOOL_SCHEMAS if s["function"]["name"] == "add_booking"]

    assert "duration" in schema["parameters"]["properties"]
    assert "duration" not in schema["parameters"]["required"]
    assert "minutes" in schema["parameters"]["properties"]["duration"]["description"]
    assert "all day" in schema["description"] and "00:00" in schema["description"] and "1440" in schema["description"]


def test_listing_asks_the_backend_for_that_day_and_reads_the_bookings_in_order(backend):
    backend.reply = [
        {"id": 2, "date": "2026-12-24", "time": "09:00", "title": "Standup", "duration": 30,
         "members": ["Alice"], "things": []},
        {"id": 1, **LUNCH, "duration": 60, "members": ["Alice", "Bob"], "things": ["car", "PS5"]},
    ]

    result = run_tool("list_bookings", '{"date": "2026-12-24"}')

    assert backend.requests == [("GET", "/bookings?dayFrom=2026-12-24&dayTo=2026-12-24", None)]
    assert result == (
        "Bookings on 2026-12-24: 09:00 Standup (30 minutes; members: Alice; things: none); "
        "12:00 Lunch with Stefan (60 minutes; members: Alice and Bob; things: car and PS5)"
    )


def test_a_listing_reply_without_members_and_things_is_an_error(backend):
    backend.reply = [{"id": 1, **LUNCH, "duration": 60}]

    assert run_tool(*CALLS[1]).startswith("Error:")


def test_listing_an_empty_day_says_so(backend):
    backend.reply = []

    assert run_tool("list_bookings", '{"date": "2026-12-25"}') == "No bookings on 2026-12-25."


CALLS = [("add_booking", json.dumps(LUNCH)), ("list_bookings", '{"date": "2026-12-24"}')]


@pytest.mark.parametrize("tool, arguments", CALLS)
def test_a_rejected_request_is_reported_with_the_backends_reason(backend, tool, arguments):
    backend.status = 422
    backend.reply = {"detail": [{"loc": ["body", "time"], "msg": "String should match pattern"}]}

    result = run_tool(tool, arguments)

    assert result == "Error: the bookings service rejected the request (422): time: String should match pattern"


def test_a_booking_that_clashes_is_returned_as_text_naming_the_clashing_booking(backend):
    backend.status = 409
    backend.reply = {
        "detail": "A member or thing you asked for is busy in an overlapping booking.",
        "clashing_booking": {
            "id": 3, "time": "11:30", "duration": 60, "title": "Dentist", "members": ["Alice"], "things": ["car"],
        },
        "busy": ["Alice", "car"],
    }

    result = run_tool("add_booking", json.dumps(LUNCH))

    assert result == (
        "Error: clashes with Dentist at 11:30 for 60 minutes (id 3), busy: Alice, car, so nothing was booked."
    )


def test_a_clash_is_not_retried(backend):
    backend.status = 409
    backend.reply = {
        "detail": "A member or thing you asked for is busy in an overlapping booking.",
        "clashing_booking": {
            "id": 3, "time": "11:30", "duration": 60, "title": "Dentist", "members": ["Alice"], "things": [],
        },
        "busy": ["Alice"],
    }

    run_tool("add_booking", json.dumps(LUNCH))

    assert len(backend.requests) == 1


def test_a_clash_reply_without_the_booking_is_still_an_error_text(backend):
    backend.status, backend.reply = 409, {"detail": "overlap"}

    result = run_tool("add_booking", json.dumps(LUNCH))

    assert result.startswith("Error:") and "rejected the request (409)" in result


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

    assert run_tool("add_booking", json.dumps(LUNCH)).startswith("Error:")


# The member a booking is made for comes from the BOOKINGS_MEMBER setting, not from the model.


def test_a_booking_is_made_for_alice_when_no_member_is_set(backend):
    backend.status, backend.reply = 201, LUNCH_SAVED

    run_tool("add_booking", json.dumps(LUNCH))

    assert backend.requests[0][2]["members"] == ["Alice"]


def test_a_booking_is_made_for_the_member_named_in_the_setting(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_MEMBER", "Bob")
    backend.status, backend.reply = 201, {"id": 7, "duration": 30, **LUNCH, "members": ["Bob"]}

    run_tool("add_booking", json.dumps(LUNCH))

    assert backend.requests[0][2]["members"] == ["Bob"]


def test_an_empty_member_setting_means_alice(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_MEMBER", "")
    backend.status, backend.reply = 201, LUNCH_SAVED

    run_tool("add_booking", json.dumps(LUNCH))

    assert backend.requests[0][2]["members"] == ["Alice"]


def test_the_member_setting_is_read_when_each_booking_is_made(backend, monkeypatch):
    backend.status, backend.reply = 201, LUNCH_SAVED

    run_tool("add_booking", json.dumps(LUNCH))
    monkeypatch.setenv("BOOKINGS_MEMBER", "Bob")
    run_tool("add_booking", json.dumps(LUNCH))

    assert [body["members"] for _, _, body in backend.requests] == [["Alice"], ["Bob"]]


def test_the_booking_tool_still_takes_no_member_argument():
    (schema,) = [s["function"] for s in TOOL_SCHEMAS if s["function"]["name"] == "add_booking"]

    assert set(schema["parameters"]["properties"]) == {"date", "time", "title", "duration"}


def test_a_member_the_backend_does_not_know_is_reported(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_MEMBER", "Carol")
    backend.status = 422
    backend.reply = {"detail": [{"type": "value_error", "loc": ["body", "members"], "msg": "unknown member: Carol"}]}

    result = run_tool("add_booking", json.dumps(LUNCH))

    assert result == "Error: the bookings service rejected the request (422): members: unknown member: Carol"
