"""POST /transcribe: a signed-in Member sends the raw recording a phone browser made; the laptop returns the text.
The recording is never written to disk, logged or sent anywhere, and the limits are refused with a clear message."""

import logging
import os
import threading
import time

import pytest
from fastapi.testclient import TestClient

import speech
from main import create_app

SECRET_AUDIO = b"\x1aE\xdf\xa3" + b"family-secret-recording-bytes" * 4
WEBM = "audio/webm;codecs=opus"
LAPTOP = ("127.0.0.1", 50000)


class StandIn:
    """Stands in for the laptop's speech model: it records what it was given and answers with a fixed text."""

    def __init__(self, text="lunch with Bob at noon", raises=None):
        self.text = text
        self.raises = raises
        self.calls = []

    def __call__(self, data: bytes) -> str:
        self.calls.append(data)
        if self.raises is not None:
            raise self.raises
        return self.text


@pytest.fixture
def stand_in():
    return StandIn()


@pytest.fixture
def app_client(tmp_path, stand_in, sign_in):
    def make(transcriber=None):
        test_client = TestClient(
            create_app(db_path=tmp_path / "t.db", transcriber=transcriber or stand_in), client=LAPTOP)
        return test_client

    return make


def test_a_signed_out_request_is_refused_and_nothing_is_transcribed(app_client, stand_in):
    with app_client() as test_client:
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})

    assert reply.status_code == 401
    assert stand_in.calls == []


def test_a_signed_in_member_gets_the_text_of_the_recording(app_client, stand_in, sign_in):
    with app_client() as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})

    assert reply.status_code == 200
    assert reply.json() == {"text": "lunch with Bob at noon"}
    assert stand_in.calls == [SECRET_AUDIO]  # the exact bytes the phone sent


def test_an_mp4_recording_from_an_iphone_is_accepted(app_client, stand_in, sign_in):
    with app_client() as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": "audio/mp4"})

    assert reply.status_code == 200
    assert len(stand_in.calls) == 1


def test_something_that_is_not_audio_is_refused(app_client, stand_in, sign_in):
    with app_client() as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=b"hello", headers={"Content-Type": "text/plain"})

    assert reply.status_code == 415
    assert "audio" in reply.json()["detail"].lower()
    assert stand_in.calls == []


def test_an_empty_recording_is_refused(app_client, stand_in, sign_in):
    with app_client() as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=b"", headers={"Content-Type": WEBM})

    assert reply.status_code == 422
    assert "empty" in reply.json()["detail"].lower()
    assert stand_in.calls == []


def test_a_recording_over_the_size_limit_is_refused_by_its_length_header(app_client, stand_in, sign_in, monkeypatch):
    monkeypatch.setattr(speech, "MAX_AUDIO_BYTES", 100)
    with app_client() as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=b"x" * 101, headers={"Content-Type": WEBM})

    assert reply.status_code == 413
    assert "too large" in reply.json()["detail"].lower()
    assert stand_in.calls == []


def test_a_recording_over_the_size_limit_is_refused_even_without_a_length_header(
        app_client, stand_in, sign_in, monkeypatch):
    monkeypatch.setattr(speech, "MAX_AUDIO_BYTES", 100)

    def chunks():
        for _ in range(5):
            yield b"x" * 30  # 150 bytes, sent without Content-Length

    with app_client() as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=chunks(), headers={"Content-Type": WEBM})

    assert reply.status_code == 413
    assert stand_in.calls == []


def test_a_recording_that_cannot_be_read_gets_the_reason(app_client, sign_in):
    with app_client(StandIn(raises=speech.RecordingUnreadable("The recording could not be read. Try again."))) \
            as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})

    assert reply.status_code == 422
    assert reply.json()["detail"] == "The recording could not be read. Try again."


def test_a_recording_longer_than_the_limit_gets_the_reason(app_client, sign_in):
    with app_client(StandIn(raises=speech.RecordingTooLong("Recordings can be at most 60 seconds."))) as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})

    assert reply.status_code == 422
    assert "60 seconds" in reply.json()["detail"]


def test_a_laptop_without_its_speech_model_says_so(app_client, sign_in):
    with app_client(StandIn(raises=speech.SpeechUnavailable("Speech is not set up on this laptop."))) as test_client:
        sign_in(test_client)
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})

    assert reply.status_code == 503
    assert reply.json()["detail"] == "Speech is not set up on this laptop."


def test_the_recording_is_never_written_to_disk_or_logged(tmp_path, stand_in, sign_in, caplog):
    caplog.set_level(logging.DEBUG)
    app = create_app(db_path=tmp_path / "disk.db", transcriber=stand_in)
    with TestClient(app, client=LAPTOP) as test_client:
        sign_in(test_client)
        before = sorted(os.path.relpath(os.path.join(root, name), tmp_path)
                        for root, _, names in os.walk(tmp_path) for name in names)
        reply = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})
        after = sorted(os.path.relpath(os.path.join(root, name), tmp_path)
                       for root, _, names in os.walk(tmp_path) for name in names)

    assert reply.status_code == 200
    assert after == before  # no file was created, not even a temporary one
    for root, _, names in os.walk(tmp_path):
        for name in names:
            with open(os.path.join(root, name), "rb") as stored:
                assert b"family-secret-recording" not in stored.read()
    assert b"family-secret-recording" not in caplog.text.encode()


def test_the_recording_is_never_sent_to_the_model_router_or_langfuse(tmp_path, stand_in, sign_in):
    routed = []
    app = create_app(db_path=tmp_path / "net.db", transcriber=stand_in, router=lambda body: routed.append(body))
    with TestClient(app, client=LAPTOP) as test_client:
        sign_in(test_client)
        test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})

    assert routed == []


def test_one_recording_runs_and_one_waits_and_a_third_is_refused_at_once(tmp_path, sign_in):
    """Two recordings may be in hand at once (one being transcribed, one waiting for it); a third gets 503 straight
    away, without a worker thread or a turn at the model."""
    release = threading.Event()
    started = threading.Semaphore(0)

    class Blocking:
        def __call__(self, data: bytes) -> str:
            started.release()
            assert release.wait(10), "the test never let the recording finish"
            return "lunch"

    app = create_app(db_path=tmp_path / "busy.db", transcriber=Blocking())
    results = []
    with TestClient(app, client=LAPTOP) as test_client:
        sign_in(test_client)

        def send():
            results.append(test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM}))

        first = threading.Thread(target=send)
        second = threading.Thread(target=send)
        first.start()
        assert started.acquire(timeout=10)  # the first recording is being transcribed
        second.start()
        time.sleep(0.5)  # the second is admitted and waits for the model
        third = test_client.post("/transcribe", content=SECRET_AUDIO, headers={"Content-Type": WEBM})
        release.set()
        first.join(10)
        second.join(10)

    assert third.status_code == 503
    assert "busy" in third.json()["detail"].lower()
    assert sorted(reply.status_code for reply in results) == [200, 200]


def test_a_refused_recording_leaves_the_admission_free_for_the_next(tmp_path, sign_in, monkeypatch):
    """Admission is released however a recording ends, so a refused one does not use up a place."""
    monkeypatch.setattr(speech, "MAX_AUDIO_BYTES", 100)
    stand_in = StandIn()
    app = create_app(db_path=tmp_path / "free.db", transcriber=stand_in)
    with TestClient(app, client=LAPTOP) as test_client:
        sign_in(test_client)
        for _ in range(3):
            assert test_client.post("/transcribe", content=b"x" * 101, headers={"Content-Type": WEBM}).status_code == 413
        assert test_client.post("/transcribe", content=b"x" * 50, headers={"Content-Type": WEBM}).status_code == 200
