"""Typed commands: the model picks a tool, the backend proposes the change, and only a confirmation changes Bookings.

The router is a stand-in: an in-process callable (or, for the privacy test, a real HTTP server on this machine) that
records every request and answers with a tool call. Presidio is real. Nothing here reaches a real router or Langfuse.
"""

import datetime
import json
import os
import re
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient

import commands
from main import create_app

FUTURE = "2027-03-01"  # a Monday; far enough ahead that every booking is "today or later"
PLACEHOLDER = re.compile(r"<[A-Z_]+[0-9a-f]{6}_\d+>")  # the masked form of a name, as the model sees it


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def tool_reply(name, arguments):
    """The router's reply shape for one tool call (OpenAI compatible)."""
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [{
        "id": "call_1", "type": "function",
        "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}}]}


def text_reply(text):
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def user_text(body):
    return [m["content"] for m in body["messages"] if m["role"] == "user"][-1]


class StandIn:
    """Stands in for the router. Records each request body; ``answer`` decides the reply from the masked text."""

    def __init__(self):
        self.bodies = []
        self.answer = None

    def __call__(self, body):
        self.bodies.append(body)
        if self.answer is None:
            raise AssertionError("the stand-in router was called but no answer was set")
        return self.answer(user_text(body))

    def sent_text(self):
        return json.dumps(self.bodies, ensure_ascii=False)


def placeholders(text):
    return PLACEHOLDER.findall(text)


def tool(name, arguments):
    return lambda text: tool_reply(name, arguments)


@pytest.fixture
def stand_in():
    return StandIn()


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def app_client(tmp_path, stand_in, clock):
    with TestClient(create_app(db_path=tmp_path / "commands.db", clock=clock, router=stand_in), client=("127.0.0.1", 50000)) as test_client:
        yield test_client


def sign_in(test_client, member="Alice", pin="1234"):
    reply = test_client.post("/login", json={"member": member, "pin": pin})
    assert reply.status_code == 200, reply.text
    return reply.json()["token"]


def bearer(token):
    return {"Authorization": f"Bearer {token}"}


def ask(test_client, text, token):
    return test_client.post("/commands", json={"text": text}, headers=bearer(token))


def bookings_on(test_client, token, day=FUTURE):
    return test_client.get("/bookings", params={"dayFrom": day, "dayTo": day}, headers=bearer(token)).json()


def create_direct(test_client, token, **fields):
    body = {"date": FUTURE, "time": "09:00", "title": "Dentist", "members": ["Alice"], **fields}
    reply = test_client.post("/bookings", json=body, headers=bearer(token))
    assert reply.status_code == 201, reply.text
    return reply.json()


# --- the router seam: one call per command, and only a tool may be picked ---


def test_commands_need_a_signed_in_member(app_client, stand_in):
    stand_in.answer = tool("cannot_help", {})

    reply = app_client.post("/commands", json={"text": "book lunch"})

    assert reply.status_code == 401
    assert stand_in.bodies == []


def test_a_command_is_one_model_call_offering_only_the_booking_tools(app_client, stand_in):
    stand_in.answer = tool("cannot_help", {})
    token = sign_in(app_client)

    ask(app_client, "book lunch", token)

    assert len(stand_in.bodies) == 1
    offered = {entry["function"]["name"] for entry in stand_in.bodies[0]["tools"]}
    assert offered == {"create_booking", "move_booking", "cancel_booking", "list_bookings", "cannot_help"}


def test_the_model_is_told_today_and_its_weekday(app_client, stand_in):
    stand_in.answer = tool("cannot_help", {})
    token = sign_in(app_client)

    ask(app_client, "what about friday", token)

    system = stand_in.bodies[0]["messages"][0]["content"]
    today = datetime.date.today()
    assert today.isoformat() in system
    assert today.strftime("%A") in system


def test_an_empty_or_too_long_command_is_refused_before_the_model(app_client, stand_in):
    stand_in.answer = tool("cannot_help", {})
    token = sign_in(app_client)

    assert ask(app_client, "   ", token).status_code == 422
    assert ask(app_client, "x" * 501, token).status_code == 422
    assert stand_in.bodies == []


# --- lookups need no OK ---


def test_a_lookup_answers_at_once_and_changes_nothing(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("list_bookings", {"date": FUTURE})

    reply = ask(app_client, "what is on that day", token)

    assert reply.status_code == 200
    assert reply.json()["proposal"] is None
    assert "Dentist" in reply.json()["answer"]
    assert "09:00" in reply.json()["answer"]
    assert len(bookings_on(app_client, token)) == 1


# --- creating: shown, then only a confirmation books it ---


def test_a_create_is_proposed_and_nothing_is_booked_until_confirmed(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {
        "date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Alice"],
    })

    reply = ask(app_client, "lunch at noon", token)

    assert reply.status_code == 200
    proposal = reply.json()["proposal"]
    assert proposal["id"]
    assert "Lunch" in proposal["understood"] and FUTURE in proposal["understood"]
    assert bookings_on(app_client, token) == []


def test_the_proposal_shows_names_as_they_are_stored(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool_with_placeholders("create_booking", lambda found: {
        "date": FUTURE, "time": "12:00", "title": "Lunch", "members": [found[0]],
    })

    proposal = ask(app_client, "lunch with bob at noon", token).json()["proposal"]

    assert "for Bob," in proposal["understood"]
    assert "bob," not in proposal["understood"]


def test_a_create_naming_no_member_books_for_the_signed_in_member(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Slow lunch", "members": []})

    proposal = ask(app_client, "slow lunch at noon", token).json()["proposal"]
    assert "for Alice," in proposal["understood"]

    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))
    assert bookings_on(app_client, token)[0]["members"] == ["Alice"]


def test_the_model_is_shown_who_is_asking_as_a_placeholder_not_a_name(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = lambda text: tool_reply("create_booking", {
        "date": FUTURE, "time": "12:00", "title": "Lunch", "members": [me_token(stand_in)],
    })

    reply = ask(app_client, "lunch with bob at noon", token)

    system = stand_in.bodies[0]["messages"][0]["content"]
    assert "Alice" not in system and "alice" not in system.lower()
    assert reply.json()["proposal"] is not None
    assert "for Alice" in reply.json()["proposal"]["understood"]


def me_token(stand_in):
    """The placeholder the system prompt gives for the person typing, as the last request showed it."""
    match = re.search(r"<ME[0-9a-f]{6}_\d+>", stand_in.bodies[-1]["messages"][0]["content"])
    assert match, "the system prompt names no placeholder for the person typing"
    return match.group(0)


def test_confirming_books_it_with_real_names_restored(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool_with_placeholders("create_booking", lambda found: {
        "date": FUTURE, "time": "12:00", "title": "Lunch", "members": [found[0], found[1]], "things": ["car"],
    })
    proposal = ask(app_client, "lunch with alice and bob at noon, take the car", token).json()["proposal"]

    reply = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert reply.status_code == 200, reply.text
    assert "Lunch" in reply.json()["answer"]
    booked = bookings_on(app_client, token)
    assert len(booked) == 1
    assert booked[0]["members"] == ["Alice", "Bob"]
    assert booked[0]["things"] == ["car"]


def test_a_title_keeps_its_real_words_after_restoring(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool_with_placeholders("create_booking", lambda found: {
        "date": FUTURE, "time": "12:00", "title": f"Lunch with {found[0]}", "members": [found[0]],
    })
    proposal = ask(app_client, "lunch with bob, Alice books", token).json()["proposal"]

    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    # the words as typed, so a title keeps what the Member wrote
    assert bookings_on(app_client, token)[0]["title"] == "Lunch with bob"


def test_cancelling_a_proposal_changes_nothing_and_the_proposal_is_gone(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Alice"]})
    proposal = ask(app_client, "lunch", token).json()["proposal"]

    cancelled = app_client.post(f"/commands/{proposal['id']}/cancel", headers=bearer(token))
    confirmed = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert cancelled.status_code == 200
    assert confirmed.status_code == 404
    assert bookings_on(app_client, token) == []


def test_a_proposal_is_single_use(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Alice"]})
    proposal = ask(app_client, "lunch", token).json()["proposal"]

    first = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))
    second = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert first.status_code == 200
    assert second.status_code == 404
    assert len(bookings_on(app_client, token)) == 1


def test_a_proposal_belongs_to_the_member_who_made_it(app_client, stand_in):
    alice = sign_in(app_client)
    bob = sign_in(app_client, "Bob")
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Alice"]})
    proposal = ask(app_client, "lunch", alice).json()["proposal"]

    stolen = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(bob))

    assert stolen.status_code == 404
    assert bookings_on(app_client, alice) == []
    assert app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(alice)).status_code == 200


def test_a_proposal_expires(app_client, stand_in, clock):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Alice"]})
    proposal = ask(app_client, "lunch", token).json()["proposal"]

    clock.now += commands.PROPOSAL_SECONDS + 1
    reply = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert reply.status_code == 404
    assert "expired" in reply.json()["detail"]
    assert bookings_on(app_client, token) == []


def test_confirming_rechecks_clashes_and_names_who_is_busy(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {
        "date": FUTURE, "time": "09:00", "title": "Lunch", "members": ["Bob"],
    })
    proposal = ask(app_client, "lunch with bob at nine", token).json()["proposal"]
    create_direct(app_client, token, title="Gym", time="09:00", members=["Bob"])

    reply = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert reply.status_code == 409
    assert "Bob" in reply.json()["detail"] and "Gym" in reply.json()["detail"]
    assert "Nothing was changed" in reply.json()["detail"]
    assert [b["title"] for b in bookings_on(app_client, token)] == ["Gym"]


def test_confirming_after_the_booking_was_removed_says_so(app_client, stand_in):
    token = sign_in(app_client)
    dentist = create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Dentist"})
    proposal = ask(app_client, "cancel the dentist", token).json()["proposal"]
    app_client.delete(f"/bookings/{dentist['id']}", headers=bearer(token))

    reply = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert reply.status_code == 404
    assert "No such booking" in reply.json()["detail"]


# --- moving and cancelling find the one booking they mean ---


def test_a_move_shows_the_change_and_confirming_moves_it(app_client, stand_in):
    token = sign_in(app_client)
    dentist = create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("move_booking", {"current_date": FUTURE, "current_title": "dentist", "new_time": "10:30"})

    proposal = ask(app_client, "move the dentist to half past ten", token).json()["proposal"]
    assert "10:30" in proposal["understood"]
    assert bookings_on(app_client, token)[0]["time"] == "09:00"

    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert bookings_on(app_client, token)[0]["id"] == dentist["id"]
    assert bookings_on(app_client, token)[0]["time"] == "10:30"


def test_a_cancel_removes_the_booking_only_on_confirm(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Dentist"})

    proposal = ask(app_client, "cancel the dentist", token).json()["proposal"]
    assert len(bookings_on(app_client, token)) == 1

    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert bookings_on(app_client, token) == []


def test_several_matching_bookings_ask_which_one_and_change_nothing(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00")
    create_direct(app_client, token, title="Dentist", time="14:00")
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Dentist"})

    reply = ask(app_client, "cancel the dentist", token)

    assert reply.json()["proposal"] is None
    assert "which one" in reply.json()["answer"].lower()
    assert "09:00" in reply.json()["answer"] and "14:00" in reply.json()["answer"]
    assert len(bookings_on(app_client, token)) == 2


def test_someone_elses_booking_is_refused_before_any_proposal(app_client, stand_in):
    bob = sign_in(app_client, "Bob")
    alice = sign_in(app_client)
    create_direct(app_client, bob, title="Nap", time="15:00", members=["Bob"])
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Nap"})

    reply = ask(app_client, "cancel the nap", alice)

    assert reply.json()["proposal"] is None
    assert "Nothing was changed" in reply.json()["answer"]
    assert len(bookings_on(app_client, bob)) == 1


# --- the model's mistakes and outages change nothing ---


def test_a_name_the_command_does_not_hold_is_refused_and_nothing_changes(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Carol"]})

    reply = ask(app_client, "lunch at noon", token)

    assert reply.json()["proposal"] is None
    assert "Carol" in reply.json()["answer"]
    assert bookings_on(app_client, token) == []


@pytest.mark.parametrize("title, members, booked_title, booked_for", [
    ("Lunch", ["Trevor"], "Lunch with Trevor", ["Alice"]),
    ("Lunch with Trevor", ["Trevor"], "Lunch with Trevor", ["Alice"]),
    ("Lunch", ["Bob", "Trevor"], "Lunch with Trevor", ["Bob"]),
], ids=["only-a-guest", "already-in-title", "member-and-guest"])
def test_a_guest_is_named_in_the_title_and_not_made_a_member(app_client, stand_in, title, members, booked_title,
                                                             booked_for):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "13:00", "title": title, "members": members})

    proposal = ask(app_client, "Book 1 pm for lunch with Trevor and bob", token).json()["proposal"]
    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    booked = bookings_on(app_client, token)[0]
    assert (booked["title"], booked["members"]) == (booked_title, booked_for)
    assert app_client.get("/members", headers=bearer(token)).json() == ["Alice", "Bob"]


def test_a_guest_the_model_names_only_in_the_title_is_restored(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool_with_placeholders("create_booking", lambda found: {
        "date": FUTURE, "time": "13:00", "title": f"Lunch with {found[0]}", "members": [],
    })

    proposal = ask(app_client, "Book 1 pm for lunch with Trevor", token).json()["proposal"]

    assert "Book 'Lunch with Trevor'" in proposal["understood"] and "for Alice," in proposal["understood"]
    assert "Trevor" not in stand_in.sent_text()


@pytest.mark.parametrize("typed, title, things, booked_title, booked_things", [
    ("newspaper reading at 1 pm", "Reading newspaper", ["paper"], "Reading newspaper", []),
    ("newspaper reading at 1 pm", "Reading session", ["paper"], "Reading session with newspaper", []),
    ("1 pm reading with paper and the car", "Reading", ["paper", "car"], "Reading with paper", ["car"]),
    ("reading at 1 pm", "Reading", ["paper"], "Reading", []),
], ids=["already-in-title", "part-of-a-word", "beside-a-real-thing", "not-typed"])
def test_something_not_on_the_list_of_things_does_not_stop_a_booking(app_client, stand_in, typed, title, things,
                                                                     booked_title, booked_things):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "13:00", "title": title, "things": things})

    proposal = ask(app_client, typed, token).json()["proposal"]
    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    booked = bookings_on(app_client, token)[0]
    assert (booked["title"], booked["things"]) == (booked_title, booked_things)


def correct(test_client, text, proposal, token):
    return test_client.post("/commands", json={"text": text, "proposal": proposal}, headers=bearer(token))


def lunch_at(time):
    return tool("create_booking", {"date": FUTURE, "time": time, "title": "Lunch", "members": []})


def test_a_correction_replaces_the_proposal_and_sends_only_what_was_typed(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = lunch_at("12:00")
    first = ask(app_client, "lunch with Trevor at noon", token).json()["proposal"]["id"]
    stand_in.answer = lunch_at("14:00")

    second = correct(app_client, "make it 2 pm", first, token).json()["proposal"]

    sent = stand_in.bodies[-1]["messages"][-1]["content"]
    assert "at noon\nCorrection: make it 2 pm" in sent and "Trevor" not in sent
    assert "14:00" in second["understood"]
    assert app_client.post(f"/commands/{first}/confirm", headers=bearer(token)).status_code == 404
    app_client.post(f"/commands/{second['id']}/confirm", headers=bearer(token))
    assert [booking["time"] for booking in bookings_on(app_client, token)] == ["14:00"]


def test_a_name_at_the_end_of_the_request_does_not_swallow_the_correction(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = lunch_at("13:00")
    first = ask(app_client, "Book 1 pm for lunch with Trevor", token).json()["proposal"]["id"]

    correct(app_client, "make it 2 pm", first, token)

    sent = stand_in.bodies[-1]["messages"][-1]["content"]
    assert ">\nCorrection: make it 2 pm" in sent and "Trevor" not in sent


def test_an_unclear_correction_leaves_the_proposal_waiting(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = lunch_at("12:00")
    first = ask(app_client, "lunch at noon", token).json()["proposal"]["id"]
    stand_in.answer = tool("cannot_help", {})

    reply = correct(app_client, "purple elephants", first, token).json()

    assert reply["refused"] and reply["proposal"] is None
    assert bookings_on(app_client, token) == []
    assert app_client.post(f"/commands/{first}/confirm", headers=bearer(token)).status_code == 200


def test_only_the_member_can_correct_their_proposal(app_client, stand_in):
    alice = sign_in(app_client)
    bob = sign_in(app_client, "Bob")
    stand_in.answer = lunch_at("12:00")
    first = ask(app_client, "lunch at noon", alice).json()["proposal"]["id"]

    assert correct(app_client, "make it 2 pm", first, bob).status_code == 404
    assert len(stand_in.bodies) == 1


def test_a_bad_date_from_the_model_is_explained_and_nothing_changes(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": "2027-02-30", "time": "12:00", "title": "Lunch", "members": ["Alice"]})

    reply = ask(app_client, "lunch on the 30th of february", token)

    assert reply.json()["proposal"] is None
    assert reply.json()["answer"]
    assert bookings_on(app_client, token) == []


def test_an_unknown_tool_is_explained_and_nothing_changes(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("delete_everything", {})

    reply = ask(app_client, "delete everything", token)

    assert reply.json()["proposal"] is None
    assert reply.json()["answer"]
    assert bookings_on(app_client, token) == []


def test_a_plain_text_reply_is_not_a_change(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = lambda text: text_reply("Sure, I booked it for you!")

    reply = ask(app_client, "lunch", token)

    assert reply.json()["proposal"] is None
    assert "Sure" not in reply.json()["answer"]  # the backend writes its own words, never the model's
    assert bookings_on(app_client, token) == []


def test_two_tool_calls_in_one_reply_are_refused(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = lambda text: {"choices": [{"message": {"role": "assistant", "tool_calls": [
        {"id": "a", "type": "function", "function": {"name": "cannot_help", "arguments": "{}"}},
        {"id": "b", "type": "function", "function": {"name": "cannot_help", "arguments": "{}"}},
    ]}}]}

    reply = ask(app_client, "lunch and dinner", token)

    assert reply.json()["proposal"] is None
    assert bookings_on(app_client, token) == []


def test_the_router_being_down_is_a_clear_message_and_nothing_changes(app_client, stand_in):
    token = sign_in(app_client)

    def down(text):
        raise commands.RouterUnavailable("connection refused")

    stand_in.answer = down

    reply = ask(app_client, "lunch", token)

    assert reply.status_code == 503
    assert "Nothing was changed" in reply.json()["detail"]
    assert "connection refused" not in reply.text  # no exception text reaches the Member
    assert bookings_on(app_client, token) == []


# --- masking: what leaves the backend ---


def test_a_masking_failure_sends_nothing(app_client, stand_in, monkeypatch):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})

    def broken(*args, **kwargs):
        raise RuntimeError("presidio exploded on Alice")

    monkeypatch.setattr(commands, "analyze", broken)

    reply = ask(app_client, "lunch with Alice", token)

    assert reply.status_code == 503
    assert "Nothing was changed" in reply.json()["detail"]
    assert "Alice" not in reply.text and "exploded" not in reply.text
    assert stand_in.bodies == []


def test_the_model_only_sees_placeholders_for_member_names(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "Alice's dentist, ask BOB and alice, and ALICE again", token)

    seen = user_text(stand_in.bodies[0])
    assert "alice" not in seen.lower()
    assert "bob" not in seen.lower()
    assert len(placeholders(seen)) >= 4


def test_dates_times_and_thing_names_are_not_masked(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "move the car to 14:30 on 2027-03-01", token)

    seen = user_text(stand_in.bodies[0])
    assert "car" in seen and "14:30" in seen and "2027-03-01" in seen


def test_privacy_no_member_name_reaches_the_router_or_langfuse(tmp_path, monkeypatch):
    """Real Presidio, a real HTTP stand-in router, and a fake Langfuse: every name in every byte they receive is absent.

    The names: Alice and Bob from the start, Carla added by an admin, and Dan, who has been removed.
    """
    received = []  # the request bodies the stand-in router got, as text
    traced = []  # what the fake Langfuse was given, as text

    class RouterHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            raw = self.rfile.read(int(self.headers["Content-Length"])).decode()
            received.append(raw)
            masked = json.loads(raw)["messages"][-1]["content"]
            found = placeholders(masked)
            payload = tool_reply("create_booking", {
                "date": FUTURE, "time": "12:00", "title": "Lunch", "members": found[:1],
            })
            body = json.dumps(payload).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), RouterHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ROUTER_URL", f"http://127.0.0.1:{server.server_port}/v1/chat/completions")
    monkeypatch.setenv("FREELLMAPI_API_KEY", "test-key-not-real")

    class FakeLangfuse:
        def record(self, *, input, output, error=False, model=None):
            traced.append(json.dumps({"input": input, "output": output}, ensure_ascii=False))

    try:
        with TestClient(create_app(db_path=tmp_path / "privacy.db", tracer=FakeLangfuse()), client=("127.0.0.1", 50000)) as client:
            admin = client.post("/admin/login", json={"username": "admin", "password": "admin"})
            assert admin.status_code == 200
            carla = client.post("/admin/api/members", json={"name": "Carla"})
            assert carla.status_code == 201
            dan = client.post("/admin/api/members", json={"name": "Dan"})
            client.delete(f"/admin/api/members/{dan.json()['id']}")  # removed, but past bookings may still name him
            client.cookies.clear()
            token = sign_in(client)

            commands_sent = [
                "Alice wants lunch with Bob at noon",
                "lunch with bob and alice tomorrow",
                "BOB'S DENTIST at 9, ALICE'S too",
                "alice's car at 3pm and bob's",
                "carla and dan for lunch",
                "dan's nap, Dan again, DAN",
                "call jane.doe@example.com about lunch, phone 07700 900123",
                "book the PS5 for Alice, card 4111 1111 1111 1111",
            ]
            for text in commands_sent:
                reply = client.post("/commands", json={"text": text}, headers=bearer(token))
                assert reply.status_code == 200, reply.text
    finally:
        server.shutdown()

    assert len(received) == len(commands_sent)
    everything = "\n".join(received + traced)
    for name in ["Alice", "Bob", "Carla", "Dan"]:
        assert re.search(rf"(?<!\w){name}(?!\w)", everything, re.IGNORECASE) is None, name
    assert "jane.doe@example.com" not in everything
    assert "4111 1111 1111 1111" not in everything
    assert "07700 900123" not in everything


def test_placeholders_in_traces_are_restored_nowhere(tmp_path, stand_in):
    """What is traced is the masked request and the masked reply: the restored name never appears in a trace."""
    traced = []

    class FakeLangfuse:
        def record(self, *, input, output, error=False, model=None):
            traced.append(json.dumps({"input": input, "output": output}, ensure_ascii=False))

    stand_in.answer = tool_with_placeholders("cannot_help", lambda found: {})
    with TestClient(create_app(db_path=tmp_path / "trace.db", router=stand_in, tracer=FakeLangfuse())) as client:
        token = sign_in(client)
        ask(client, "lunch with Alice", token)

    assert traced
    assert not re.search(r"(?<!\w)Alice(?!\w)", "\n".join(traced), re.IGNORECASE)


def test_langfuse_is_off_without_keys_and_on_with_them(monkeypatch):
    monkeypatch.delenv("LANGFUSE_PUBLIC_KEY", raising=False)
    monkeypatch.delenv("LANGFUSE_SECRET_KEY", raising=False)
    assert commands.tracer_from_env() is None

    built = []

    class FakeClient:
        def __init__(self, **kwargs):
            built.append(kwargs)

    monkeypatch.setattr(commands, "Langfuse", FakeClient)
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-test")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://langfuse.example")

    assert commands.tracer_from_env() is not None
    assert built == [{"public_key": "pk-test", "secret_key": "sk-test", "base_url": "https://langfuse.example"}]


def test_the_env_file_is_read_by_the_backend(tmp_path, monkeypatch):
    env_file = tmp_path / "backend.env"
    env_file.write_text("FREELLMAPI_API_KEY=from-the-file\n")
    monkeypatch.delenv("FREELLMAPI_API_KEY", raising=False)
    monkeypatch.setenv("BOOKINGS_ENV_FILE", str(env_file))

    create_app(db_path=tmp_path / "env.db")

    assert os.environ["FREELLMAPI_API_KEY"] == "from-the-file"


def tool_with_placeholders(name, build):
    """A stand-in answer that builds its arguments from the placeholders the masked text shows, in order."""

    def answer(text):
        return tool_reply(name, build(placeholders(text)))

    return answer


# --- review round: masking that does not depend on order, nonce or spelling ---


def strip_nonce(text):
    """The masked text with each placeholder's random part removed, so runs can be compared."""
    return re.sub(r"<([A-Z_]+)[0-9a-f]{6}_(\d+)>", r"<\1_\2>", text)


def test_masking_has_the_same_shape_every_time_and_masks_whole_spans():
    members = [(1, "Bob Smith"), (2, "Alice")]
    text = "Bob Smith and alice@smithfamily.org at +44 7700 900123, call 555-0134"

    shapes = {strip_nonce(commands.mask(text, members, ["car"]).text) for _ in range(60)}

    assert len(shapes) == 1
    shape = shapes.pop()
    assert "Smith" not in shape and "smithfamily" not in shape and "@" not in shape
    assert "7700" not in shape and "0134" not in shape


def test_names_are_masked_through_case_accents_spacing_gluing_and_suffixes():
    members = [(1, "Bob"), (2, "Alice"), (3, "Mary Jane"), (4, "Weiß")]
    text = ("Bobs gym, bob_x, AliceandBob, maryjane, Al\u200bice, WEISS lunch, Alice\u2019s car, "
            "Mary-Jane and MARY JANE, Weiss")

    shape = strip_nonce(commands.mask(text, members, []).text).lower()

    for leaked in ["bob", "alice", "mary", "jane", "weiss"]:
        assert leaked not in shape, leaked


def test_a_placeholder_that_lost_its_brackets_is_refused(app_client, stand_in):
    token = sign_in(app_client)

    def answer(text):
        bare = PLACEHOLDER.findall(text)[0].strip("<>")
        return tool_reply("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": [bare]})

    stand_in.answer = answer
    reply = ask(app_client, "lunch with bob at noon", token)

    assert reply.json()["proposal"] is None
    assert "Nothing was changed" in reply.json()["answer"]
    assert bookings_on(app_client, token) == []


def test_a_member_name_left_in_the_text_refuses_the_command(app_client, stand_in, monkeypatch):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})
    # Ohanzee is a name Presidio does not find, so only the Member matching could mask it.
    monkeypatch.setattr(commands, "match_members", lambda text, members: [])
    admin_login(app_client)
    app_client.post("/admin/api/members", json={"name": "Ohanzee"})

    reply = ask(app_client, "ohanzee at 3", token)

    assert reply.status_code == 503
    assert stand_in.bodies == []


def test_a_first_name_resolves_to_its_multi_word_member(app_client, stand_in):
    token = sign_in(app_client)
    admin_login(app_client)
    assert app_client.post("/admin/api/members", json={"name": "Carla Ruiz"}).status_code == 201
    stand_in.answer = tool_with_placeholders("create_booking", lambda found: {
        "date": FUTURE, "time": "12:00", "title": "Lunch", "members": [found[0]],
    })

    proposal = ask(app_client, "lunch with carla", token).json()["proposal"]

    assert "for Carla Ruiz," in proposal["understood"]


def test_a_part_of_a_member_name_is_masked_even_where_presidio_misses_it(app_client, stand_in):
    token = sign_in(app_client)
    admin_login(app_client)
    app_client.post("/admin/api/members", json={"name": "Xaqil Ormond"})
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "lunch with xaqil", token)

    assert "xaqil" not in user_text(stand_in.bodies[0]).lower()


def test_a_removed_member_is_masked_even_where_presidio_misses_the_name(app_client, stand_in):
    token = sign_in(app_client)
    admin_login(app_client)
    dan = app_client.post("/admin/api/members", json={"name": "Ohanzee"}).json()
    app_client.delete(f"/admin/api/members/{dan['id']}")
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "ohanzee at 3", token)

    assert "ohanzee" not in user_text(stand_in.bodies[0]).lower()


def test_person_names_presidio_finds_are_masked(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "lunch with jane smith", token)

    assert "jane" not in user_text(stand_in.bodies[0]).lower()


def test_iban_and_ip_addresses_are_masked(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "pay GB82 WEST 1234 5698 7654 32 from 192.168.1.20", token)

    sent = user_text(stand_in.bodies[0])
    assert "GB82" not in sent and "192.168.1.20" not in sent


def test_phone_numbers_in_plain_forms_are_masked(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "ring +44 7700 900123 or 555-0134 about 2027-03-01", token)

    sent = user_text(stand_in.bodies[0])
    assert "7700" not in sent and "0134" not in sent
    assert "2027-03-01" in sent  # a date is not a phone number


def test_a_thing_presidio_takes_for_a_person_is_not_masked(app_client, stand_in):
    token = sign_in(app_client)
    admin_login(app_client)
    app_client.post("/admin/api/things", json={"name": "Sam"})
    stand_in.answer = tool("cannot_help", {})

    ask(app_client, "book the sam for lunch", token)

    assert "sam" in user_text(stand_in.bodies[0]).lower()


def test_the_tracer_sends_the_masked_request_and_the_masked_reply():
    sent = []

    class Observation:
        def __init__(self, options):
            self.options = options

        def __enter__(self):
            sent.append(("start", self.options))
            return self

        def __exit__(self, *exc):
            return False

        def update(self, **values):
            sent.append(("update", values))

    class FakeClient:
        def start_as_current_observation(self, **options):
            return Observation(options)

    commands.LangfuseTracer(FakeClient()).record(
        input=[{"role": "user", "content": "lunch with <MEMBERabc123_1>"}],
        output={"choices": []}, error=False, model="auto:voice",
    )

    starts = [options for kind, options in sent if kind == "start"]
    updates = [values for kind, values in sent if kind == "update"]
    assert "<MEMBERabc123_1>" in json.dumps(starts[0]["input"])
    assert updates[0]["output"] == {"choices": []}


def test_the_router_call_carries_the_key(monkeypatch):
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            seen.append(self.headers.get("Authorization"))
            body = b'{"choices": []}'
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        commands.post_router(f"http://127.0.0.1:{server.server_port}/x", "test-key-not-real", {"a": 1})
    finally:
        server.shutdown()

    assert seen == ["Bearer test-key-not-real"]


def test_masking_is_safe_when_requests_arrive_together():
    results, errors = [], []

    def work():
        try:
            results.append(commands.mask("lunch with Bob at noon", [(1, "Bob")], ["car"]).text)
        except Exception as error:  # reported below
            errors.append(error)

    threads = [threading.Thread(target=work) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert not errors
    assert len(results) == 8 and all("Bob" not in text for text in results)


# --- review round: what a confirmed command may change ---


def test_confirm_refuses_a_booking_that_changed_since_the_proposal(app_client, stand_in):
    token = sign_in(app_client)
    dentist = create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("move_booking", {"current_date": FUTURE, "current_title": "Dentist", "new_time": "10:30"})
    proposal = ask(app_client, "move the dentist to half past ten", token).json()["proposal"]
    app_client.patch(f"/bookings/{dentist['id']}", json={"title": "Dentist, moved by hand"}, headers=bearer(token))

    reply = app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))

    assert reply.status_code == 409
    assert "changed" in reply.json()["detail"]
    booked = bookings_on(app_client, token)[0]
    assert booked["title"] == "Dentist, moved by hand" and booked["time"] == "09:00"


def test_a_move_adds_and_removes_members_and_things_and_shows_before_and_after(app_client, stand_in):
    token = sign_in(app_client)
    dentist = create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool_with_placeholders("move_booking", lambda found: {
        "current_date": FUTURE, "current_title": "Dentist", "add_members": [found[0]], "add_things": ["PS5"],
    })
    proposal = ask(app_client, "add bob and the ps5 to the dentist", token).json()["proposal"]
    assert "members Alice -> Alice, Bob" in proposal["understood"]
    assert "things none -> PS5" in proposal["understood"]

    app_client.post(f"/commands/{proposal['id']}/confirm", headers=bearer(token))
    stand_in.answer = tool("move_booking", {"current_date": FUTURE, "current_title": "Dentist", "remove_members": ["Alice"]})
    second = ask(app_client, "take alice off the dentist", token).json()["proposal"]
    app_client.post(f"/commands/{second['id']}/confirm", headers=bearer(token))

    booked = bookings_on(app_client, token)[0]
    assert booked["id"] == dentist["id"]
    assert booked["members"] == ["Bob"] and booked["things"] == ["PS5"]


def test_empty_arrays_and_empty_strings_mean_not_given(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("move_booking", {
        "current_date": FUTURE, "current_title": "Dentist", "new_title": "", "new_time": "10:00",
        "add_members": [], "remove_members": [""], "add_things": [],
    })

    proposal = ask(app_client, "dentist at ten", token).json()["proposal"]

    assert "time 09:00 -> 10:00" in proposal["understood"]
    assert "title" not in proposal["understood"] and "members" not in proposal["understood"]


@pytest.mark.parametrize("arguments, reason", [
    ({"new_time": "09:00"}, "no change"),
    ({"new_time": "23:50"}, "past midnight"),
    ({"add_members": ["Alice"]}, "already in it"),
    ({"remove_members": ["Alice"]}, "the only Member"),
    ({"add_members": ["Carol"]}, "not on the list"),
], ids=["no-change", "past-midnight", "duplicate", "empty-members", "unknown"])
def test_a_move_that_is_invalid_is_refused_before_any_proposal(app_client, stand_in, arguments, reason):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("move_booking", {"current_date": FUTURE, "current_title": "Dentist", **arguments})

    reply = ask(app_client, "change the dentist", token)

    assert reply.json()["proposal"] is None, reason
    assert "Nothing was changed" in reply.json()["answer"]
    assert bookings_on(app_client, token)[0]["time"] == "09:00"


def test_a_booking_is_matched_only_among_those_the_member_may_act_on(app_client, stand_in):
    alice = sign_in(app_client)
    bob = sign_in(app_client, "Bob")
    create_direct(app_client, bob, title="Dentist", time="09:00", members=["Bob"])
    create_direct(app_client, alice, title="Dentist", time="14:00", members=["Alice"])
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "dentist"})

    proposal = ask(app_client, "cancel the dentist", alice).json()["proposal"]

    assert "14:00" in proposal["understood"] and "09:00" not in proposal["understood"]


def test_times_are_compared_by_value_so_nine_equals_0900(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00")
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Dentist", "time": "9:00"})

    proposal = ask(app_client, "cancel the nine o'clock dentist", token).json()["proposal"]

    assert "Cancel 'Dentist'" in proposal["understood"] and "at 09:00" in proposal["understood"]


def test_several_matches_are_told_apart_by_time_members_and_things(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00", things=["car"])
    create_direct(app_client, token, title="Dentist", time="14:00", things=["PS5"])
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Dentist"})

    answer = ask(app_client, "cancel the dentist", token).json()["answer"]

    for detail in ["09:00", "14:00", "car", "PS5", "Alice"]:
        assert detail in answer


def test_a_cancel_proposal_shows_its_members_and_things(app_client, stand_in):
    token = sign_in(app_client)
    create_direct(app_client, token, title="Dentist", time="09:00", things=["car"])
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Dentist"})

    proposal = ask(app_client, "cancel the dentist", token).json()["proposal"]

    assert "Alice" in proposal["understood"] and "car" in proposal["understood"]


ODD_REPLIES = [
    b"HTTP/1.1 200 OK\r\nContent-Length: 500\r\nConnection: close\r\n\r\n{\"choices\"",  # cut short
    b"NOT AN HTTP STATUS LINE\r\n\r\n",
    b"HTTP/1.1 200 OK\r\nContent-Length: 8\r\nConnection: close\r\n\r\nnot json",
    b"HTTP/1.1 200 OK\r\nContent-Length: 9\r\nConnection: close\r\n\r\n[1, 2, 3]",
    b"HTTP/1.1 200 OK\r\nContent-Length: 15\r\nConnection: close\r\n\r\n{\"choices\": 1}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\nConnection: close\r\n\r\n{\"choices\":[{\"message\":{\"tool_calls\":1}}]}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 70\r\nConnection: close\r\n\r\n{\"choices\":[{\"message\":{\"tool_calls\":[{\"function\":{\"name\":5}}]}}]}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 80\r\nConnection: close\r\n\r\n{\"choices\":[{\"message\":{\"tool_calls\":[{\"function\":{\"name\":\"list_bookings\",\"arguments\":\"[1]\"}}]}}]}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 80\r\nConnection: close\r\n\r\n{\"choices\":[{\"message\":{\"tool_calls\":[{\"function\":{\"name\":\"list_bookings\",\"arguments\":\"no\"}}]}}]}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 90\r\nConnection: close\r\n\r\n{\"choices\":[{\"message\":{\"tool_calls\":[{\"function\":{\"name\":\"create_booking\",\"arguments\":\"{\\\"members\\\":5,\\\"date\\\":\\\"2027-03-01\\\",\\\"time\\\":\\\"12:00\\\",\\\"title\\\":\\\"x\\\"}\"}}]}}]}",
    b"HTTP/1.1 200 OK\r\nContent-Length: 40\r\nConnection: close\r\n\r\n{\"choices\":[{\"message\":{\"content\":\"\\ud800\"}}]}",
]


def test_odd_router_replies_are_a_clear_refusal_and_never_a_server_error(tmp_path, monkeypatch):
    replies = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            self.wfile.write(replies.pop(0))
            self.close_connection = True

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("ROUTER_URL", f"http://127.0.0.1:{server.server_port}/v1/chat/completions")
    monkeypatch.setenv("FREELLMAPI_API_KEY", "test-key-not-real")
    try:
        with TestClient(create_app(db_path=tmp_path / "odd.db")) as client:
            token = sign_in(client)
            for raw in ODD_REPLIES:
                replies.append(raw)
                reply = ask(client, "lunch with Bob at noon", token)
                assert reply.status_code in (200, 503), raw[:60]
                assert "Nothing was changed" in reply.text, raw[:60]
                assert reply.json().get("proposal") is None, raw[:60]
            assert bookings_on(client, token) == []
    finally:
        server.shutdown()


def test_a_refusal_is_marked_so_the_page_keeps_what_was_typed(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("cancel_booking", {"date": FUTURE, "title": "Nothing"})

    refusal = ask(app_client, "cancel nothing", token).json()
    stand_in.answer = tool("list_bookings", {"date": FUTURE})
    lookup = ask(app_client, "what is on that day", token).json()

    assert refusal["refused"] is True
    assert lookup["refused"] is False


def admin_login(test_client):
    assert test_client.post("/admin/login", json={"username": "admin", "password": "admin"}).status_code == 200


def test_a_leftover_placeholder_in_a_title_is_refused(app_client, stand_in):
    token = sign_in(app_client)

    def answer(text):
        found = PLACEHOLDER.findall(text)
        bare = found[0].strip("<>")
        return tool_reply("create_booking", {
            "date": FUTURE, "time": "12:00", "title": f"Lunch {bare} <MEMBERffffff_9>", "members": [found[0]],
        })

    stand_in.answer = answer
    reply = ask(app_client, "lunch with bob at noon", token)

    assert reply.json()["proposal"] is None
    assert "Nothing was changed" in reply.json()["answer"]
