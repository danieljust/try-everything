"""Speech on this laptop: to text with faster-whisper's base.en model from the local Hugging Face cache, and back
with Kokoro (see Speaker at the end).

A recording is decoded in memory. Its length is checked before the model runs, and it is never written to disk,
logged or sent anywhere. The model is loaded once, on first use, and one recording is transcribed at a time.
"""

import importlib.util
import io
import os
import threading
import wave
from pathlib import Path

MODEL_NAME = "base.en"  # the same model as voice-try/voice.py
SAMPLE_RATE = 16_000  # what Whisper expects
MAX_AUDIO_BYTES = 5 * 1024 * 1024  # a minute of phone audio is well under this
MAX_AUDIO_SECONDS = 60


class SpeechError(Exception):
    """A recording that cannot be turned into text. The message is for the Member."""


class RecordingUnreadable(SpeechError):
    pass


class RecordingTooLong(SpeechError):
    pass


class SpeechUnavailable(SpeechError):
    pass


def seconds_text(seconds: int) -> str:
    return f"{seconds} second" if seconds == 1 else f"{seconds} seconds"


def load_base_en():
    """The base.en model from the local cache. It is never downloaded here."""
    from faster_whisper import WhisperModel

    return WhisperModel(MODEL_NAME, device="cpu", compute_type="int8", local_files_only=True)


def decode(data: bytes, max_samples: int | None = None):
    """The recording as 16 kHz mono float32 samples, from any format PyAV reads (webm, mp4, wav). In memory only.

    Decoding stops as soon as the recording is longer than max_samples, so a long recording is never decoded whole.
    """
    import av
    import numpy as np
    from av.audio.resampler import AudioResampler

    if max_samples is None:
        max_samples = MAX_AUDIO_SECONDS * SAMPLE_RATE  # read now, so a test can change the limit
    too_long = RecordingTooLong(f"Recordings can be at most {seconds_text(MAX_AUDIO_SECONDS)}. Try a shorter one.")
    try:
        chunks = []
        total = 0
        with av.open(io.BytesIO(data)) as container:
            stream = container.streams.audio[0]
            resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            for frame in container.decode(stream):
                for converted in resampler.resample(frame):
                    array = converted.to_ndarray()
                    total += array.shape[1]
                    if total > max_samples:
                        raise too_long
                    chunks.append(array)
            for converted in resampler.resample(None):  # whatever the resampler still holds
                array = converted.to_ndarray()
                total += array.shape[1]
                if total > max_samples:
                    raise too_long
                chunks.append(array)
        samples = np.concatenate(chunks, axis=1)[0] if chunks else np.zeros(0, dtype=np.int16)
    except RecordingTooLong:
        raise
    except Exception:  # the error text could hold the recording's details, so none of it is kept
        raise RecordingUnreadable("The recording could not be read. Try again.") from None
    if samples.size == 0:
        raise RecordingUnreadable("The recording has no sound. Try again.")
    return samples.astype(np.float32) / 32768.0


class Admission:
    """How many recordings may be in hand at once: one being transcribed and one waiting for it. A recording that
    arrives after that is refused at once, so it holds no worker thread."""

    def __init__(self, limit: int = 2):
        self._limit = limit
        self._count = 0
        self._lock = threading.Lock()

    def enter(self) -> bool:
        with self._lock:
            if self._count >= self._limit:
                return False
            self._count += 1
            return True

    def leave(self) -> None:
        with self._lock:
            self._count -= 1


class Transcriber:
    """Called with the recording's bytes, returns its text. Thread-safe; the model is loaded on the first call."""

    def __init__(self, model_factory=None):
        self._factory = model_factory or load_base_en
        self._lock = threading.Lock()
        self._model = None

    def __call__(self, data: bytes) -> str:
        audio = decode(data)
        with self._lock:
            if self._model is None:
                try:
                    self._model = self._factory()
                except Exception:
                    raise SpeechUnavailable(
                        "Speech is not set up on this laptop: the base.en model is not in the local cache."
                    ) from None
            segments, _ = self._model.transcribe(audio, vad_filter=True, language="en")
            text = " ".join(segment.text for segment in segments)
        return " ".join(text.split())


# Text to speech: Kokoro, on this laptop, with the model files voice-try/README.md says to download. Nothing is sent
# anywhere and nothing is written to disk or logged. Without the files or the package, the phone uses its own voice.

VOICE = "af_heart"  # the same voice as voice-try/voice.py
MAX_SPOKEN_CHARACTERS = 1500  # a longer reply is read by the phone's own voice


def kokoro_folder() -> Path:
    return Path(os.environ.get("KOKORO_DIR") or Path(__file__).parent.parent / "voice-try" / "models")


class Speaker:
    """Called with text, returns it spoken as a WAV file. Thread-safe; the model is loaded on the first call and
    one reply is made at a time."""

    def __init__(self, model_factory=None):
        self._factory = model_factory
        self._lock = threading.Lock()
        self._model = None

    def available(self) -> bool:
        if self._factory:
            return True
        folder = kokoro_folder()
        return (importlib.util.find_spec("kokoro_onnx") is not None
                and (folder / "kokoro-v1.0.onnx").is_file() and (folder / "voices-v1.0.bin").is_file())

    def _load(self):
        if self._factory:
            return self._factory()
        from kokoro_onnx import Kokoro

        folder = kokoro_folder()
        return Kokoro(str(folder / "kokoro-v1.0.onnx"), str(folder / "voices-v1.0.bin"))

    def __call__(self, text: str) -> bytes:
        import numpy as np

        unavailable = SpeechUnavailable("The laptop's voice is not set up.")
        if not self.available():
            raise unavailable
        with self._lock:
            try:
                if self._model is None:
                    self._model = self._load()
                samples, rate = self._model.create(text, voice=VOICE, lang="en-us")
            except Exception:  # the error text could hold the reply, so none of it is kept
                raise unavailable from None
        output = io.BytesIO()
        with wave.open(output, "wb") as sound:
            sound.setnchannels(1)
            sound.setsampwidth(2)
            sound.setframerate(rate)
            sound.writeframes((np.clip(samples, -1, 1) * 32767).astype(np.int16).tobytes())
        return output.getvalue()
