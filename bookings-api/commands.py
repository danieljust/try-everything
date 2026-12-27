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
import threading
import unicodedata
import urllib.request
from dataclasses import dataclass, field

from langfuse import Langfuse
from presidio_analyzer import AnalyzerEngine, RecognizerResult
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
KINDS = ["MEMBER", "ME", *ENTITIES]
PLACEHOLDER = re.compile(r"<(?:" + "|".join(KINDS) + r")[0-9a-f]{6}_[0-9]+>")
BARE_PLACEHOLDER = re.compile(r"(?:" + "|".join(KINDS) + r")[0-9a-f]{6}_[0-9]+")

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
        "A <PERSON...> placeholder, or any other name that is not a <MEMBER...> one, is a guest from outside the "
        "family: never put a guest in members, name them in the title instead, such as 'Lunch with <PERSON...>'. "
        f"{who}"
        "Titles and Thing names are given as written. Things are only what the family shares, such as the car or "
        "the PS5: anything else, such as a newspaper, belongs in the title, such as 'Reading newspaper'. "
        "A line starting 'Correction:' changes the request above it, and later lines win: answer with one tool call "
        "for the whole corrected request, or for the correction alone if it asks for something else. "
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
    try:
        request = urllib.request.Request(
            url,
            data=json.dumps(body).encode(),
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"},
        )
        with urllib.request.urlopen(request, timeout=ROUTER_TIMEOUT) as response:
            return json.load(response)
    except Exception:  # refused, timed out, cut short, not JSON, unencodable: all the same to the Member, and no detail kept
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
    texts: dict = field(default_factory=dict)  # placeholder -> the text as it was typed
    names: dict = field(default_factory=dict)  # placeholder -> the Member's name as stored, for Member placeholders
    me: str = ""  # the placeholder for the Member typing, or "" when none was given


_engines = {}
_engine_lock = threading.Lock()  # builds each engine once, even when requests arrive together
_analysis_lock = threading.Lock()  # one analysis at a time: the engines are not promised to be thread-safe


def _engine(name: str, factory):
    with _engine_lock:
        if name not in _engines:
            _engines[name] = factory()
        return _engines[name]


def analyze(text: str, entities: list[str]):
    """Presidio's analyzer on the original text. The spaCy model behind it is built once, on first use."""
    engine = _engine("analyzer", AnalyzerEngine)
    with _analysis_lock:
        return engine.analyze(text=text, language="en", entities=entities)


def anonymize(text: str, results, operators: dict) -> str:
    engine = _engine("anonymizer", AnonymizerEngine)
    with _analysis_lock:
        return engine.anonymize(text=text, analyzer_results=results, operators=operators).text


def fold(text: str) -> tuple[str, list[int]]:
    """Letters and digits only, NFKC and casefolded, with the position in ``text`` of each one.

    Separators, punctuation, format characters (such as zero-width spaces) and marks are left out, so a name
    written as Bob_Smith, Bob-Smith, Bob's or with a zero-width space still matches. Weiß folds to weiss.
    """
    chars, origin = [], []
    for index, char in enumerate(text):
        if unicodedata.category(char) == "Cf":
            continue
        for piece in unicodedata.normalize("NFKC", char).casefold():
            if piece.isalnum():
                chars.append(piece)
                origin.append(index)
    return "".join(chars), origin


def name_variants(name: str) -> set[str]:
    """The folded forms that mean this Member: the whole name, and each part of it of two or more letters."""
    variants = {fold(name)[0]}
    for part in re.split(r"[\W_]+", name):
        folded = fold(part)[0]
        if len(folded) >= 2:
            variants.add(folded)
    variants.discard("")
    return variants


def match_members(text: str, members: list[tuple]) -> list[tuple]:
    """Every place a Member's name, or a part of it, appears in the text: (start, end, key, name).

    Matching is by letters alone, anywhere: over-masking is acceptable, leaking a name is not.
    """
    folded, origin = fold(text)
    found = []
    for key, name in members:
        for variant in name_variants(name):
            at = folded.find(variant)
            while at != -1:
                found.append((origin[at], origin[at + len(variant) - 1] + 1, key, name))
                at = folded.find(variant, at + 1)
    return found


PHONE_LIKE = re.compile(r"(?<![\w:])\+?\d(?:[\s().-]?\d){6,}(?![\w:])")
ISO_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


def phone_spans(text: str) -> list[tuple]:
    """Phone numbers Presidio can miss, such as +44 7700 900123 or 555-0134. A calendar date is never one."""
    return [(found.start(), found.end(), "PHONE_NUMBER") for found in PHONE_LIKE.finditer(text)
            if not ISO_DAY.fullmatch(found.group(0))]


@dataclass
class Span:
    start: int
    end: int
    kind: str  # "MEMBER", or a Presidio entity
    member: tuple | None = None  # (key, name) for a Member span


def merge(spans: list[Span]) -> list[Span]:
    """Overlapping spans become one, as wide as all of them. A span that names a Member makes it a Member's."""
    groups: list[list[Span]] = []
    for span in sorted(spans, key=lambda item: (item.start, -item.end)):
        if groups and span.start < max(item.end for item in groups[-1]):
            groups[-1].append(span)
        else:
            groups.append([span])
    merged = []
    for group in groups:
        start = min(item.start for item in group)
        end = max(item.end for item in group)
        members = [item for item in group if item.kind == "MEMBER"]
        if members:
            widest = max(members, key=lambda item: item.end - item.start)
            merged.append(Span(start, end, "MEMBER", widest.member))
        else:
            merged.append(Span(start, end, min((item.kind for item in group), key=PRIORITY.index)))
    return merged


PRIORITY = ["IBAN_CODE", "IP_ADDRESS", "EMAIL_ADDRESS", "CREDIT_CARD", "PHONE_NUMBER", "PERSON"]


def mask(text: str, members: list[tuple], things: list[str], me: tuple | None = None) -> Masked:
    """The command with personal data replaced, or MaskingFailed. Nothing is returned that might still name a Member.

    ``members`` is (key, stored name) for every Member, removed ones too. ``things`` are never masked. ``me`` is
    (key, name) of the Member typing: they get a placeholder of their own, so the model can name them without
    being shown their name.
    """
    try:
        return _mask(text, members, things, me)
    except MaskingFailed:
        raise
    except Exception:  # whatever went wrong, nothing is sent, and no detail of the input is kept
        raise MaskingFailed() from None


def _mask(text: str, members: list[tuple], things: list[str], me: tuple | None) -> Masked:
    nonce = secrets.token_hex(3)  # the placeholders carry it; what gets masked does not depend on it
    spans = [Span(start, end, "MEMBER", (key, name)) for start, end, key, name in match_members(text, members)]
    spans += [Span(start, end, kind) for start, end, kind in phone_spans(text)]
    # A line at a time, so that a name found at the end of one (a request) never runs into the next (a correction).
    offset = 0
    for line in text.split("\n"):
        spans += [Span(offset + found.start, offset + found.end, found.entity_type)
                  for found in analyze(line, ENTITIES)]
        offset += len(line) + 1
    thing_keys = {fold(thing)[0] for thing in things} - {""}
    spans = [span for span in spans
             if span.kind == "MEMBER" or fold(text[span.start:span.end])[0] not in thing_keys]

    result = Masked(text="")
    counters: dict[str, int] = {}
    tokens: dict[tuple, str] = {}

    def token(kind: str, identity: tuple, original: str, name: str | None = None) -> str:
        if identity not in tokens:
            counters[kind] = counters.get(kind, 0) + 1
            made = f"<{kind}{nonce}_{counters[kind]}>"
            tokens[identity] = made
            result.texts[made] = original
            if name is not None:
                result.names[made] = name
        return tokens[identity]

    results, operators = [], {}
    for index, span in enumerate(merge(spans)):
        original = text[span.start:span.end]
        if span.kind == "MEMBER":
            key, name = span.member
            made = token("MEMBER", ("member", key, original), original, name)
        else:
            made = token(span.kind, ("entity", span.kind, original), original)
        label = f"SPAN{index}"
        results.append(RecognizerResult(entity_type=label, start=span.start, end=span.end, score=1.0))
        operators[label] = OperatorConfig("custom", {"lambda": (lambda value: (lambda _original: value))(made)})
    masked = anonymize(text, results, operators) if results else text

    if me is not None:
        me_key, me_name = me
        result.me = token("ME", ("me", me_key), me_name, me_name)

    # Fail closed: if a Member's name or part of it is still in the text, nothing is sent.
    folded_rest = fold(PLACEHOLDER.sub("", masked))[0]
    for _, name in members:
        if any(variant in folded_rest for variant in name_variants(name)):
            raise MaskingFailed()
    result.text = masked
    return result


# The arguments whose entries are Members' names; everything else is text as the Member typed it.
NAME_FIELDS = {"members", "add_members", "remove_members"}


def restore_text(value: str, masked: Masked) -> str:
    """The text with each placeholder put back to what was typed. A placeholder this command did not make is refused."""
    restored = value
    for made, original in masked.texts.items():
        restored = restored.replace(made, original)
    if BARE_PLACEHOLDER.search(restored):  # also catches a placeholder that lost its brackets
        raise Unclear(refusal_text("The command named something the agent could not read"))
    return restored


def restore_name(value: str, masked: Masked) -> str:
    """A Member's name as stored, when the placeholder stands for a Member; otherwise the text as typed."""
    return masked.names[value] if value in masked.names else restore_text(value, masked)


def restore_arguments(arguments: dict, masked: Masked) -> dict:
    """The tool's arguments with the real words put back, here and only here."""
    restored = {}
    for key, value in arguments.items():
        if isinstance(value, list):
            convert = restore_name if key in NAME_FIELDS else restore_text
            restored[key] = [convert(item, masked) if isinstance(item, str) else item for item in value]
        elif isinstance(value, str):
            restored[key] = restore_text(value, masked)
        else:
            restored[key] = value
    return restored


def same_words(first: str, second: str) -> bool:
    """Equal in any case and form (Weiß, WEISS), ignoring the spaces around."""
    def norm(text: str) -> str:
        return unicodedata.normalize("NFKC", text).casefold().strip()
    return norm(first) == norm(second)


def has_words(text: str, words: str) -> bool:
    """The words appear whole in the text, in any case and form."""
    def norm(value: str) -> str:
        return unicodedata.normalize("NFKC", value).casefold().strip()
    wanted = norm(words)
    return bool(wanted) and re.search(rf"(?<!\w){re.escape(wanted)}(?!\w)", norm(text)) is not None


def clock_minutes(value) -> int | None:
    """Minutes since midnight for a 24-hour time written as H:MM or HH:MM, else None."""
    found = re.fullmatch(r"(\d{1,2}):(\d{2})", value.strip()) if isinstance(value, str) else None
    if not found:
        return None
    hours, minutes = int(found[1]), int(found[2])
    return hours * 60 + minutes if hours < 24 and minutes < 60 else None


def canonical_times(arguments: dict) -> dict:
    """Times as HH:MM, so that 9:00 and 09:00 are the same time."""
    fixed = dict(arguments)
    for key in ("time", "new_time", "current_time"):
        minutes = clock_minutes(fixed.get(key))
        if minutes is not None:
            fixed[key] = f"{minutes // 60:02d}:{minutes % 60:02d}"
    return fixed


# --- the model's reply ---

def parse_reply(reply) -> tuple[str, dict]:
    """The one tool call in a router reply: its name and its arguments. Anything odd is Unclear, never a crash."""
    unreadable = Unclear(f"The agent's answer could not be read. {NOTHING_CHANGED}")
    try:
        message = reply["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise unreadable from None
    if not isinstance(message, dict):
        raise unreadable
    calls = message.get("tool_calls") or []
    if not isinstance(calls, list):
        raise unreadable
    if not calls:
        raise Unclear(CANNOT_HELP_TEXT)
    if len(calls) != 1:
        raise Unclear(f"Please ask for one change at a time. {NOTHING_CHANGED}")
    function = calls[0].get("function") if isinstance(calls[0], dict) else None
    if not isinstance(function, dict):
        raise unreadable
    name = function.get("name")
    if not isinstance(name, str) or name not in TOOL_NAMES:
        raise Unclear(f"The agent picked something it cannot do. {NOTHING_CHANGED}")
    arguments = function.get("arguments") or "{}"
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            raise Unclear(f"The agent's details could not be read. {NOTHING_CHANGED}") from None
    if not isinstance(arguments, dict):
        raise Unclear(f"The agent's details could not be read. {NOTHING_CHANGED}")
    return name, arguments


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


def with_text(members: list[str], things: list[str]) -> str:
    """'for Alice and Bob, with the car' (or the Things part left out)."""
    text = f"for {', '.join(members)}"
    return f"{text}, with {', '.join(things)}" if things else text


def understood_cancel(current: dict) -> str:
    return (f"Cancel '{current['title']}' on {day_text(current['date'])} at {current['time']}, "
            f"{with_text(current['members'], current['things'])}.")


def understood_move(current: dict, lines: list[tuple[str, str, str]]) -> str:
    """Each change as it was and as it will be: 'time 09:00 -> 10:00'."""
    parts = [f"{label} {before} -> {after}" for label, before, after in lines]
    return (f"Change '{current['title']}' on {day_text(current['date'])} at {current['time']}: "
            f"{'; '.join(parts)}.")


def refusal_text(reason: str) -> str:
    """A reason for the Member, one sentence, then that nothing changed."""
    return f"{reason.rstrip('.')}. {NOTHING_CHANGED}"
