import json
import socket
from pathlib import Path

import voice
from voice import run_tool

ENV_EXAMPLE = Path(__file__).parent.parent / ".env.example"

LUNCH = {"date": "2026-12-24", "time": "12:00", "title": "Lunch with Stefan"}
BOOK = ("add_booking", json.dumps(LUNCH))
LIST = ("list_bookings", '{"date": "2026-12-24"}')
SAVED = {"id": 7, "duration": 30, "members": ["Alice"], "things": [], **LUNCH}
UNSURE = "the booking may or may not have been saved. Check with list_bookings before trying again."


def test_the_app_signs_in_with_the_member_and_pin_then_books_with_the_token(backend):
    backend.status, backend.reply = 201, SAVED

    result = run_tool(*BOOK)

    assert backend.logins == [{"member": "Alice", "pin": "1234"}]
    assert backend.authorizations == ["Bearer tok-alice"]
    assert result.startswith("Booked:")


def test_the_member_and_pin_come_from_the_settings(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_MEMBER", "Bob")
    monkeypatch.setenv("BOOKINGS_PIN", "5566")
    backend.status, backend.reply = 201, {**SAVED, "members": ["Bob"]}

    run_tool(*BOOK)

    assert backend.logins == [{"member": "Bob", "pin": "5566"}]
    assert backend.requests[0][2]["members"] == ["Bob"]


def test_an_empty_pin_setting_means_1234(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_PIN", "")
    backend.status, backend.reply = 201, SAVED

    run_tool(*BOOK)

    assert backend.logins == [{"member": "Alice", "pin": "1234"}]


def test_the_token_is_kept_so_later_calls_do_not_sign_in_again(backend):
    backend.status, backend.reply = 201, SAVED

    run_tool(*BOOK)
    run_tool(*BOOK)
    run_tool(*LIST)

    assert len(backend.logins) == 1
    assert backend.authorizations == ["Bearer tok-alice"] * 3


def test_a_listing_signs_in_too(backend):
    backend.reply = []

    assert run_tool(*LIST) == "No bookings on 2026-12-24."
    assert backend.logins and backend.authorizations == ["Bearer tok-alice"]


def test_a_refused_token_signs_in_once_more_and_the_booking_is_retried_once(backend):
    backend.next_statuses, backend.status, backend.reply = [401], 201, SAVED

    result = run_tool(*BOOK)

    assert result.startswith("Booked:")
    assert len(backend.logins) == 2
    assert [path for _, path, _ in backend.requests] == ["/bookings", "/bookings"]


def test_a_second_refusal_is_reported_without_another_round(backend):
    backend.next_statuses, backend.status, backend.reply = [401, 401], 401, {"detail": "Sign in first."}

    result = run_tool(*BOOK)

    assert result.startswith("Error:") and "did not accept the sign-in" in result
    assert len(backend.logins) == 2
    assert len(backend.requests) == 2


def test_a_wrong_pin_is_a_tool_error_with_one_sign_in_and_no_booking(backend):
    backend.login_status, backend.login_reply = 401, {"detail": "Wrong member or PIN."}

    result = run_tool(*BOOK)

    assert result == (
        "Error: the bookings service refused the sign-in as Alice: wrong member or PIN. "
        "Check BOOKINGS_MEMBER and BOOKINGS_PIN in .env."
    )
    assert len(backend.logins) == 1
    assert backend.requests == []


def test_a_wrong_pin_found_during_the_retry_is_reported_not_looped(backend):
    backend.next_statuses, backend.status, backend.reply = [401], 201, SAVED
    backend.next_login_statuses = [200, 401]  # signed in at first, then refused on the second sign-in

    result = run_tool(*BOOK)

    assert result.startswith("Error:") and "wrong member or PIN" in result
    assert len(backend.logins) == 2
    assert len(backend.requests) == 1


def test_a_refused_pin_is_remembered_and_not_sent_to_the_backend_again(backend):
    backend.login_status, backend.login_reply = 401, {"detail": "Wrong member or PIN."}

    first = run_tool(*BOOK)
    second = run_tool(*BOOK)
    third = run_tool(*LIST)

    assert first == second == third
    assert first.startswith("Error:") and "wrong member or PIN" in first
    assert len(backend.logins) == 1
    assert backend.requests == []


def test_a_changed_pin_is_sent_to_the_backend_after_a_refusal(backend, monkeypatch):
    backend.next_login_statuses = [401]
    backend.status, backend.reply = 201, SAVED
    run_tool(*BOOK)

    monkeypatch.setenv("BOOKINGS_PIN", "5566")
    result = run_tool(*BOOK)

    assert len(backend.logins) == 2 and backend.logins[1]["pin"] == "5566"
    assert result.startswith("Booked:")


def test_a_refused_pin_is_not_kept_in_the_clear(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_PIN", "5566")
    backend.login_status, backend.login_reply = 401, {"detail": "Wrong member or PIN."}

    run_tool(*BOOK)

    assert "5566" not in repr(voice.REFUSED_SIGN_INS)


def test_a_lock_is_not_remembered_so_a_later_try_is_sent(backend):
    backend.next_login_statuses = [429]
    backend.status, backend.reply = 201, SAVED

    first = run_tool(*BOOK)
    second = run_tool(*BOOK)

    assert first.startswith("Error:") and "too many wrong PINs" in first
    assert second.startswith("Booked:")
    assert len(backend.logins) == 2


def test_a_locked_member_is_reported_without_retrying_the_sign_in(backend):
    backend.login_status, backend.login_reply = 429, {"detail": "Too many wrong PINs."}

    result = run_tool(*BOOK)

    assert result.startswith("Error:") and "too many wrong PINs" in result
    assert len(backend.logins) == 1
    assert backend.requests == []


def test_a_sign_in_reply_without_a_token_is_an_error(backend):
    backend.login_reply = {"member": "Alice"}

    result = run_tool(*BOOK)

    assert result.startswith("Error:")
    assert backend.requests == []


def test_a_backend_that_is_down_is_reported_at_sign_in(monkeypatch):
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    monkeypatch.setenv("BOOKINGS_API_URL", f"http://127.0.0.1:{port}")

    result = run_tool(*BOOK)

    assert result.startswith("Error: can't reach the bookings service")
    assert "may or may not" not in result  # nothing was sent, so nothing may have been saved


def test_each_member_keeps_its_own_token(backend, monkeypatch):
    backend.status, backend.reply = 201, SAVED

    run_tool(*BOOK)
    monkeypatch.setenv("BOOKINGS_MEMBER", "Bob")
    run_tool(*BOOK)

    assert [body["member"] for body in backend.logins] == ["Alice", "Bob"]


def test_the_pin_and_token_never_appear_in_tool_results(backend, monkeypatch):
    monkeypatch.setenv("BOOKINGS_PIN", "5566")
    backend.login_reply = {"member": "Alice", "token": "tok-secret-xyz"}
    backend.status, backend.reply = 201, SAVED
    scenarios = {
        "booked": ([], 201, [200]),
        "refused twice": ([401, 401], 401, [200, 200]),
        "server error": ([], 500, [200]),
        "wrong PIN on retry": ([401], 201, [200, 401]),
    }

    for name, (statuses, status, login_statuses) in scenarios.items():
        backend.next_statuses, backend.status = list(statuses), status
        backend.next_login_statuses, backend.logins = list(login_statuses), []
        backend.authorizations.clear()
        result = run_tool(*BOOK)
        assert "5566" not in result and "tok-secret-xyz" not in result, name


def test_the_example_settings_name_the_pin_setting():
    text = ENV_EXAMPLE.read_text()

    assert "BOOKINGS_PIN=" in text
    assert "1234" in text
