"""Stand-in HTTP server for the voice app's tests: the bookings backend or the model router."""

import json
import os
import socketserver
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

os.environ["LANGFUSE_TRACING_ENABLED"] = "false"  # tests must not send traces


class StandIn(ThreadingHTTPServer):
    """Records each request and answers with whatever the test set.

    Sign-in requests (POST /login) are kept apart in `logins`, so the booking assertions see only bookings.
    """

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests: list = []
        self.authorizations: list = []
        self.logins: list = []  # the body of each sign-in request, PIN included
        self.login_status, self.login_reply = 200, {"member": "Alice", "token": "tok-alice"}
        self.next_login_statuses: list = []  # statuses for the next sign-ins, one each, before `login_status`
        self.queued: list = []  # replies to send first, one per request
        self.next_statuses: list = []  # statuses for the next requests, one each, before `status`
        self.status, self.reply, self.delay = 200, [], 0.0
        self.cut_short = False  # announce a longer reply than is sent, then hang up

    def server_bind(self):
        # HTTPServer also looks up the machine's host name here, which can stall for half a minute on macOS.
        socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class Handler(BaseHTTPRequestHandler):
    def answer(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length)) if length else None
        if self.path == "/login":
            self.server.logins.append(body)
            status = self.server.next_login_statuses.pop(0) if self.server.next_login_statuses else self.server.login_status
            self.send(status, self.server.login_reply, cut_short=False)
            return
        self.server.requests.append((self.command, self.path, body))
        self.server.authorizations.append(self.headers.get("Authorization"))
        time.sleep(self.server.delay)
        reply = self.server.queued.pop(0) if self.server.queued else self.server.reply
        status = self.server.next_statuses.pop(0) if self.server.next_statuses else self.server.status
        self.send(status, reply, cut_short=self.server.cut_short)

    def send(self, status, reply, cut_short):
        payload = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload) + (50 if cut_short else 0)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = answer

    def log_message(self, *args):
        pass


@pytest.fixture(autouse=True)
def no_member_setting(monkeypatch):
    """A developer's own .env must not change which member the tests book for, or with which PIN."""
    monkeypatch.delenv("BOOKINGS_MEMBER", raising=False)
    monkeypatch.delenv("BOOKINGS_PIN", raising=False)


@pytest.fixture(autouse=True)
def no_signed_in_tokens(monkeypatch):
    """Each test starts signed out: the app keeps its tokens between calls, so they must not leak."""
    monkeypatch.setattr("voice.BOOKINGS_TOKENS", {}, raising=False)
    monkeypatch.setattr("voice.REFUSED_SIGN_INS", set(), raising=False)


@pytest.fixture
def backend(monkeypatch):
    server = StandIn()
    server.handle_error = lambda *args: None  # the timeout test hangs up early on purpose
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setenv("BOOKINGS_API_URL", server.url)
    yield server
    server.shutdown()
    server.server_close()
