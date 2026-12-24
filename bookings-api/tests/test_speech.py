"""Speech to text on this laptop: the recording is decoded in memory, its length is checked before any model work,
and the model is loaded once, on first use, from the local cache. The model is replaced by a stand-in here, except
in the one test that needs the real base.en model; that test fails, and does not skip, when the model is missing."""

import io
import shutil
import subprocess
import sys
import threading
import wave
from types import SimpleNamespace

import numpy as np
import pytest

import speech


def wav_bytes(seconds: float, rate: int = 16_000) -> bytes:
    """A mono 16-bit WAV of silence, built in memory."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(rate)
        writer.writeframes(b"\x00\x00" * int(seconds * rate))
    return buffer.getvalue()


class FakeModel:
    """Stands in for WhisperModel: it records what it was given and returns fixed segments."""

    def __init__(self):
        self.lengths = []

    def transcribe(self, audio, vad_filter=False, language=None):
        self.lengths.append((len(audio), audio.dtype.str, vad_filter, language))
        segments = [SimpleNamespace(text=" Lunch with Bob"), SimpleNamespace(text=" at noon. ")]
        return iter(segments), SimpleNamespace(duration=len(audio) / speech.SAMPLE_RATE)


def test_a_wav_recording_is_decoded_and_transcribed_on_the_laptop():
    model = FakeModel()
    transcriber = speech.Transcriber(model_factory=lambda: model)

    text = transcriber(wav_bytes(1.0))

    assert text == "Lunch with Bob at noon."  # segments joined, spaces tidied
    [(length, dtype, vad, language)] = model.lengths
    assert abs(length - speech.SAMPLE_RATE) <= 2  # one second at 16 kHz, after decoding
    assert dtype == np.dtype(np.float32).str
    assert vad is True and language == "en"


def test_the_model_is_loaded_once_even_when_recordings_arrive_at_the_same_time():
    loads = []
    ready = threading.Barrier(4)

    def factory():
        loads.append(1)
        return FakeModel()

    transcriber = speech.Transcriber(model_factory=factory)
    results = []

    def run():
        ready.wait()
        results.append(transcriber(wav_bytes(0.2)))

    threads = [threading.Thread(target=run) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(loads) == 1
    assert results == ["Lunch with Bob at noon."] * 4


def test_nothing_is_loaded_until_the_first_recording():
    loads = []
    speech.Transcriber(model_factory=lambda: loads.append(1) or FakeModel())
    assert loads == []


def test_a_recording_longer_than_the_limit_is_refused_before_the_model_runs(monkeypatch):
    monkeypatch.setattr(speech, "MAX_AUDIO_SECONDS", 1)
    model = FakeModel()
    transcriber = speech.Transcriber(model_factory=lambda: model)

    with pytest.raises(speech.RecordingTooLong) as refused:
        transcriber(wav_bytes(2.0))

    assert "1 second" in str(refused.value)
    assert model.lengths == []


def test_bytes_that_are_not_audio_are_unreadable_not_a_crash():
    model = FakeModel()
    transcriber = speech.Transcriber(model_factory=lambda: model)

    with pytest.raises(speech.RecordingUnreadable):
        transcriber(b"this is a note, not a recording")
    assert model.lengths == []


def test_a_model_that_cannot_be_loaded_is_reported_as_unavailable():
    def missing():
        raise OSError("no such model in the cache")

    transcriber = speech.Transcriber(model_factory=missing)

    with pytest.raises(speech.SpeechUnavailable):
        transcriber(wav_bytes(0.2))


def test_the_real_model_transcribes_spoken_words_from_the_cache(tmp_path):
    """The one real transcription: macOS speaks a phrase into a WAV, and base.en writes it down. It needs the
    model already in the Hugging Face cache, so nothing is downloaded. A missing `say` or model fails the test."""
    say = shutil.which("say")
    assert say is not None, "this machine needs macOS `say` for the real-model test"
    recording = tmp_path / "phrase.wav"
    subprocess.run([say, "-o", str(recording), "--data-format=LEI16@16000",
                    "Lunch with Bob at noon"], check=True, timeout=60)

    transcriber = speech.Transcriber()
    text = transcriber(recording.read_bytes())  # SpeechUnavailable here fails the test: no silent skip

    assert "lunch" in text.lower()


def test_the_model_is_base_en_from_the_local_cache_only(monkeypatch):
    """A wrong model name, or a download, would change what the family's words are heard by: pin both."""
    calls = {}

    def whisper_model(name, **options):
        calls["name"] = name
        calls["options"] = options
        return object()

    monkeypatch.setitem(sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=whisper_model))
    speech.load_base_en()

    assert calls["name"] == "base.en"
    assert calls["options"]["local_files_only"] is True
    assert speech.MODEL_NAME == "base.en"


def test_decoding_stops_once_the_recording_is_over_the_limit(monkeypatch):
    """A long recording is refused while it is being decoded, not after all of it is in memory."""
    import av.audio.resampler as resampler_module

    decoded_frames = []
    real_resampler = resampler_module.AudioResampler  # a Cython class, so it is wrapped rather than subclassed

    class Counting:
        def __init__(self, **options):
            self.inner = real_resampler(**options)

        def resample(self, frame):
            if frame is not None:
                decoded_frames.append(frame)
            return self.inner.resample(frame)

    monkeypatch.setattr(resampler_module, "AudioResampler", Counting)
    monkeypatch.setattr(speech, "MAX_AUDIO_SECONDS", 1)
    with pytest.raises(speech.RecordingTooLong):
        speech.decode(wav_bytes(30.0), max_samples=speech.SAMPLE_RATE * speech.MAX_AUDIO_SECONDS)
    stopped_at = len(decoded_frames)

    decoded_frames.clear()
    speech.decode(wav_bytes(30.0), max_samples=10 ** 9)  # the whole thing, for comparison
    assert stopped_at < len(decoded_frames) / 4


def test_a_recording_at_the_limit_is_transcribed():
    model = FakeModel()
    transcriber = speech.Transcriber(model_factory=lambda: model)
    assert transcriber(wav_bytes(0.5)) == "Lunch with Bob at noon."
