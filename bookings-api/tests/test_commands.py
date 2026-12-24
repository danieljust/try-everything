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
    with TestClient(create_app(db_path=tmp_path / "commands.db", clock=clock, router=stand_in)) as test_client:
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
    return test_client.get("/bookings", params={"date": day}, headers=bearer(token)).json()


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


def test_an_unknown_member_name_is_explained_and_nothing_changes(app_client, stand_in):
    token = sign_in(app_client)
    stand_in.answer = tool("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": ["Carol"]})

    reply = ask(app_client, "lunch with carol", token)

    assert reply.json()["proposal"] is None
    assert "Carol" in reply.json()["answer"]
    assert bookings_on(app_client, token) == []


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
        with TestClient(create_app(db_path=tmp_path / "privacy.db", tracer=FakeLangfuse())) as client:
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
