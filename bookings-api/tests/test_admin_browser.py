"""Browser test of the admin panel: a real server on a free port, driven by the installed Google Chrome."""

import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

playwright_sync = pytest.importorskip("playwright.sync_api")

PROJECT = Path(__file__).parent.parent
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

pytestmark = pytest.mark.skipif(
    not CHROME.exists(), reason=f"Google Chrome is not installed at {CHROME}; the browser test needs it"
)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    """Starts the backend with a temporary database on a free port, and stops it afterwards."""
    port = free_port()
    env = {**os.environ, "BOOKINGS_DB": str(tmp_path / "browser.db")}
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "main:create_app", "--factory", "--host", "127.0.0.1", "--port", str(port)],
        cwd=PROJECT, env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(f"{base}/admin", timeout=1)
                break
            except urllib.error.HTTPError:  # the server answered, so it is up
                break
            except (urllib.error.URLError, OSError):  # not listening yet
                time.sleep(0.1)
        else:
            pytest.fail("the server did not start")
        yield base
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_signing_in_to_the_admin_panel_and_adding_a_member(server):
    with playwright_sync.sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page()
            page.goto(f"{server}/admin")

            page.get_by_label("Username").fill("admin")
            page.get_by_label("Password").fill("admin")
            page.get_by_role("button", name="Sign in").click()

            page.get_by_label("New member name").fill("Carol")
            page.get_by_role("button", name="Add member").click()

            members = page.locator("#members-list")
            playwright_sync.expect(members).to_contain_text("Carol")
            playwright_sync.expect(members).to_contain_text("Alice")
        finally:
            browser.close()
