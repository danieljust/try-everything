"""The server the voice browser test starts: the real app, with a stand-in speech model in place of base.en.

The text the stand-in hears is whatever the file named by STAND_IN_TRANSCRIPT_FILE says when a recording arrives,
so a test can choose it between recordings. A file that says __unreadable__ makes the recording unreadable.
Each recording's size is appended to STAND_IN_RECEIVED_FILE, so a test can see that the audio arrived.
"""

import os
from pathlib import Path

import numpy as np

import speech
from main import create_app


class StandInSpeech:
    def __call__(self, data: bytes) -> str:
        with open(os.environ["STAND_IN_RECEIVED_FILE"], "a") as received:
            received.write(f"{len(data)}\n")
        text = Path(os.environ["STAND_IN_TRANSCRIPT_FILE"]).read_text().strip()
        if text == "__unreadable__":
            raise speech.RecordingUnreadable("The recording could not be read. Try again.")
        return text


class StandInVoice:
    """In place of Kokoro: half a second of silence, whatever the text."""

    def create(self, text: str, voice: str, lang: str):
        return np.zeros(12_000, dtype=np.float32), 24_000


def make_app():
    return create_app(transcriber=StandInSpeech(), speaker=speech.Speaker(model_factory=StandInVoice)
                      if os.environ.get("STAND_IN_VOICE") else None)
