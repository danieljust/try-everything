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
    """Records each request and answers with whatever the test set."""

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.requests: list = []
        self.authorizations: list = []
        self.queued: list = []  # replies to send first, one per request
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
        self.server.requests.append((self.command, self.path, body))
        self.server.authorizations.append(self.headers.get("Authorization"))
        time.sleep(self.server.delay)
        reply = self.server.queued.pop(0) if self.server.queued else self.server.reply
        payload = json.dumps(reply).encode()
        self.send_response(self.server.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload) + (50 if self.server.cut_short else 0)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = answer

    def log_message(self, *args):
        pass


@pytest.fixture(autouse=True)
def no_member_setting(monkeypatch):
    """A developer's own .env must not change which member the tests book for."""
    monkeypatch.delenv("BOOKINGS_MEMBER", raising=False)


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
