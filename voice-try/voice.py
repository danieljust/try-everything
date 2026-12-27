"""Ask a model a question with your voice and hear the answer.

Speech to text: faster-whisper, running on this machine.
Model: Gemini, through the FreeLLMAPI router running on this machine.
Text to speech: Kokoro, or the macOS `say` command if its files are missing.
"""

import ast
import datetime
import hashlib
import http.client
import json
import operator
import os
import socket
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

import numpy as np
import sounddevice as sd
from dotenv import load_dotenv
from faster_whisper import WhisperModel
from kokoro_onnx import Kokoro

# Tracing: Langfuse reads LANGFUSE_PUBLIC_KEY, LANGFUSE_SECRET_KEY and LANGFUSE_BASE_URL from
# the environment or a .env file (here or in a parent folder). Without keys it switches itself
# off and the app works as before. Langfuse must be imported AFTER the .env file is loaded.
load_dotenv()
os.environ.setdefault("LANGFUSE_TRACING_ENVIRONMENT", "development")
from langfuse import get_client, propagate_attributes  # noqa: E402


langfuse = get_client()

MODEL = "auto:voice"  # the router's "voice" chain, which you set up (see README.md)
ROUTER_URL = "http://127.0.0.1:3001/v1/chat/completions"
WHISPER_MODEL = "base.en"  # use "base" for languages other than English
SAMPLE_RATE = 16_000  # what Whisper expects
KOKORO_MODEL = Path(__file__).parent / "models" / "kokoro-v1.0.onnx"
KOKORO_VOICES = Path(__file__).parent / "models" / "voices-v1.0.bin"
VOICE = "af_heart"
DEFAULT_BOOKINGS_API_URL = "http://127.0.0.1:8000"  # override with BOOKINGS_API_URL
DEFAULT_BOOKINGS_MEMBER = "Alice"  # override with BOOKINGS_MEMBER: the member every booking from this app is for
DEFAULT_BOOKINGS_PIN = "1234"  # override with BOOKINGS_PIN: that member's PIN, for signing in to the backend
BOOKINGS_TIMEOUT = 10  # seconds
BOOKINGS_TOKENS: dict = {}  # (backend address, member) -> token. In memory only: a restart signs in again.
REFUSED_SIGN_INS: set = set()  # (address, member, digest of PIN) the backend refused with a 401. In memory only.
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


UNSURE = "the booking may or may not have been saved. Check with list_bookings before trying again."


class BookingsError(ValueError):
    """A booking call failed. run_tool turns the message into the tool's "Error: ..." result."""


class SignedOut(BookingsError):
    """The backend refused the token with a 401. It saved nothing, so the call may be made again once."""


def reply_body(error: urllib.error.HTTPError):
    """The JSON body of an error reply, or None when there isn't a readable one."""
    try:
        return json.loads(error.read())
    except (ValueError, OSError, http.client.HTTPException):
        return None


def rejection_reason(error: urllib.error.HTTPError, body) -> str:
    try:
        problems = body["detail"]
        return "; ".join(f"{problem['loc'][-1]}: {problem['msg']}" for problem in problems)
    except (KeyError, IndexError, TypeError):
        return error.reason


def clash_text(body) -> str | None:
    """The 409 reply names the booking already there and who or what is busy, so the model can tell the user."""
    try:
        clash = body["clashing_booking"]
        busy = ", ".join(body["busy"]) or "nobody or nothing named"
        return (
            f"clashes with {clash['title']} at {clash['time']} for {clash['duration']} minutes "
            f"(id {clash['id']}), busy: {busy}, so nothing was booked."
        )
    except (KeyError, TypeError):
        return None


def booking_failure(message: str, writing: bool) -> BookingsError:
    """When a booking may have reached the backend, say so, or the model will book it twice."""
    return BookingsError(f"{message}; {UNSURE}" if writing else message)


def bookings_base() -> str:
    return (os.environ.get("BOOKINGS_API_URL") or DEFAULT_BOOKINGS_API_URL).rstrip("/")


def bookings_pin() -> str:
    """The PIN for BOOKINGS_MEMBER: BOOKINGS_PIN from the settings, or 1234 when it is empty."""
    return (os.environ.get("BOOKINGS_PIN") or "").strip() or DEFAULT_BOOKINGS_PIN


def wrong_pin_text(member: str) -> str:
    return (
        f"the bookings service refused the sign-in as {member}: wrong member or PIN. "
        "Check BOOKINGS_MEMBER and BOOKINGS_PIN in .env."
    )


def sign_in(base: str, member: str) -> str:
    """Sign in as the member with the PIN from the settings, and keep the token. The PIN is never reported.

    A PIN the backend refused is remembered for this run, so it is not sent again. A lock (429) is not.
    """
    pin = bookings_pin()
    refusal = (base, member, hashlib.sha256(pin.encode()).hexdigest())
    if refusal in REFUSED_SIGN_INS:
        raise BookingsError(wrong_pin_text(member))
    body = {"member": member, "pin": pin}
    try:
        request = urllib.request.Request(
            base + "/login", data=json.dumps(body).encode(), headers={"Content-Type": "application/json"}
        )
        with urllib.request.urlopen(request, timeout=BOOKINGS_TIMEOUT) as response:
            reply = json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            REFUSED_SIGN_INS.add(refusal)
            raise BookingsError(wrong_pin_text(member)) from error
        if error.code == 429:
            raise BookingsError(
                f"too many wrong PINs for {member}, so the bookings service is not accepting sign-in for a few "
                "minutes. Wait before trying again."
            ) from error
        reason = rejection_reason(error, reply_body(error))
        raise BookingsError(f"the bookings service could not sign in as {member} ({error.code}): {reason}") from error
    except (OSError, http.client.HTTPException) as error:
        raise BookingsError(f"can't reach the bookings service at {base} ({error})") from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise BookingsError(f"the bookings service at {base} sent a sign-in reply that isn't JSON") from error
    except ValueError as error:  # a badly written address, so nothing was sent
        raise BookingsError(f"bad address for the bookings service: {base} ({error})") from error
    token = reply.get("token") if isinstance(reply, dict) else None
    if not isinstance(token, str) or not token:
        raise BookingsError("the bookings service sent a sign-in reply without a token")
    BOOKINGS_TOKENS[(base, member)] = token
    return token


def send(base: str, path: str, body: dict | None, token: str):
    """One call to the bookings backend with the token: POST when there is a body, GET otherwise."""
    writing = body is not None
    try:
        request = urllib.request.Request(
            base + path,
            data=json.dumps(body).encode() if writing else None,
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        with urllib.request.urlopen(request, timeout=BOOKINGS_TIMEOUT) as response:
            return json.load(response)
    except urllib.error.HTTPError as error:
        if error.code == 401:
            raise SignedOut("the bookings service did not accept the sign-in (401)") from error
        reply = reply_body(error)
        if error.code == 409 and (clash := clash_text(reply)):
            raise BookingsError(clash) from error  # refused, so nothing was saved; the model decides what next
        reason = rejection_reason(error, reply)
        if error.code < 500:  # refused, so nothing was saved
            raise BookingsError(f"the bookings service rejected the request ({error.code}): {reason}") from error
        raise booking_failure(f"the bookings service failed ({error.code}): {reason}", writing) from error
    except (OSError, http.client.HTTPException) as error:  # not running, too slow, or hung up
        never_sent = isinstance(getattr(error, "reason", None), (ConnectionRefusedError, socket.gaierror))
        message = f"can't reach the bookings service at {base} ({error})"
        raise booking_failure(message, writing and not never_sent) from error
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise booking_failure(f"the bookings service at {base} sent a reply that isn't JSON", writing) from error
    except ValueError as error:  # a badly written address, so nothing was sent
        raise BookingsError(f"bad address for the bookings service: {base} ({error})") from error


def bookings_api(path: str, body: dict | None = None):
    """Call the bookings backend as the member in the settings. Signs in first if needed.

    A refused token gets one more sign-in and one more try. A wrong PIN or a second refusal is reported.
    """
    base, member = bookings_base(), bookings_member()
    token = BOOKINGS_TOKENS.get((base, member)) or sign_in(base, member)
    try:
        return send(base, path, body, token)
    except SignedOut:
        BOOKINGS_TOKENS.pop((base, member), None)
    return send(base, path, body, sign_in(base, member))


def bookings_member() -> str:
    """The member this app books for: BOOKINGS_MEMBER from the settings, or Alice when it is empty."""
    return (os.environ.get("BOOKINGS_MEMBER") or "").strip() or DEFAULT_BOOKINGS_MEMBER


def join_names(names: list[str]) -> str:
    """Names for a sentence: "Alice", "Alice and Bob", "Alice, Bob and Carol", or "none"."""
    if not names:
        return "none"
    if len(names) == 1:
        return names[0]
    return f"{', '.join(names[:-1])} and {names[-1]}"


def add_booking(date: str, time: str, title: str, duration: int | None = None) -> str:
    """Book through the backend, which validates the values. Without a duration it assumes 30 minutes."""
    body = {"date": date, "time": time, "title": title, "members": [bookings_member()]}
    if duration is not None:
        body["duration"] = duration
    saved = bookings_api("/bookings", body)
    try:
        return (
            f"Booked: {saved['date']} {saved['time']} {saved['title']} "
            f"({saved['duration']} minutes, id {saved['id']}). "
            f"Members: {join_names(saved['members'])}. Things: {join_names(saved['things'])}."
        )
    except (KeyError, TypeError) as error:
        raise booking_failure("the bookings service sent an unexpected reply", writing=True) from error


def list_bookings(date: str) -> str:
    """Read one day's bookings from the backend, which returns them in time order."""
    bookings = bookings_api("/bookings?" + urllib.parse.urlencode({"dayFrom": date, "dayTo": date}))
    try:
        if not isinstance(bookings, list):  # or an odd reply would read as an empty day
            raise TypeError("not a list")
        entries = [
            f"{booking['time']} {booking['title']} ({booking['duration']} minutes; "
            f"members: {join_names(booking['members'])}; things: {join_names(booking['things'])})"
            for booking in bookings
        ]
    except (KeyError, TypeError) as error:
        raise BookingsError("the bookings service sent an unexpected reply") from error
    if not entries:
        return f"No bookings on {date}."
    return f"Bookings on {date}: " + "; ".join(entries)


CONCRETE_DATE = (
    "Call get_current_time first if the day is relative, such as 'Thursday' or 'tomorrow', "
    "and pass a concrete date."
)
DATE_PARAMETER = {"type": "string", "description": "YYYY-MM-DD, e.g. '2026-12-24'."}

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
    "add_booking": (add_booking, {
        "description": (
            "Create a booking for this app's own member, set in the settings. It cannot book for other people "
            "or add things, so say that if asked. Give the duration in minutes; 'all day' means time '00:00' "
            f"and duration 1440. {CONCRETE_DATE}"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "date": DATE_PARAMETER,
                "time": {"type": "string", "description": "24-hour HH:MM, e.g. '12:00'."},
                "title": {"type": "string", "description": "Short title, e.g. 'Lunch with Stefan'."},
                "duration": {
                    "type": "integer",
                    "description": "Length in minutes, e.g. 60 for an hour. Omit for 30 minutes.",
                },
            },
            "required": ["date", "time", "title"],
        },
    }),
    "list_bookings": (list_bookings, {
        "description": f"List what is booked on one day. {CONCRETE_DATE}",
        "parameters": {
            "type": "object",
            "properties": {"date": DATE_PARAMETER},
            "required": ["date"],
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
    """The router's unified key for local apps, not your Google key."""
    return os.environ.get("FREELLMAPI_API_KEY", "")


def chat(messages: list) -> dict:
    """One request to the router. Returns the model's reply message."""
    sent = [{"role": "system", "content": SYSTEM_PROMPT}] + messages
    body = {"model": MODEL, "messages": sent, "tools": TOOL_SCHEMAS}
    request = urllib.request.Request(
        ROUTER_URL,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {router_key()}"},
    )
    # One generation per model call, so each step of the tool loop shows its own tokens and output.
    with langfuse.start_as_current_observation(
        as_type="generation",
        name="generate-response",
        model=MODEL,  # replaced below by the model the router actually used
        input=sent,
        metadata={"tools_offered": ", ".join(TOOLS)},
    ) as generation:
        with urllib.request.urlopen(request, timeout=60) as response:
            reply = json.load(response)
        message = reply["choices"][0]["message"]
        usage = reply.get("usage") or {}
        generation.update(
            model=reply.get("model", MODEL),
            output=message,  # includes reasoning_content when the model returns its thinking
            usage_details={
                "input": usage.get("prompt_tokens", 0),
                "output": usage.get("completion_tokens", 0),
            },
        )
        return message


def readable(arguments: str):
    """Tool arguments as an object for the trace, or the raw text if they aren't valid JSON."""
    try:
        return json.loads(arguments or "{}")
    except ValueError:
        return arguments


def ask(history: list, question: str) -> str:
    """Send the question with the conversation so far, running any tools the model calls."""
    messages = history + [{"role": "user", "content": question}]

    with langfuse.start_as_current_observation(
        as_type="agent", name="answer-question", input=question
    ) as agent:
        for _ in range(MAX_TOOL_ROUNDS):
            message = chat(messages)
            calls = message.get("tool_calls")
            if not calls:
                answer = (message.get("content") or "").strip()
                if not answer:
                    agent.update(level="WARNING", status_message="empty answer")
                    return "Sorry, I didn't get an answer. Please ask again."
                history[:] = messages + [{"role": "assistant", "content": answer}]
                agent.update(output=answer)
                return answer

            messages.append(message)
            for call in calls:
                name, arguments = call["function"]["name"], call["function"].get("arguments", "")
                # Tool calls are siblings of the generation that asked for them.
                with langfuse.start_as_current_observation(
                    as_type="tool", name=name, input=readable(arguments), metadata={"tool_call_id": call["id"]}
                ) as tool:
                    result = run_tool(name, arguments)
                    tool.update(output=result, level="ERROR" if result.startswith("Error") else "DEFAULT")
                print(f"[tool] {name}({arguments}) -> {result}")
                messages.append({"role": "tool", "tool_call_id": call["id"], "content": result})

        agent.update(level="ERROR", status_message="tool loop hit MAX_TOOL_ROUNDS")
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
    session_id = f"voice-{uuid.uuid4().hex[:12]}"  # one conversation per program run

    while True:
        if input("\nPress Enter to ask a question, or type q to quit: ").strip().lower() == "q":
            break

        audio = record()

        # One trace per turn, starting once recording is done (the wait for you isn't traced).
        with langfuse.start_as_current_observation(as_type="span", name="voice-turn") as turn, \
                propagate_attributes(
                    session_id=session_id,
                    trace_name="voice-turn",
                    metadata={
                        "stt_model": WHISPER_MODEL,
                        "tts": "kokoro" if kokoro else "macos-say",
                        "audio_seconds": f"{len(audio) / SAMPLE_RATE:.1f}",
                    },
                ):
            with langfuse.start_as_current_observation(
                as_type="span", name="transcribe-speech", input={"audio_seconds": len(audio) / SAMPLE_RATE}
            ) as stt:
                question = transcribe(whisper, audio)
                stt.update(output=question)
            if not question:
                turn.update(level="WARNING", status_message="nothing heard")
                print("I didn't hear anything.")
                continue
            print(f"You: {question}")
            turn.update(input=question)  # the trace input is what you said, not raw audio

            print("Thinking...")
            try:
                answer = ask(history, question)
            except urllib.error.HTTPError as error:
                detail = error.read().decode(errors="replace")[:300]
                turn.update(level="ERROR", status_message=f"router error {error.code}", output=detail)
                print(f"Router error {error.code}: {detail}")
                continue
            except OSError as error:
                turn.update(level="ERROR", status_message=f"router unreachable: {error}")
                print("Can't reach the router. Start FreeLLMAPI (see README.md), then try again.")
                continue

            print(f"Model: {answer}")
            turn.update(output=answer)  # the trace output is what the model said
            with langfuse.start_as_current_observation(as_type="span", name="speak-answer", input=answer):
                speak(kokoro, answer)


if __name__ == "__main__":
    try:
        main()
    except (KeyboardInterrupt, EOFError):
        print()
    finally:
        langfuse.shutdown()  # sends any traces still waiting in the buffer
