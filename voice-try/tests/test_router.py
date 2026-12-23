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
