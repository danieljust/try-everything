"""Ask a model a question with your voice and hear the answer.

Speech to text: faster-whisper, running on this machine.
Model: Gemini, through the Free-LLM router running on this machine.
Text to speech: Kokoro, or the macOS `say` command if its files are missing.
"""

import ast
import datetime
import json
import operator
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
CALENDAR = Path(__file__).parent / "calendar.md"
SYSTEM_PROMPT = (
    "Your answers are read aloud by a text-to-speech voice. Reply in a few short "
    "spoken sentences, in plain text with no markdown, lists, code or emoji. "
    "The questions come from speech recognition, so expect small transcription errors."
)
MAX_TOOL_ROUNDS = 5  # stop a model that keeps calling tools without answering

OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
    ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def get_current_time() -> str:
    return datetime.datetime.now().astimezone().strftime("%A, %d %B %Y, %H:%M (%Z)")


def calculate(expression: str) -> str:
    """Evaluate plain arithmetic. Walks the syntax tree, so it never runs arbitrary code."""

    def evaluate(node):
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in OPERATORS:
            left, right = evaluate(node.left), evaluate(node.right)
            if isinstance(node.op, ast.Pow) and abs(right) > 100:
                raise ValueError("exponent too large")
            return OPERATORS[type(node.op)](left, right)
        if isinstance(node, ast.UnaryOp) and type(node.op) in OPERATORS:
            return OPERATORS[type(node.op)](evaluate(node.operand))
        raise ValueError("only numbers and + - * / // % ** are allowed")

    try:
        return str(evaluate(ast.parse(expression, mode="eval").body))
    except (SyntaxError, ValueError, ZeroDivisionError, OverflowError) as error:
        return f"Error: {error}"


def add_calendar_event(day: str, time: str, title: str) -> str:
    """Append one row to calendar.md."""
    cells = [" ".join(str(value).replace("|", "/").split()) for value in (day, time, title)]
    if not all(cells):
        return "Error: day, time and title are all required"
    with CALENDAR.open("a") as file:
        file.write("| " + " | ".join(cells) + " |\n")
    return f"Added: {cells[0]} {cells[1]} {cells[2]}"


# Each tool: the function the model can call, and the schema the model is shown.
TOOLS = {
    "get_current_time": (get_current_time, {
        "description": "Get the current local date and time on the user's computer.",
        "parameters": {"type": "object", "properties": {}},
    }),
    "calculate": (calculate, {
        "description": "Evaluate an arithmetic expression such as '12.5 * (3 + 4)'.",
        "parameters": {
            "type": "object",
            "properties": {"expression": {"type": "string", "description": "The expression to evaluate."}},
            "required": ["expression"],
        },
    }),
    "add_calendar_event": (add_calendar_event, {
        "description": (
            "Book an event in the user's calendar file. Call get_current_time first if the day "
            "is relative or ambiguous, so the right date is used."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "day": {"type": "string", "description": "Weekday and date, e.g. 'Thursday 24 December 2026'."},
                "time": {"type": "string", "description": "24-hour time, e.g. '12:00'."},
                "title": {"type": "string", "description": "Short title, e.g. 'Lunch with Stefan'."},
            },
            "required": ["day", "time", "title"],
        },
    }),
}
TOOL_SCHEMAS = [{"type": "function", "function": {"name": name, **schema}} for name, (_, schema) in TOOLS.items()]


def run_tool(name: str, arguments: str) -> str:
    """Run one tool call from the model. Errors go back to the model as text."""
    if name not in TOOLS:
        return f"Error: unknown tool {name}"
    try:
        return str(TOOLS[name][0](**json.loads(arguments or "{}")))
    except (ValueError, TypeError) as error:
        return f"Error: {error}"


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


def chat(messages: list) -> dict:
    """One request to the router. Returns the model's reply message."""
    body = {
        "model": MODEL,
        "messages": [{"role": "system", "content": SYSTEM_PROMPT}] + messages,
        "tools": TOOL_SCHEMAS,
    }
    request = urllib.request.Request(
        ROUTER_URL,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {router_key()}"},
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)["choices"][0]["message"]


def ask(history: list, question: str) -> str:
    """Send the question with the conversation so far, running any tools the model calls."""
    messages = history + [{"role": "user", "content": question}]

    for _ in range(MAX_TOOL_ROUNDS):
        message = chat(messages)
        calls = message.get("tool_calls")
        if not calls:
            answer = (message.get("content") or "").strip()
            if not answer:
                return "Sorry, I didn't get an answer. Please ask again."
            history[:] = messages + [{"role": "assistant", "content": answer}]
            return answer

        messages.append(message)
        for call in calls:
            name, arguments = call["function"]["name"], call["function"].get("arguments", "")
            result = run_tool(name, arguments)
            print(f"[tool] {name}({arguments}) -> {result}")
            messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

    return "Sorry, I got stuck using my tools. Please ask again."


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
