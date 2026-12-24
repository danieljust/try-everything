"""Typed commands: one model call picks a tool; the backend does the rest.

What leaves this machine: the command with every Member name and every other personal detail replaced by a
placeholder (see ``mask``), one request to the router, and a trace of that masked request and the masked reply.
What the model returns is a tool name and arguments only. Every reply text is written here, from the database, and
placeholders are put back into the arguments locally.
"""

import datetime
import json
import os
import re
import secrets
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from langfuse import Langfuse
from presidio_analyzer import AnalyzerEngine
from presidio_anonymizer import AnonymizerEngine
from presidio_anonymizer.entities import OperatorConfig

DEFAULT_ROUTER_URL = "http://127.0.0.1:3001/v1/chat/completions"
DEFAULT_COMMAND_MODEL = "auto:voice"
DEFAULT_LANGFUSE_URL = "https://cloud.langfuse.com"
ROUTER_TIMEOUT = 60  # seconds
PROPOSAL_SECONDS = 300  # a proposal waits this long for its OK
COMMAND_LIMIT = 500  # characters
# What Presidio looks for. Dates, times, titles and Thing names are never masked.
ENTITIES = ["PERSON", "EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE", "IP_ADDRESS"]
# A placeholder as this module writes it: <KIND, six hex digits of this request's nonce, _, a number>.
PLACEHOLDER = re.compile(r"<[A-Z_]+[0-9a-f]{6}_[0-9]+>")

CANNOT_HELP_TEXT = ("I can only book, move, cancel and look up Bookings. Try something like "
                    "'lunch with Bob at noon on Friday'. Nothing was changed.")
NOTHING_CHANGED = "Nothing was changed."

TOOLS = [
    {"type": "function", "function": {
        "name": "create_booking",
        "description": "Book a new Booking. Members are the people in it; things are optional.",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "time": {"type": "string", "description": "24-hour HH:MM"},
            "title": {"type": "string"},
            "duration": {"type": "integer", "description": "minutes, at least 15; 30 if not said"},
            "members": {"type": "array", "items": {"type": "string"}, "minItems": 1},
            "things": {"type": "array", "items": {"type": "string"}},
        }, "required": ["date", "time", "title", "members"]},
    }},
    {"type": "function", "function": {
        "name": "move_booking",
        "description": "Change an existing Booking. Find it by its current date and title (and time if several). "
                       "Send only the fields that change; members and things, when sent, are the full new list.",
        "parameters": {"type": "object", "properties": {
            "current_date": {"type": "string", "description": "YYYY-MM-DD"},
            "current_title": {"type": "string"},
            "current_time": {"type": "string", "description": "24-hour HH:MM"},
            "new_date": {"type": "string", "description": "YYYY-MM-DD"},
            "new_time": {"type": "string", "description": "24-hour HH:MM"},
            "new_title": {"type": "string"},
            "duration": {"type": "integer"},
            "members": {"type": "array", "items": {"type": "string"}},
            "things": {"type": "array", "items": {"type": "string"}},
        }, "required": ["current_date", "current_title"]},
    }},
    {"type": "function", "function": {
        "name": "cancel_booking",
        "description": "Cancel a Booking for everyone. Find it by its date and title (and time if several).",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD"},
            "title": {"type": "string"},
            "time": {"type": "string", "description": "24-hour HH:MM"},
        }, "required": ["date", "title"]},
    }},
    {"type": "function", "function": {
        "name": "list_bookings",
        "description": "Look up the Bookings on one day. Changes nothing.",
        "parameters": {"type": "object", "properties": {
            "date": {"type": "string", "description": "YYYY-MM-DD"},
        }, "required": ["date"]},
    }},
    {"type": "function", "function": {
        "name": "cannot_help",
        "description": "Use this when the command is not about Bookings, or is too unclear to act on.",
        "parameters": {"type": "object", "properties": {}},
    }},
]
TOOL_NAMES = {entry["function"]["name"] for entry in TOOLS}


class RouterUnavailable(Exception):
    """The router did not answer, or did not answer with a reply. Says nothing of why, so nothing of the input leaks."""


class MaskingFailed(Exception):
    """Masking did not finish, so nothing may be sent."""


class Unclear(Exception):
    """A command that cannot be acted on. The message is for the Member and always ends with 'Nothing was changed.'"""

    def __init__(self, message: str):
        super().__init__(message)
        self.message = message


def system_prompt(today: datetime.date, me: str = "") -> str:
    who = (
        f"The person typing is {me}. Put them in members when the command says 'with' someone or names no "
        "Member; leave them out only when the command names other Members and nobody else. "
        if me else ""
    )
    return (
        "You turn one family member's typed command about Bookings into exactly one tool call. "
        "Never answer in words. "
        f"Today is {today.strftime('%A')} {today.isoformat()}; work out dates such as 'Friday' from it. "
        "Names that appear as placeholders like <MEMBER...> stand for people: copy the placeholder exactly "
        "and never invent a name. "
        f"{who}"
        "Titles and Thing names (such as the car or the PS5) are given as written. "
        "Use cannot_help when the command is not about Bookings."
    )


def request_body(model: str, masked_text: str, today: datetime.date, me: str = "") -> dict:
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": system_prompt(today, me)},
            {"role": "user", "content": masked_text},
        ],
        "tools": TOOLS,
        "tool_choice": "auto",
    }


def post_router(url: str, key: str, body: dict) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=ROUTER_TIMEOUT) as response:
            return json.load(response)
    except (OSError, ValueError):  # refused, timed out, HTTP error, or not JSON: all the same to the Member
        raise RouterUnavailable() from None


def router_settings() -> tuple[str, str, str]:
    """The router's URL, the key it wants, and the model to ask for; read from the environment."""
    return (
        os.environ.get("ROUTER_URL") or DEFAULT_ROUTER_URL,
        os.environ.get("FREELLMAPI_API_KEY", ""),
        os.environ.get("COMMAND_MODEL") or DEFAULT_COMMAND_MODEL,
    )


# --- masking ---

@dataclass
class Masked:
    text: str
    mapping: dict = field(default_factory=dict)  # placeholder -> the real text it stands for
    me: str = ""  # the placeholder for the person typing, or "" when none was given


_engines = {}


def analyze(text: str, entities: list[str]):
    """Presidio's analyzer, built once: the spaCy model it uses takes seconds to load."""
    if "analyzer" not in _engines:
        _engines["analyzer"] = AnalyzerEngine()
    return _engines["analyzer"].analyze(text=text, language="en", entities=entities)


def anonymize(text: str, results, operators: dict) -> str:
    if "anonymizer" not in _engines:
        _engines["anonymizer"] = AnonymizerEngine()
    return _engines["anonymizer"].anonymize(text=text, analyzer_results=results, operators=operators).text


def name_pattern(name: str) -> re.Pattern:
    """The name as a whole word, in any case; a possessive such as Alice's still has the name as a whole word."""
    return re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)


def member_words(member_names: list[str]) -> list[str]:
    """Each full name and each of its words, longest first, so a longer name is matched before its part."""
    words = set()
    for name in member_names:
        words.add(name)
        words.update(part for part in name.split() if part)
    return sorted((word for word in words if word), key=lambda word: (-len(word), word))


def mask(text: str, member_names: list[str], thing_names: list[str], me: str | None = None) -> Masked:
    """The command with personal data replaced, or MaskingFailed. Nothing is returned that might still name a Member.

    ``me`` is the name of the Member typing: it gets a placeholder of its own, so the model can name them without
    being shown their name.
    """
    try:
        return _mask(text, member_names, thing_names, me)
    except MaskingFailed:
        raise
    except Exception:  # whatever went wrong, the command is not sent, and no detail of it is kept
        raise MaskingFailed() from None


def _mask(text: str, member_names: list[str], thing_names: list[str], me: str | None) -> Masked:
    nonce = secrets.token_hex(3)
    mapping: dict[str, str] = {}

    def placeholder(kind: str, original: str) -> str:
        prefix = f"<{kind}{nonce}_"
        for key, value in mapping.items():  # the same text is the same placeholder within one command
            if value == original and key.startswith(prefix):
                return key
        number = sum(1 for key in mapping if key.startswith(prefix)) + 1
        key = f"{prefix}{number}>"
        mapping[key] = original
        return key

    me_token = placeholder("ME", me) if me else ""

    # Member names first, deterministically, in any case and with possessives, so Presidio never sees them.
    masked = text
    for word in member_words(member_names):
        masked = name_pattern(word).sub(lambda found: placeholder("MEMBER", found.group(0)), masked)

    # Then Presidio for the rest. A span that is a Thing name, or that touches a placeholder, is left alone.
    thing_keys = {name.casefold() for name in thing_names}
    protected = [found.span() for found in PLACEHOLDER.finditer(masked)]
    results = [
        found for found in analyze(masked, ENTITIES)
        if masked[found.start:found.end].casefold() not in thing_keys
        and not any(found.start < end and start < found.end for start, end in protected)
    ]
    if results:
        operators = {
            kind: OperatorConfig("custom", {"lambda": (lambda kind: lambda original: placeholder(kind, original))(kind)})
            for kind in ENTITIES
        }
        masked = anonymize(masked, results, operators)

    # Fail closed: if a Member name is still in the text, nothing is sent.
    for word in member_words(member_names):
        if name_pattern(word).search(masked):
            raise MaskingFailed()
    return Masked(text=masked, mapping=mapping, me=me_token)


def restore(value, mapping: dict):
    """The arguments with every placeholder put back to its real text. A placeholder this command did not make is refused."""
    if isinstance(value, str):
        restored = value
        for key, original in mapping.items():
            restored = restored.replace(key, original)
        if PLACEHOLDER.search(restored):
            raise Unclear(f"The command named something the agent could not read. {NOTHING_CHANGED}")
        return restored
    if isinstance(value, list):
        return [restore(item, mapping) for item in value]
    if isinstance(value, dict):
        return {key: restore(item, mapping) for key, item in value.items()}
    return value


# --- the model's reply ---

def parse_reply(reply) -> tuple[str, dict]:
    """The one tool call in a router reply: its name and its arguments. Anything else is Unclear."""
    try:
        message = reply["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise Unclear(f"The agent's answer could not be read. {NOTHING_CHANGED}") from None
    calls = message.get("tool_calls") or []
    if not calls:
        raise Unclear(CANNOT_HELP_TEXT)
    if len(calls) != 1:
        raise Unclear(f"Please ask for one change at a time. {NOTHING_CHANGED}")
    function = calls[0].get("function") or {}
    name = function.get("name")
    if name not in TOOL_NAMES:
        raise Unclear(f"The agent picked something it cannot do. {NOTHING_CHANGED}")
    arguments = function.get("arguments") or "{}"
    try:
        parsed = json.loads(arguments) if isinstance(arguments, str) else arguments
    except ValueError:
        raise Unclear(f"The agent's details could not be read. {NOTHING_CHANGED}") from None
    if not isinstance(parsed, dict):
        raise Unclear(f"The agent's details could not be read. {NOTHING_CHANGED}")
    return name, parsed


# --- tracing: only the masked request and the masked reply ---

class LangfuseTracer:
    def __init__(self, client):
        self.client = client

    def record(self, *, input, output, error=False, model=DEFAULT_COMMAND_MODEL):
        """Traces one model call. Never raises: a trace problem must not change what the Member sees."""
        try:
            with self.client.start_as_current_observation(
                as_type="generation", name="command-model", model=model, input=input,
            ) as generation:
                extra = {"level": "ERROR", "status_message": "router unavailable"} if error else {}
                generation.update(output=output, **extra)
        except Exception:
            return


def tracer_from_env():
    """A tracer when Langfuse keys are set, else None: without keys the app runs with no tracing at all."""
    public = os.environ.get("LANGFUSE_PUBLIC_KEY", "").strip()
    secret = os.environ.get("LANGFUSE_SECRET_KEY", "").strip()
    if not public or not secret:
        return None
    client = Langfuse(
        public_key=public, secret_key=secret,
        base_url=os.environ.get("LANGFUSE_BASE_URL") or DEFAULT_LANGFUSE_URL,
    )
    return LangfuseTracer(client)


# --- the words the backend writes ---

def day_text(iso: str) -> str:
    day = datetime.date.fromisoformat(iso)
    return f"{day.strftime('%A')} {day.isoformat()}"


def list_text(iso: str, bookings) -> str:
    if not bookings:
        return f"No Bookings on {day_text(iso)}."
    lines = [f"Bookings on {day_text(iso)}:"]
    for booking in bookings:
        things = f", with {', '.join(booking.things)}" if booking.things else ""
        lines.append(f"{booking.time} '{booking.title}' ({booking.duration} min) for "
                     f"{', '.join(booking.members)}{things}, made by {booking.made_by}.")
    return "\n".join(lines)


def understood_create(booking: dict) -> str:
    things = f", with {', '.join(booking['things'])}" if booking.get("things") else ""
    return (f"Book '{booking['title']}' on {day_text(booking['date'])} at {booking['time']} for "
            f"{', '.join(booking['members'])}{things}, {booking['duration']} min.")


def understood_cancel(current: dict) -> str:
    return f"Cancel '{current['title']}' on {day_text(current['date'])} at {current['time']}."


def understood_move(current: dict, changes: dict) -> str:
    parts = []
    if "date" in changes:
        parts.append(f"date to {changes['date']}")
    if "time" in changes:
        parts.append(f"time to {changes['time']}")
    if "title" in changes:
        parts.append(f"title to '{changes['title']}'")
    if "duration" in changes:
        parts.append(f"{changes['duration']} min")
    if "members" in changes:
        parts.append(f"members to {', '.join(changes['members'])}")
    if "things" in changes:
        parts.append(f"things to {', '.join(changes['things']) or 'none'}")
    return (f"Change '{current['title']}' on {day_text(current['date'])} at {current['time']}: "
            f"{'; '.join(parts)}.")


def refusal_text(reason: str) -> str:
    """A reason for the Member, one sentence, then that nothing changed."""
    return f"{reason.rstrip('.')}. {NOTHING_CHANGED}"
