import pytest

import voice


@pytest.fixture
def router(backend, monkeypatch):
    monkeypatch.setattr("voice.ROUTER_URL", backend.url + "/v1/chat/completions")
    monkeypatch.setenv("FREELLMAPI_API_KEY", "test-key")
    return backend


def completion(message: dict) -> dict:
    return {"model": "gemini-3.5-flash", "choices": [{"message": message}]}


def test_questions_go_to_the_voice_chain_with_the_router_key(router):
    router.reply = completion({"role": "assistant", "content": "Hello."})

    assert voice.ask([], "Hi") == "Hello."

    ((method, path, body),) = router.requests
    assert (method, path, body["model"]) == ("POST", "/v1/chat/completions", "auto:voice")
    assert router.authorizations == ["Bearer test-key"]


def test_a_tool_call_is_sent_back_with_its_gemini_thought_signature(router):
    call = {
        "id": "call_1",
        "type": "function",
        "function": {"name": "calculate", "arguments": '{"expression": "6 * 7"}'},
        "thought_signature": "opaque-signature",  # Gemini refuses the next step without it
    }
    router.queued = [completion({"role": "assistant", "content": None, "tool_calls": [call]})]
    router.reply = completion({"role": "assistant", "content": "Forty two."})

    assert voice.ask([], "What is six times seven?") == "Forty two."

    sent = router.requests[1][2]["messages"]
    assert sent[-2]["tool_calls"] == [call]
    assert sent[-1] == {"role": "tool", "tool_call_id": "call_1", "content": "42"}


class FakeObservation:
    def __init__(self, sink: list, kwargs: dict):
        self.kwargs, self.updates = kwargs, []
        sink.append(self)

    def update(self, **fields):
        self.updates.append(fields)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class FakeLangfuse:
    """Records each observation the app opens, in place of the real Langfuse client."""

    def __init__(self):
        self.observations: list = []

    def start_as_current_observation(self, **kwargs):
        return FakeObservation(self.observations, kwargs)


def tool_level(fake: FakeLangfuse, name: str) -> str:
    ((tool,),) = [[o] for o in fake.observations if o.kwargs["as_type"] == "tool" and o.kwargs["name"] == name]
    return tool.updates[-1]["level"]


BOOKING_CALL = {
    "id": "call_book",
    "type": "function",
    "function": {
        "name": "add_booking",
        "arguments": '{"date": "2026-12-24", "time": "15:00", "title": "Dentist", "duration": 60}',
    },
}


def test_a_booking_that_is_saved_is_traced_as_a_normal_tool_call(router, monkeypatch):
    fake = FakeLangfuse()
    monkeypatch.setattr("voice.langfuse", fake)
    router.queued = [
        completion({"role": "assistant", "content": None, "tool_calls": [BOOKING_CALL]}),
        {"id": 1, "date": "2026-12-24", "time": "15:00", "title": "Dentist", "duration": 60,
         "members": ["Alice"], "things": []},
    ]
    router.reply = completion({"role": "assistant", "content": "Booked."})

    voice.ask([], "Book the dentist at 3pm on Thursday for an hour")

    assert tool_level(fake, "add_booking") == "DEFAULT"


def test_a_booking_that_fails_is_traced_as_an_error(router, monkeypatch):
    fake = FakeLangfuse()
    monkeypatch.setattr("voice.langfuse", fake)
    monkeypatch.setenv("BOOKINGS_API_URL", "http://127.0.0.1:9")  # nothing listens on the discard port
    router.queued = [completion({"role": "assistant", "content": None, "tool_calls": [BOOKING_CALL]})]
    router.reply = completion({"role": "assistant", "content": "Sorry, that failed."})

    voice.ask([], "Book the dentist at 3pm on Thursday for an hour")

    assert tool_level(fake, "add_booking") == "ERROR"
