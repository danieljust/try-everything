"""Speech to text on this laptop, with faster-whisper's base.en model from the local Hugging Face cache.

A recording is decoded in memory. Its length is checked before the model runs, and it is never written to disk,
logged or sent anywhere. The model is loaded once, on first use, and one recording is transcribed at a time.
"""

import io
import threading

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


def decode(data: bytes):
    """The recording as 16 kHz mono float32 samples, from any format PyAV reads (webm, mp4, wav). In memory only."""
    import av
    import numpy as np
    from av.audio.resampler import AudioResampler

    try:
        chunks = []
        with av.open(io.BytesIO(data)) as container:
            stream = container.streams.audio[0]
            resampler = AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
            for frame in container.decode(stream):
                for converted in resampler.resample(frame):
                    chunks.append(converted.to_ndarray())
            for converted in resampler.resample(None):  # whatever the resampler still holds
                chunks.append(converted.to_ndarray())
        samples = np.concatenate(chunks, axis=1)[0] if chunks else np.zeros(0, dtype=np.int16)
    except Exception:  # the error text could hold the recording's details, so none of it is kept
        raise RecordingUnreadable("The recording could not be read. Try again.") from None
    if samples.size == 0:
        raise RecordingUnreadable("The recording has no sound. Try again.")
    return samples.astype(np.float32) / 32768.0


class Transcriber:
    """Called with the recording's bytes, returns its text. Thread-safe; the model is loaded on the first call."""

    def __init__(self, model_factory=None):
        self._factory = model_factory or load_base_en
        self._lock = threading.Lock()
        self._model = None

    def __call__(self, data: bytes) -> str:
        audio = decode(data)
        if len(audio) > MAX_AUDIO_SECONDS * SAMPLE_RATE:
            raise RecordingTooLong(f"Recordings can be at most {seconds_text(MAX_AUDIO_SECONDS)}. Try a shorter one.")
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
