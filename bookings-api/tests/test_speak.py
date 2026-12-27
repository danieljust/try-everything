"""POST /speech: a reply spoken on the laptop, with a stand-in in place of Kokoro."""

import io
import wave

import numpy as np
import pytest
from fastapi.testclient import TestClient

import speech
from main import create_app


class Voice:
    def __init__(self):
        self.said = []

    def create(self, text, voice, lang):
        self.said.append((text, voice))
        return np.array([0.0, 0.5, -2.0], dtype=np.float32), 24_000


def client(tmp_path, speaker, sign_in=True):
    api = TestClient(create_app(db_path=str(tmp_path / "speak.db"), speaker=speaker))
    if sign_in:
        assert api.post("/login", json={"member": "Alice", "pin": "1234"}).status_code == 200
    return api


def test_a_reply_comes_back_as_a_wav_made_on_the_laptop(tmp_path):
    voice = Voice()
    api = client(tmp_path, speech.Speaker(model_factory=lambda: voice))
    assert api.get("/speech").json() == {"available": True}
    reply = api.post("/speech", json={"text": "Booked Lunch."})
    assert reply.status_code == 200 and reply.headers["content-type"] == "audio/wav"
    assert reply.headers["cache-control"] == "no-store"
    with wave.open(io.BytesIO(reply.content)) as sound:
        assert (sound.getframerate(), sound.getnframes(), sound.getnchannels()) == (24_000, 3, 1)
    assert voice.said == [("Booked Lunch.", speech.VOICE)]


def test_without_the_model_files_it_says_so(tmp_path, monkeypatch):
    monkeypatch.setenv("KOKORO_DIR", str(tmp_path / "none"))
    api = client(tmp_path, speech.Speaker())
    assert api.get("/speech").json() == {"available": False}
    assert api.post("/speech", json={"text": "Hello"}).status_code == 503


@pytest.mark.parametrize("text", ["", "a" * (speech.MAX_SPOKEN_CHARACTERS + 1)])
def test_empty_and_overlong_text_is_refused(tmp_path, text):
    voice = Voice()
    api = client(tmp_path, speech.Speaker(model_factory=lambda: voice))
    assert api.post("/speech", json={"text": text}).status_code == 422
    assert voice.said == []


def test_only_a_signed_in_member_gets_speech(tmp_path):
    voice = Voice()
    api = client(tmp_path, speech.Speaker(model_factory=lambda: voice), sign_in=False)
    assert api.get("/speech").status_code == 401
    assert api.post("/speech", json={"text": "Hello"}).status_code == 401
    assert voice.said == []
