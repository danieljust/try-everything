"""Browser test of Talk and spoken replies: a real server on a free port, a stand-in speech model and a stand-in router,
and the installed Google Chrome. The microphone is a tone from the page's audio graph (Chrome's fake device does not
answer headless), and speechSynthesis is replaced by a stub that records what
would be spoken and with which voice. Every new control is clicked, at desktop and at 390px, and the microphone is
checked to be released afterwards and on sign-out. The refusals (no microphone, refused permission, no https, no
recorder, unreadable recording) are each shown in words.
"""

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

PROJECT = Path(__file__).parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

pytestmark = pytest.mark.skipif(
    not CHROME.exists(), reason=f"Google Chrome is not installed at {CHROME}; the browser test needs it"
)

DESKTOP = {"width": 1280, "height": 800}
PHONE = {"width": 390, "height": 844}
PLACEHOLDER = re.compile(r"<[A-Z_]+[0-9a-f]{6}_\d+>")
# The refusals the test asks for on purpose are logged by the browser as console errors; only these are allowed.
EXPECTED_REFUSALS = re.compile(r"status of (401|404|409|422|503) ")
FUTURE = "2027-03-01"
LOCAL_VOICE = {"name": "Samantha", "lang": "en-US", "localService": True}
REMOTE_VOICE = {"name": "Google UK English Female", "lang": "en-GB", "localService": False}

# Stubs run before the page does: the voices and the microphone's behaviour come from the test's CONFIG.
STUBS = """
(() => {
  const config = %s;
  window.__spoken = [];
  window.__streams = [];
  window.__micAsks = 0;
  window.__primes = 0;
  const voices = config.voices.map((voice) => ({ ...voice, default: false, voiceURI: voice.name }));
  class StubUtterance {
    constructor(text) { this.text = text; this.voice = null; this.lang = ""; }
  }
  const synthesis = {
    // A test holds __holdSpeech to stand for a reply that is still being read out.
    get speaking() { return window.__holdSpeech === true; },
    pending: false, paused: false, onvoiceschanged: null,
    getVoices() { return voices; },
    speak(utterance) {
      // An empty utterance is the page priming speech inside a tap (iOS); it is not a reply, so it is only counted.
      if (utterance.text === "") { window.__primes += 1; return; }
      window.__spoken.push({ text: utterance.text, voice: utterance.voice ? utterance.voice.name : null });
    },
    // A test sets __releaseOnCancel to see a reply being read cut short.
    cancel() { if (window.__releaseOnCancel) window.__holdSpeech = false; },
    pause() {}, resume() {},
    addEventListener() {}, removeEventListener() {},
  };
  Object.defineProperty(window, "speechSynthesis", { configurable: true, value: synthesis });
  Object.defineProperty(window, "SpeechSynthesisUtterance", { configurable: true, value: StubUtterance });
  if (config.noRecorder) Object.defineProperty(window, "MediaRecorder", { configurable: true, value: undefined });
  if (config.recorderStartError) {
    const Real = window.MediaRecorder;
    window.MediaRecorder = class extends Real {
      start() { throw new DOMException("the recorder will not start for the test", "InvalidStateError"); }
    };
  }
  Object.defineProperty(navigator, "mediaDevices", { configurable: true, value: {
    getUserMedia(constraints) {
      window.__micAsks += 1;
      if (config.micError) {
        return Promise.reject(new DOMException("microphone refused for the test", config.micError));
      }
      // A tone from the page's own audio graph stands in for the microphone: Chrome's fake device never answers
      // in this headless setup. MediaRecorder encodes it exactly as it would a microphone.
      const context = new AudioContext();
      const oscillator = context.createOscillator();
      const destination = context.createMediaStreamDestination();
      // A test turns the loudness up and down to stand for speech and pauses.
      window.__level = context.createGain();
      window.__level.gain.value = window.__initialLevel ?? 1;
      oscillator.connect(window.__level).connect(destination);
      oscillator.start();
      const stream = destination.stream;
      window.__streams.push(stream);
      return Promise.resolve(stream);
    },
  } });
})();
"""


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def tool_reply(name, arguments):
    return {"choices": [{"message": {"role": "assistant", "tool_calls": [{
        "id": "call_1", "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)},
    }]}}]}


def answer_for(masked):
    """The stand-in model: it books a Lunch at noon for the Member it is shown, and works only with placeholders."""
    found = PLACEHOLDER.findall(masked)
    if "pie recipe" in masked.lower():
        return {"choices": [{"message": {"role": "assistant", "content": "Flour, butter and apples."}}]}
    if "correction:" in masked.lower():
        return tool_reply("create_booking", {"date": FUTURE, "time": "14:00", "title": "Lunch", "members": found[:1]})
    if masked.lower().startswith("what is on"):
        return tool_reply("list_bookings", {"date": FUTURE})
    return tool_reply("create_booking", {"date": FUTURE, "time": "12:00", "title": "Lunch", "members": found[:1]})


@pytest.fixture
def router():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(body)
            if "break the router" in body["messages"][-1]["content"].lower():
                self.send_response(500)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            raw = json.dumps(answer_for(body["messages"][-1]["content"])).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    server.seen = seen
    yield server
    server.shutdown()


@pytest.fixture
def stand_in_files(tmp_path):
    files = {"transcript": tmp_path / "transcript.txt", "received": tmp_path / "received.txt"}
    files["transcript"].write_text("lunch with Bob at noon")
    files["received"].write_text("")
    return files


@pytest.fixture
def laptop_voice():
    """Set the STAND_IN_VOICE environment of the server, for a test that asks by parametrising this."""
    return False


@pytest.fixture
def server(tmp_path, router, stand_in_files, laptop_voice):
    port = free_port()
    env = {**os.environ, "BOOKINGS_DB": str(tmp_path / "voice.db"),
           "KOKORO_DIR": str(tmp_path / "no-kokoro"),  # the device voice, unless a test asks for the laptop's
           "ROUTER_URL": f"http://127.0.0.1:{router.server_port}/v1/chat/completions",
           "FREELLMAPI_API_KEY": "test-key-not-real", "BOOKINGS_ENV_FILE": str(tmp_path / "no-such.env"),
           "STAND_IN_TRANSCRIPT_FILE": str(stand_in_files["transcript"]),
           "STAND_IN_RECEIVED_FILE": str(stand_in_files["received"]),
           "PYTHONPATH": os.pathsep.join([str(PROJECT), str(PROJECT / "tests")])}
    env.pop("STAND_IN_VOICE", None)
    if laptop_voice:
        env["STAND_IN_VOICE"] = "1"
    for name in ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_BASE_URL", "ADMIN_PASSWORD", "ADMIN_USER"):
        env.pop(name, None)
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "stand_in_server:make_app", "--factory", "--host", "127.0.0.1",
         "--port", str(port)],
        cwd=PROJECT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(300):
            try:
                urllib.request.urlopen(f"{base}/", timeout=1)
                break
            except urllib.error.HTTPError:
                break
            except (urllib.error.URLError, OSError):
                time.sleep(0.1)
        else:
            pytest.fail("the server did not start")
        yield {"base": base, "port": port}
    finally:
        process.terminate()
        process.wait(timeout=10)


def received_count(stand_in_files) -> int:
    return len([line for line in stand_in_files["received"].read_text().splitlines() if line])


@pytest.fixture
def open_page(server, router):
    """Opens the week view in a fresh Chrome with the stubs for the test's configuration, signed in as Alice."""
    browsers = []
    errors = []
    running = []  # one Playwright per test, however many browsers it opens

    def open_(viewport=DESKTOP, voices=(LOCAL_VOICE,), mic_error=None, no_recorder=False, base=None,
              browser_args=(), sign_in=True, recorder_start_error=False, clock=False):
        config = {"voices": list(voices), "micError": mic_error, "noRecorder": no_recorder,
                  "recorderStartError": recorder_start_error}
        if not running:
            running.append(playwright_sync.sync_playwright().start())
        browser = running[0].chromium.launch(channel="chrome", headless=True, args=list(browser_args))
        browsers.append(browser)
        context = browser.new_context(viewport=viewport)
        context.add_init_script(STUBS % json.dumps(config))
        page = context.new_page()
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(str(error)))
        if clock:
            page.clock.install()  # the page's timers run only when the test advances them
        page.goto(base or f"{server['base']}/")
        if sign_in:
            page.get_by_label("Member name").fill("Alice")
            page.get_by_label("PIN", exact=True).fill("1234")
            page.get_by_role("button", name="Sign in", exact=True).click()
            playwright_sync.expect(page.locator("#app")).to_be_visible()
        return page

    yield open_
    for browser in browsers:
        browser.close()
    for playwright in running:
        playwright.stop()
    unexpected = [error for error in errors if not EXPECTED_REFUSALS.search(error)]
    assert not unexpected, unexpected


def spoken(page):
    return page.evaluate("window.__spoken")


def microphone_released(page) -> bool:
    return page.evaluate(
        "window.__streams.every((stream) => stream.getTracks().every((track) => track.readyState === 'ended'))")


def no_sideways_scroll(page):
    return page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def tallest_bar(page) -> float:
    return page.evaluate("Math.max(...[...document.querySelectorAll('#voice-bars span')].map((b) => b.offsetHeight))")


def expect_box(page, shown: bool):
    """While recording, the bars stand where the box is; afterwards it comes back. With the box empty, a phone shows
    the microphone alone and a wide screen shows Send beside it."""
    expect = playwright_sync.expect
    phone = page.viewport_size["width"] < 600
    expect(page.get_by_label("Command")).to_be_visible(visible=shown)
    expect(page.locator("#command-send")).to_be_visible(visible=shown and not phone)
    expect(page.locator("#voice-bars")).to_be_visible(visible=not shown)


def set_level(page, level):
    page.evaluate(f"""() => {{
      window.__initialLevel = 0.001;  // the next turn's microphone starts quiet
      if (window.__level) window.__level.gain.value = {level};
    }}""")


def streams(page) -> int:
    return page.evaluate("window.__streams.length")


def listening(page, turn: int):
    """Waits until the microphone of this turn (the first is 1) is open."""
    for _ in range(150):  # the page's security policy rules out wait_for_function
        if streams(page) >= turn:
            break
        page.wait_for_timeout(100)
    assert streams(page) >= turn, f"turn {turn} was never listened for"
    page.wait_for_timeout(300)


def end_voice(page):
    page.get_by_role("button", name="End voice mode").click()
    playwright_sync.expect(page.locator("#command-form")).not_to_have_class("recording")


def tap_to_send(page, stand_in_files, turn: int, words: str):
    """One spoken turn ended with a tap instead of a pause."""
    listening(page, turn)
    stand_in_files["transcript"].write_text(words)
    page.get_by_role("button", name="Send now").click()


def say(page, stand_in_files, turn: int, words: str):
    """One spoken turn: the Member says the words, then pauses."""
    listening(page, turn)
    stand_in_files["transcript"].write_text(words)
    set_level(page, 0.5)
    page.wait_for_timeout(600)
    set_level(page, 0.001)


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_talk_books_by_voice_speaks_the_reply_and_releases_the_microphone(
        open_page, server, router, stand_in_files, viewport):
    page = open_page(viewport=viewport)
    expect = playwright_sync.expect
    talk = page.locator("#talk")
    mute = page.locator("#mute-replies")
    reply = page.locator("#command-reply")
    confirm = page.locator("#command-confirm")
    exit_button = page.locator("#voice-exit")
    expect(talk).to_have_accessible_name("Talk")
    expect(talk).to_have_text("")  # an icon, not words
    expect(talk.locator("svg")).to_be_visible()
    expect(exit_button).to_be_hidden()
    expect(mute).to_have_attribute("aria-pressed", "false")

    # A tap ends the turn and sends it: nothing waits for Send.
    talk.click()
    expect(talk).to_have_accessible_name("Send now")
    expect(exit_button).to_be_visible()
    expect(page.locator("#voice-status")).to_contain_text("Listening")
    expect_box(page, shown=False)
    assert no_sideways_scroll(page)
    tap_to_send(page, stand_in_files, 1, "lunch with Bob at noon")
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    expect(page.locator("#command-understood")).to_contain_text("Nothing changes until you confirm.")
    assert "Bob" not in json.dumps(router.seen)  # the model was only shown a placeholder
    assert "Nothing changes until you confirm." in spoken(page)[-1]["text"]
    assert received_count(stand_in_files) == 1
    listening(page, 2)  # voice mode goes on

    # Confirm books it, and the reply is spoken with the local voice.
    confirm.click()
    expect(reply).to_contain_text("Booked 'Lunch'")
    assert spoken(page)[-1]["text"].startswith("Booked 'Lunch'")
    assert spoken(page)[-1]["voice"] == LOCAL_VOICE["name"]
    end_voice(page)
    expect_box(page, shown=True)
    expect(talk).to_have_accessible_name("Talk")
    assert microphone_released(page)

    # A typed command is shown but never spoken.
    count = len(spoken(page))
    page.get_by_label("Command").fill(f"what is on {FUTURE}")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(reply).to_contain_text("Bookings on")
    assert len(spoken(page)) == count

    # Muted replies are shown and not spoken.
    talk.click()
    mute.click()  # on a phone it is there in voice mode only
    expect(mute).to_have_attribute("aria-pressed", "true")
    expect(mute).to_have_text("Unmute replies")
    count = len(spoken(page))
    tap_to_send(page, stand_in_files, 3, "lunch with Bob at noon")
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    assert len(spoken(page)) == count
    page.locator("#command-cancel").click()
    expect(reply).to_have_text("Cancelled. Nothing was changed.")
    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "false")
    assert no_sideways_scroll(page), "the voice controls are wider than the screen"


@pytest.mark.parametrize("words, shown", [
    ("give me a pie recipe", "I can only book, move, cancel and look up"),
    ("break the router", ""),
    ("__unreadable__", "could not be read. Try again."),
], ids=["cannot-help", "router-down", "unreadable-recording"])
def test_every_refusal_and_failure_is_read_out_and_listening_goes_on(open_page, stand_in_files, words, shown):
    page = open_page(viewport=PHONE)
    page.locator("#talk").click()
    say(page, stand_in_files, 1, words)
    listening(page, 2)
    reply = page.locator("#command-reply")
    playwright_sync.expect(reply).to_contain_text(shown)
    assert reply.text_content() and spoken(page)[-1]["text"] == reply.text_content()
    playwright_sync.expect(page.locator("#command-form")).to_have_class("recording")
    expect_box(page, shown=False)


def test_voice_mode_ends_after_three_recordings_in_a_row_that_cannot_be_read(open_page, stand_in_files):
    page = open_page()
    page.locator("#talk").click()
    for turn in (1, 2, 3):
        say(page, stand_in_files, turn, "__unreadable__")
    playwright_sync.expect(page.locator("#command-form")).not_to_have_class("recording", timeout=15000)
    assert "could not be read" in spoken(page)[-1]["text"]
    assert microphone_released(page)


def test_a_tap_skips_the_reply_being_read_and_listens_at_once(open_page, stand_in_files):
    page = open_page(viewport=PHONE)
    page.locator("#talk").click()
    listening(page, 1)
    page.evaluate("window.__holdSpeech = true")
    say(page, stand_in_files, 1, "lunch with Bob at noon")
    skip = page.get_by_role("button", name="Skip reply")
    playwright_sync.expect(skip).to_be_visible(timeout=15000)
    assert no_sideways_scroll(page)
    page.evaluate("window.__releaseOnCancel = true")
    skip.click()
    listening(page, 2)


def test_a_noisy_room_still_hears_the_pause(open_page, stand_in_files):
    page = open_page()
    set_level(page, 0.15)
    page.evaluate("window.__initialLevel = 0.15")
    page.locator("#talk").click()
    listening(page, 1)
    page.wait_for_timeout(1000)
    set_level(page, 0.8)
    page.wait_for_timeout(800)
    set_level(page, 0.15)  # loud hum, well above any fixed idea of quiet
    playwright_sync.expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_two_seconds_of_quiet_after_speech_stops_the_recording_and_sends_it(open_page, router, viewport):
    page = open_page(viewport=viewport)
    expect = playwright_sync.expect
    talk = page.locator("#talk")
    expect_box(page, shown=True)
    talk.click()
    set_level(page, 0.001)  # a quiet room: waiting to speak never sends
    expect_box(page, shown=False)
    expect(talk).to_be_visible()
    page.wait_for_timeout(3000)
    assert tallest_bar(page) <= 5, "the bars move in a quiet room"
    assert no_sideways_scroll(page)
    expect(page.locator("#command-form")).to_have_class("recording")
    set_level(page, 0.5)
    page.wait_for_timeout(800)
    assert tallest_bar(page) >= 20, "the bars do not move with the voice"
    set_level(page, 0.001)
    page.wait_for_timeout(1000)  # a short pause is not the end
    set_level(page, 0.5)
    page.wait_for_timeout(500)
    set_level(page, 0.001)
    page.wait_for_timeout(1200)
    expect(page.locator("#command-form")).to_have_class("recording")
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    # Voice mode goes on: the next turn is being recorded, and the box stays away.
    listening(page, 2)
    expect(page.locator("#command-form")).to_have_class("recording")
    expect_box(page, shown=False)
    expect(page.locator("#voice-hint")).to_be_visible()
    assert len(router.seen) == 1
    assert "Nothing changes until you confirm." in spoken(page)[-1]["text"]
    assert no_sideways_scroll(page)
    end_voice(page)
    expect_box(page, shown=True)
    expect(page.locator("#voice-hint")).to_be_hidden()
    expect(page.get_by_label("Command")).to_have_value("")
    assert microphone_released(page)


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_a_proposal_is_corrected_confirmed_and_cancelled_by_voice(open_page, router, stand_in_files, viewport):
    page = open_page(viewport=viewport)
    expect = playwright_sync.expect
    understood = page.locator("#command-understood")
    reply = page.locator("#command-reply")
    page.locator("#talk").click()
    say(page, stand_in_files, 1, "Lunch with Bob at noon.")
    expect(understood).to_contain_text("at 12:00", timeout=15000)

    say(page, stand_in_files, 2, "Make it 2 pm.")
    expect(understood).to_contain_text("at 14:00", timeout=15000)
    sent = router.seen[-1]["messages"][-1]["content"]
    assert "Correction: Make it 2 pm." in sent and "Bob" not in sent

    # Noise and unclear sounds change nothing, and cost no model call.
    say(page, stand_in_files, 3, "Thank you.")
    say(page, stand_in_files, 4, "Okay.")
    listening(page, 5)
    expect(understood).to_contain_text("at 14:00")
    assert len(router.seen) == 2

    say(page, stand_in_files, 5, "Yes.")
    expect(reply).to_contain_text("Booked 'Lunch'", timeout=15000)
    expect(reply).to_contain_text("at 14:00")
    expect(page.locator("#command-proposal")).to_be_hidden()

    say(page, stand_in_files, 6, "Lunch with Bob at noon")
    expect(understood).to_be_visible(timeout=15000)
    say(page, stand_in_files, 7, "Cancel.")
    expect(reply).to_have_text("Cancelled. Nothing was changed.", timeout=15000)

    listening(page, 8)
    expect(page.locator("#command-form")).to_have_class("recording")
    assert no_sideways_scroll(page)
    end_voice(page)
    expect_box(page, shown=True)
    assert microphone_released(page)


def test_nothing_is_recorded_while_a_reply_is_read_out(open_page, stand_in_files):
    page = open_page()
    page.locator("#talk").click()
    listening(page, 1)
    page.evaluate("window.__holdSpeech = true")
    say(page, stand_in_files, 1, "lunch with Bob at noon")
    playwright_sync.expect(page.locator("#command-understood")).to_be_visible(timeout=15000)
    page.wait_for_timeout(1500)
    assert streams(page) == 1 and microphone_released(page)
    page.evaluate("window.__holdSpeech = false")
    listening(page, 2)


def test_the_confirm_button_works_in_voice_mode_and_listening_goes_on(open_page, stand_in_files):
    page = open_page()
    expect = playwright_sync.expect
    page.locator("#talk").click()
    say(page, stand_in_files, 1, "lunch with Bob at noon")
    listening(page, 2)
    page.locator("#command-confirm").click()
    expect(page.locator("#command-reply")).to_contain_text("Booked 'Lunch'", timeout=15000)
    listening(page, 3)
    expect(page.locator("#command-form")).to_have_class("recording")


def test_voice_mode_ends_when_nothing_is_said_and_confirms_nothing(open_page, router, stand_in_files):
    page = open_page(clock=True)
    expect = playwright_sync.expect
    set_level(page, 0.001)
    page.locator("#talk").click()
    listening(page, 1)
    page.clock.run_for(29_000)
    expect(page.locator("#command-form")).to_have_class("recording")
    page.clock.run_for(2_000)
    expect(page.locator("#command-form")).not_to_have_class("recording")
    expect(page.locator("#command-reply")).to_contain_text("nothing was said")
    expect_box(page, shown=True)
    assert microphone_released(page)
    assert received_count(stand_in_files) == 0 and router.seen == []


def test_with_reduced_motion_the_bars_stand_still_and_light_up(open_page):
    page = open_page(viewport=PHONE)
    page.emulate_media(reduced_motion="reduce")
    page.locator("#talk").click()
    heights = "[...document.querySelectorAll('#voice-bars span')].map((bar) => bar.offsetHeight)"
    lit = page.locator("#voice-bars span.lit")
    set_level(page, 0.001)
    page.wait_for_timeout(600)
    before = page.evaluate(heights)
    playwright_sync.expect(lit).to_have_count(0)
    set_level(page, 0.5)
    page.wait_for_timeout(600)
    assert lit.count() > 10
    assert page.evaluate(heights) == before


def test_speech_is_primed_inside_the_talk_tap_so_iOS_may_speak_later(open_page):
    page = open_page()
    before = page.evaluate("window.__primes")
    page.locator("#talk").click()
    assert page.evaluate("window.__primes") > before  # counted by the time the tap has returned


def test_speech_is_primed_even_before_the_voices_have_loaded(open_page):
    page = open_page(voices=[])
    page.locator("#talk").click()
    assert page.evaluate("window.__primes") > 0


def test_an_empty_transcript_sends_no_command_and_listening_goes_on(open_page, router, stand_in_files):
    page = open_page()
    page.locator("#talk").click()
    tap_to_send(page, stand_in_files, 1, "")
    listening(page, 2)
    assert router.seen == [] and spoken(page) == []
    playwright_sync.expect(page.locator("#command-form")).to_have_class("recording")


def test_the_recording_is_sent_after_60_seconds_and_voice_mode_goes_on(open_page, stand_in_files):
    page = open_page(clock=True)
    expect = playwright_sync.expect
    page.locator("#talk").click()
    listening(page, 1)
    page.wait_for_timeout(500)  # the tone is flowing before the clock is wound on
    page.clock.run_for(59_000)
    assert received_count(stand_in_files) == 0  # still recording at 59 seconds
    page.clock.run_for(2_000)
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    expect(page.locator("#command-form")).to_have_class("recording")
    assert received_count(stand_in_files) == 1


def test_leaving_the_page_while_talking_releases_the_microphone_and_sends_nothing(open_page, stand_in_files):
    page = open_page()
    talk = page.locator("#talk")
    talk.click()
    page.wait_for_timeout(800)
    assert not microphone_released(page)
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    playwright_sync.expect(page.locator("#command-form")).not_to_have_class("recording")
    assert microphone_released(page), "the microphone stayed open after the page was left"
    expect_box(page, shown=True)
    page.wait_for_timeout(1500)
    assert received_count(stand_in_files) == 0
    assert page.get_by_label("Command").input_value() == ""


def test_hiding_the_page_while_talking_releases_the_microphone_and_sends_nothing(open_page, stand_in_files):
    page = open_page()
    talk = page.locator("#talk")
    talk.click()
    page.wait_for_timeout(800)
    page.evaluate("""() => {
      Object.defineProperty(document, 'hidden', { configurable: true, get: () => true });
      Object.defineProperty(document, 'visibilityState', { configurable: true, get: () => 'hidden' });
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    playwright_sync.expect(page.locator("#command-form")).not_to_have_class("recording")
    assert microphone_released(page), "the microphone stayed open while the page was hidden"
    page.wait_for_timeout(1500)
    assert received_count(stand_in_files) == 0


def test_a_recorder_that_will_not_start_is_explained_and_the_microphone_is_released(open_page):
    page = open_page(recorder_start_error=True)
    page.locator("#talk").click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("cannot record")
    playwright_sync.expect(page.locator("#command-form")).not_to_have_class("recording")
    assert microphone_released(page)


def test_stopping_the_microphone_on_sign_out(open_page):
    page = open_page()
    page.locator("#talk").click()
    page.wait_for_timeout(800)
    assert not microphone_released(page)  # still recording
    page.locator("#sign-out").click()
    playwright_sync.expect(page.locator("#sign-in")).to_be_visible()
    assert microphone_released(page), "the microphone stayed open after sign-out"
    assert page.locator("#command-form.recording").count() == 0
    assert spoken(page) == []  # nothing was sent or spoken


def test_a_page_without_https_says_so_and_asks_for_no_microphone(server, open_page):
    host = f"http://bookings.lan:{server['port']}"
    page = open_page(base=host, browser_args=[f"--host-resolver-rules=MAP bookings.lan 127.0.0.1"])
    talk = page.locator("#talk")
    talk.click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("needs the secure (https) address")
    assert page.evaluate("window.__micAsks") == 0
    assert no_sideways_scroll(page)


def test_a_refused_microphone_is_explained(open_page):
    page = open_page(mic_error="NotAllowedError")
    page.locator("#talk").click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("microphone is blocked for this site")
    playwright_sync.expect(page.locator("#command-form")).not_to_have_class("recording")
    assert microphone_released(page)


def test_a_device_without_a_microphone_is_explained(open_page):
    page = open_page(mic_error="NotFoundError")
    page.locator("#talk").click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("No microphone was found")


def test_a_browser_that_cannot_record_is_explained(open_page):
    page = open_page(no_recorder=True)
    page.locator("#talk").click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("cannot record")
    assert page.evaluate("window.__micAsks") == 0


def test_without_a_local_voice_replies_are_shown_and_not_spoken(open_page, stand_in_files):
    for voices in ([], [REMOTE_VOICE]):
        page = open_page(voices=voices)
        page.locator("#talk").click()
        tap_to_send(page, stand_in_files, 1, "lunch with Bob at noon")
        playwright_sync.expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
        page.locator("#command-cancel").click()
        playwright_sync.expect(page.locator("#command-reply")).to_have_text("Cancelled. Nothing was changed.")
        assert spoken(page) == [], voices
        end_voice(page)
        playwright_sync.expect(page.locator("#speech-note")).to_contain_text("shown only")


@pytest.mark.parametrize("width", [360, 390])
def test_the_phone_command_bar_is_one_row_with_nothing_wrapped_or_clipped(open_page, width):
    page = open_page(viewport={"width": width, "height": 800})
    expect = playwright_sync.expect
    box, send, talk = page.get_by_label("Command"), page.locator("#command-send"), page.locator("#talk")
    mute = page.locator("#mute-replies")

    def one_row(button):
        controls = [page.locator("#toggle-new"), box, button]
        boxes = [control.bounding_box() for control in controls]
        assert len({round(found["y"] + found["height"] / 2) for found in boxes}) == 1, boxes
        assert all(found["height"] <= 45 for found in boxes), boxes
        assert boxes[1]["width"] >= 200, boxes
        assert no_sideways_scroll(page)

    expect(send).to_be_hidden()
    expect(mute).to_be_hidden()
    one_row(talk)
    assert box.evaluate("(field) => field.scrollHeight <= field.clientHeight"), "the placeholder wraps or is cut off"
    box.fill("lunch on Friday")
    expect(talk).to_be_hidden()
    one_row(send)
    box.fill("")
    talk.click()
    expect(mute).to_be_visible()
    assert no_sideways_scroll(page)
    end_voice(page)
    one_row(talk)


@pytest.mark.parametrize("laptop_voice", [True])
def test_replies_are_spoken_by_the_laptop_and_listening_goes_on_after_them(open_page, stand_in_files):
    page = open_page(viewport=PHONE, voices=[])
    asked = []
    page.on("request", lambda request: asked.append(request.post_data_json)
            if request.url.endswith("/speech") and request.method == "POST" else None)
    page.locator("#talk").click()
    say(page, stand_in_files, 1, "give me a pie recipe")
    listening(page, 2)
    assert asked == [{"text": page.locator("#command-reply").text_content()}]
    assert spoken(page) == []  # not the device's voice
    playwright_sync.expect(page.locator("#speech-note")).to_be_hidden()


@pytest.mark.parametrize("laptop_voice", [True])
def test_the_device_voice_stands_in_when_the_laptop_cannot_speak(open_page, stand_in_files):
    page = open_page()
    page.route("**/speech", lambda route: route.fulfill(status=503, json={"detail": "busy"})
               if route.request.method == "POST" else route.continue_())
    page.locator("#talk").click()
    say(page, stand_in_files, 1, "give me a pie recipe")
    listening(page, 2)
    assert spoken(page)[-1]["text"] == page.locator("#command-reply").text_content()
