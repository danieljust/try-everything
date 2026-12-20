"""Ask a model a question with your voice and hear the answer.

Speech to text: faster-whisper, running on this machine.
Model: Gemini, through the Free-LLM router running on this machine.
Text to speech: Kokoro, or the macOS `say` command if its files are missing.
"""

import json
import os
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import sounddevice as sd
from faster_whisper import WhisperModel
from kokoro_onnx import Kokoro

MODEL = "chain:voice"  # Google only; see `free-llm chain list`
ROUTER_URL = "http://127.0.0.1:4000/v1/chat/completions"
ROUTER_CONFIG = Path.home() / ".free-llm" / "config.json"
WHISPER_MODEL = "base.en"  # use "base" for languages other than English
SAMPLE_RATE = 16_000  # what Whisper expects
KOKORO_MODEL = Path(__file__).parent / "models" / "kokoro-v1.0.onnx"
KOKORO_VOICES = Path(__file__).parent / "models" / "voices-v1.0.bin"
VOICE = "af_heart"
SYSTEM_PROMPT = (
    "Your answers are read aloud by a text-to-speech voice. Reply in a few short "
    "spoken sentences, in plain text with no markdown, lists, code or emoji. "
    "The questions come from speech recognition, so expect small transcription errors."
)


def record() -> np.ndarray:
    """Record from the default microphone until Enter is pressed."""
    chunks = []

    def collect(data, frames, time, status):
        chunks.append(data.copy())

    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", callback=collect):
        input("Listening... press Enter when you're done.")

    if not chunks:
        return np.zeros(0, dtype="float32")
    return np.concatenate(chunks).flatten()


def transcribe(whisper: WhisperModel, audio: np.ndarray) -> str:
    segments, _ = whisper.transcribe(audio, vad_filter=True)
    return " ".join(segment.text.strip() for segment in segments).strip()


def router_key() -> str:
    """The router's own password for local apps, not your Google key."""
    key = os.environ.get("FREE_LLM_API_KEY")
    if key:
        return key
    try:
        return json.loads(ROUTER_CONFIG.read_text())["api_key"]
    except (OSError, ValueError, KeyError):
        return ""


def ask(history: list, question: str) -> str:
    """Send the question with the conversation so far and return the answer."""
    messages = history + [{"role": "user", "content": question}]
    body = {"model": MODEL, "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages}
    request = urllib.request.Request(
        ROUTER_URL,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {router_key()}"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        reply = json.load(response)

    answer = (reply["choices"][0]["message"].get("content") or "").strip()
    if not answer:
        return "Sorry, I didn't get an answer. Please ask again."

    history[:] = messages + [{"role": "assistant", "content": answer}]
    return answer


def load_voice() -> Kokoro | None:
    if KOKORO_MODEL.exists() and KOKORO_VOICES.exists():
        return Kokoro(str(KOKORO_MODEL), str(KOKORO_VOICES))
    print("Kokoro files not found in models/, so using the macOS voice.")
    return None


def speak(kokoro: Kokoro | None, text: str) -> None:
    if kokoro is None:
        # Text goes through stdin so an answer starting with "-" isn't read as an option.
        subprocess.run(["say"], input=text, text=True, check=False)
        return
    samples, sample_rate = kokoro.create(text, voice=VOICE, lang="en-us")
    sd.play(samples, sample_rate)
    sd.wait()


def main() -> None:
    print("Loading speech recognition (the first run downloads the model)...")
    whisper = WhisperModel(WHISPER_MODEL, device="cpu", compute_type="int8")
    kokoro = load_voice()
    history: list = []

    while True:
        if input("\nPress Enter to ask a question, or type q to quit: ").strip().lower() == "q":
            break

        question = transcribe(whisper, record())
        if not question:
            print("I didn't hear anything.")
            continue
        print(f"You: {question}")

        print("Thinking...")
        try:
            answer = ask(history, question)
        except urllib.error.HTTPError as error:
            print(f"Router error {error.code}: {error.read().decode(errors='replace')[:300]}")
            continue
        except OSError:
            print("Can't reach the router. Run `free-llm start --daemon`, then try again.")
            continue

        print(f"Model: {answer}")
        speak(kokoro, answer)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()
