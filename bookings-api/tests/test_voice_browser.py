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
    speaking: false, pending: false, paused: false, onvoiceschanged: null,
    getVoices() { return voices; },
    speak(utterance) {
      // An empty utterance is the page priming speech inside a tap (iOS); it is not a reply, so it is only counted.
      if (utterance.text === "") { window.__primes += 1; return; }
      window.__spoken.push({ text: utterance.text, voice: utterance.voice ? utterance.voice.name : null });
    },
    cancel() {}, pause() {}, resume() {},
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
      oscillator.connect(destination);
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
def server(tmp_path, router, stand_in_files):
    port = free_port()
    env = {**os.environ, "BOOKINGS_DB": str(tmp_path / "voice.db"),
           "ROUTER_URL": f"http://127.0.0.1:{router.server_port}/v1/chat/completions",
           "FREELLMAPI_API_KEY": "test-key-not-real", "BOOKINGS_ENV_FILE": str(tmp_path / "no-such.env"),
           "STAND_IN_TRANSCRIPT_FILE": str(stand_in_files["transcript"]),
           "STAND_IN_RECEIVED_FILE": str(stand_in_files["received"]),
           "PYTHONPATH": os.pathsep.join([str(PROJECT), str(PROJECT / "tests")])}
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


@pytest.mark.parametrize("viewport", [DESKTOP, PHONE], ids=["desktop", "phone-390px"])
def test_talk_books_by_voice_speaks_the_reply_and_releases_the_microphone(
        open_page, server, router, stand_in_files, viewport):
    page = open_page(viewport=viewport)
    expect = playwright_sync.expect
    talk = page.locator("#talk")
    mute = page.locator("#mute-replies")
    reply = page.locator("#command-reply")
    confirm = page.locator("#command-confirm")
    expect(talk).to_have_text("Talk")
    expect(talk).to_have_attribute("aria-pressed", "false")
    expect(mute).to_have_attribute("aria-pressed", "false")

    # Tap to start, tap to stop: the transcript goes into the box and through the command flow, to a proposal.
    talk.click()
    expect(talk).to_have_attribute("aria-pressed", "true")
    expect(talk).to_have_text("Stop talking")
    page.wait_for_timeout(1200)
    talk.click()
    # The transcript waits in the box: nothing is sent until the Member taps Send.
    expect(page.get_by_label("Command")).to_have_value("lunch with Bob at noon", timeout=15000)
    assert page.locator("#command-understood").text_content() == ""
    assert router.seen == []
    assert received_count(stand_in_files) == 1  # the laptop received one recording
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    expect(page.locator("#command-understood")).to_contain_text("Nothing changes until you confirm.")
    expect(page.get_by_label("Command")).to_have_value("")  # the box is emptied once the command is sent
    assert microphone_released(page), "the microphone is still open after the recording stopped"
    assert "Bob" not in json.dumps(router.seen)  # the model was only shown a placeholder
    assert "Nothing changes until you confirm." in spoken(page)[-1]["text"]  # a spoken command speaks its proposal

    # Confirm books it, and the reply is spoken with the local voice.
    confirm.click()
    expect(reply).to_contain_text("Booked 'Lunch'")
    assert spoken(page)[-1]["text"].startswith("Booked 'Lunch'")
    assert spoken(page)[-1]["voice"] == LOCAL_VOICE["name"]

    # A typed command is shown but never spoken.
    count = len(spoken(page))
    page.get_by_label("Command").fill(f"what is on {FUTURE}")
    page.get_by_role("button", name="Send", exact=True).click()
    expect(reply).to_contain_text("Bookings on")
    assert len(spoken(page)) == count

    # Muted replies are shown and not spoken.
    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "true")
    expect(mute).to_have_text("Unmute replies")
    count = len(spoken(page))
    talk.click()
    page.wait_for_timeout(1200)
    talk.click()
    expect(page.get_by_label("Command")).to_have_value("lunch with Bob at noon", timeout=15000)
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    assert len(spoken(page)) == count
    page.locator("#command-cancel").click()
    expect(reply).to_have_text("Cancelled. Nothing was changed.")
    mute.click()
    expect(mute).to_have_attribute("aria-pressed", "false")

    assert no_sideways_scroll(page), "the voice controls are wider than the screen"


def test_the_transcript_is_sent_only_when_send_is_tapped_and_its_reply_is_spoken(open_page, router):
    page = open_page()
    talk = page.locator("#talk")
    talk.click()
    page.wait_for_timeout(1000)
    talk.click()
    expect = playwright_sync.expect
    expect(page.get_by_label("Command")).to_have_value("lunch with Bob at noon", timeout=15000)
    page.wait_for_timeout(500)
    assert router.seen == []
    page.get_by_role("button", name="Send", exact=True).click()
    expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
    assert "Nothing changes until you confirm." in spoken(page)[-1]["text"]


def test_speech_is_primed_inside_the_talk_tap_so_iOS_may_speak_later(open_page):
    page = open_page()
    before = page.evaluate("window.__primes")
    page.locator("#talk").click()
    assert page.evaluate("window.__primes") > before  # counted by the time the tap has returned


def test_an_empty_transcript_says_nothing_was_heard_and_sends_no_command(open_page, router, stand_in_files):
    page = open_page()
    stand_in_files["transcript"].write_text("")
    talk = page.locator("#talk")
    talk.click()
    page.wait_for_timeout(1000)
    talk.click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("Nothing was heard")
    assert router.seen == []
    assert microphone_released(page)


def test_a_recording_the_laptop_cannot_read_gets_the_reason_and_sends_nothing(open_page, router, stand_in_files):
    page = open_page()
    stand_in_files["transcript"].write_text("__unreadable__")
    talk = page.locator("#talk")
    talk.click()
    page.wait_for_timeout(1000)
    talk.click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("could not be read. Try again.")
    assert router.seen == []


def test_the_recording_stops_by_itself_after_60_seconds_and_the_transcript_waits_in_the_box(
        open_page, stand_in_files):
    page = open_page(clock=True)
    expect = playwright_sync.expect
    talk = page.locator("#talk")
    talk.click()
    page.clock.run_for(59_000)
    expect(talk).to_have_attribute("aria-pressed", "true")  # still recording at 59 seconds
    page.clock.run_for(2_000)
    expect(page.get_by_label("Command")).to_have_value("lunch with Bob at noon", timeout=15000)
    expect(page.locator("#command-reply")).to_contain_text("Check what was heard")
    expect(talk).to_have_attribute("aria-pressed", "false")
    assert microphone_released(page)
    assert received_count(stand_in_files) == 1


def test_leaving_the_page_while_talking_releases_the_microphone_and_sends_nothing(open_page, stand_in_files):
    page = open_page()
    talk = page.locator("#talk")
    talk.click()
    page.wait_for_timeout(800)
    assert not microphone_released(page)
    page.evaluate("window.dispatchEvent(new Event('pagehide'))")
    playwright_sync.expect(talk).to_have_attribute("aria-pressed", "false")
    assert microphone_released(page), "the microphone stayed open after the page was left"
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
    playwright_sync.expect(talk).to_have_attribute("aria-pressed", "false")
    assert microphone_released(page), "the microphone stayed open while the page was hidden"
    page.wait_for_timeout(1500)
    assert received_count(stand_in_files) == 0


def test_a_recorder_that_will_not_start_is_explained_and_the_microphone_is_released(open_page):
    page = open_page(recorder_start_error=True)
    page.locator("#talk").click()
    playwright_sync.expect(page.locator("#command-reply")).to_contain_text("cannot record")
    playwright_sync.expect(page.locator("#talk")).to_have_attribute("aria-pressed", "false")
    assert microphone_released(page)


def test_stopping_the_microphone_on_sign_out(open_page):
    page = open_page()
    page.locator("#talk").click()
    page.wait_for_timeout(800)
    assert not microphone_released(page)  # still recording
    page.locator("#sign-out").click()
    playwright_sync.expect(page.locator("#sign-in")).to_be_visible()
    assert microphone_released(page), "the microphone stayed open after sign-out"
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
    playwright_sync.expect(page.locator("#talk")).to_have_attribute("aria-pressed", "false")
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


def test_without_a_local_voice_replies_are_shown_and_not_spoken(open_page):
    for voices in ([], [REMOTE_VOICE]):
        page = open_page(voices=voices)
        talk = page.locator("#talk")
        talk.click()
        page.wait_for_timeout(1000)
        talk.click()
        playwright_sync.expect(page.get_by_label("Command")).to_have_value("lunch with Bob at noon", timeout=15000)
        page.get_by_role("button", name="Send", exact=True).click()
        playwright_sync.expect(page.locator("#command-understood")).to_contain_text("Book 'Lunch'", timeout=15000)
        page.locator("#command-cancel").click()
        playwright_sync.expect(page.locator("#command-reply")).to_have_text("Cancelled. Nothing was changed.")
        assert spoken(page) == [], voices
        playwright_sync.expect(page.locator("#speech-note")).to_contain_text("shown only")
