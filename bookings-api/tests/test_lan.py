"""Home Wi-Fi: phones reach the week view and the sign-in over the LAN, but while the admin password is the default,
the admin panel answers only to the laptop itself. Forwarded headers are never trusted. The CA certificate is the
only file offered to phones; the CA key and the server key are never served."""

import os
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import speech
from main import create_app

LAPTOP = ("127.0.0.1", 50000)
LAPTOP_V6 = ("::1", 50000)
PHONE = ("192.168.1.42", 50000)
DEFAULT_CREDENTIALS = {"username": "admin", "password": "admin"}
ADMIN_PATHS = ["/admin", "/admin/static/admin.js", "/admin/static/admin.css", "/admin/api/members"]


@pytest.fixture
def tls_folder(tmp_path, monkeypatch):
    """A folder that looks like the output of tls/make_certificate.sh: the CA key and server key sit beside it."""
    folder = tmp_path / "tls"
    folder.mkdir()
    (folder / "ca.crt").write_text("-----BEGIN CERTIFICATE-----\nPUBLIC-CA\n-----END CERTIFICATE-----\n")
    (folder / "ca.key").write_text("-----BEGIN PRIVATE KEY-----\nSECRET-CA-KEY\n-----END PRIVATE KEY-----\n")
    (folder / "server.key").write_text("-----BEGIN PRIVATE KEY-----\nSECRET-SERVER-KEY\n-----END PRIVATE KEY-----\n")
    (folder / "server.crt").write_text("-----BEGIN CERTIFICATE-----\nPUBLIC-SERVER\n-----END CERTIFICATE-----\n")
    monkeypatch.setenv("BOOKINGS_TLS_FOLDER", str(folder))
    return folder


def client_from(tmp_path, address, **kwargs):
    return TestClient(create_app(db_path=tmp_path / "lan.db", **kwargs), client=address)


def test_while_the_admin_password_is_the_default_the_phone_cannot_reach_the_admin_panel(tmp_path):
    with client_from(tmp_path, PHONE) as phone:
        for path in ADMIN_PATHS:
            reply = phone.get(path)
            assert reply.status_code == 403, path
            assert "this computer" in reply.json()["detail"].lower(), path
        reply = phone.post("/admin/login", json=DEFAULT_CREDENTIALS)
        assert reply.status_code == 403
        assert "ADMIN_PASSWORD" in reply.json()["detail"]


def test_a_correct_admin_login_from_the_phone_is_still_refused_before_anything_is_checked(tmp_path):
    with client_from(tmp_path, PHONE) as phone:
        reply = phone.post("/admin/login", json=DEFAULT_CREDENTIALS)
        assert reply.status_code == 403
        assert "set-cookie" not in {name.lower() for name in reply.headers}


def test_the_laptop_itself_reaches_the_admin_panel(tmp_path):
    with client_from(tmp_path, LAPTOP) as laptop:
        assert laptop.get("/admin").status_code == 200
        assert laptop.get("/admin/static/admin.js").status_code == 200
        assert laptop.get("/admin/api/members").status_code == 401  # reached: it asks for the admin sign-in
        assert laptop.post("/admin/login", json=DEFAULT_CREDENTIALS).status_code == 200


def test_the_laptop_reached_over_ipv6_loopback_is_the_laptop_too(tmp_path):
    with client_from(tmp_path, LAPTOP_V6) as laptop:
        assert laptop.get("/admin").status_code == 200


@pytest.mark.parametrize("headers", [
    {"X-Forwarded-For": "127.0.0.1"},
    {"X-Real-IP": "127.0.0.1"},
    {"Forwarded": "for=127.0.0.1"},
    {"Host": "localhost:8443", "X-Forwarded-Host": "localhost"},
])
def test_forwarded_headers_never_make_a_phone_the_laptop(tmp_path, headers):
    with client_from(tmp_path, PHONE) as phone:
        assert phone.get("/admin", headers=headers).status_code == 403
        assert phone.post("/admin/login", json=DEFAULT_CREDENTIALS, headers=headers).status_code == 403


def test_once_the_admin_password_is_changed_the_panel_answers_on_the_lan(tmp_path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "a-long-private-password")
    with client_from(tmp_path, PHONE) as phone:
        assert phone.get("/admin").status_code == 200
        assert phone.get("/admin/api/members").status_code == 401  # the panel's own sign-in still guards it


def test_the_week_view_and_sign_in_work_from_the_lan(tmp_path):
    # Alice's PIN is changed on the laptop first: while it is the default, her sign-in is for the laptop only.
    with client_from(tmp_path, LAPTOP) as laptop:
        assert laptop.post("/admin/login", json=DEFAULT_CREDENTIALS).status_code == 200
        alice = next(m for m in laptop.get("/admin/api/members").json() if m["name"] == "Alice")
        assert laptop.put(f"/admin/api/members/{alice['id']}/pin", json={"pin": "246810"}).status_code == 204
    with client_from(tmp_path, PHONE) as phone:
        assert phone.get("/").status_code == 200
        reply = phone.post("/login", json={"member": "Alice", "pin": "246810"})
        assert reply.status_code == 200
        assert phone.get("/bookings", params={"dayFrom": "2030-01-01", "dayTo": "2030-01-01"}).status_code == 200


# The default PIN: a Member who still has 1234 signs in only on the laptop, and a session made on the laptop stops
# working on the LAN until the PIN is changed.

def test_a_member_on_the_default_pin_cannot_sign_in_from_a_phone(tmp_path):
    with client_from(tmp_path, PHONE) as phone:
        reply = phone.post("/login", json={"member": "Alice", "pin": "1234"})

    assert reply.status_code == 403
    assert "admin panel" in reply.json()["detail"]
    assert "set-cookie" not in {name.lower() for name in reply.headers}


def test_the_default_pin_sign_in_works_on_the_laptop(tmp_path):
    with client_from(tmp_path, LAPTOP) as laptop:
        assert laptop.post("/login", json={"member": "Alice", "pin": "1234"}).status_code == 200


def test_a_wrong_pin_from_a_phone_is_still_just_wrong(tmp_path):
    with client_from(tmp_path, PHONE) as phone:
        assert phone.post("/login", json={"member": "Alice", "pin": "0000"}).status_code == 401


def test_an_existing_session_on_the_default_pin_stops_working_from_a_phone(tmp_path):
    with client_from(tmp_path, LAPTOP) as laptop:
        token = laptop.post("/login", json={"member": "Alice", "pin": "1234"}).json()["token"]
        assert laptop.get("/bookings", params={"dayFrom": "2030-01-01", "dayTo": "2030-01-01"},
                          headers={"Authorization": f"Bearer {token}"}).status_code == 200
    with client_from(tmp_path, PHONE) as phone:
        reply = phone.get("/bookings", params={"dayFrom": "2030-01-01", "dayTo": "2030-01-01"}, headers={"Authorization": f"Bearer {token}"})

    assert reply.status_code == 403
    assert "admin panel" in reply.json()["detail"]


# The API documentation is for the laptop only.

@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
def test_the_api_documentation_is_only_for_the_laptop(tmp_path, path):
    with client_from(tmp_path, PHONE) as phone:
        assert phone.get(path).status_code == 404
    with client_from(tmp_path, LAPTOP) as laptop:
        assert laptop.get(path).status_code == 200


# Host names: when the LAN names are set (start_lan.sh sets them), only those and the loopback names are answered.

@pytest.mark.parametrize("host", [
    "localhost:8443", "127.0.0.1:8443", "[::1]:8443", "192.168.1.20:8443", "bookings-laptop.local:8443",
])
def test_the_expected_host_names_are_answered(tmp_path, monkeypatch, host):
    monkeypatch.setenv("BOOKINGS_ALLOWED_HOSTS", "192.168.1.20,bookings-laptop.local")
    with client_from(tmp_path, PHONE) as phone:
        assert phone.get("/", headers={"Host": host}).status_code == 200


@pytest.mark.parametrize("host", [
    "evil.example.com", "192.168.1.99:8443", "attacker.local", "localhost.evil.example", "bookings-laptop.local.evil",
])
def test_an_unexpected_host_name_is_refused(tmp_path, monkeypatch, host):
    monkeypatch.setenv("BOOKINGS_ALLOWED_HOSTS", "192.168.1.20,bookings-laptop.local")
    with client_from(tmp_path, PHONE) as phone:
        reply = phone.get("/", headers={"Host": host})

    assert reply.status_code == 400
    assert reply.json()["detail"] == "Unexpected host name. Open the address the laptop printed."


# Body size: refused before any route reads it or checks a sign-in.

def test_a_body_over_the_limit_is_refused_with_413_before_sign_in(tmp_path, monkeypatch):
    monkeypatch.setattr(speech, "MAX_AUDIO_BYTES", 1000)
    with client_from(tmp_path, LAPTOP) as laptop:
        reply = laptop.post("/login", content=b"x" * 1001, headers={"Content-Type": "application/json"})

    assert reply.status_code == 413
    assert "too large" in reply.json()["detail"].lower()


def test_a_chunked_body_over_the_limit_is_refused_with_413(tmp_path, monkeypatch):
    monkeypatch.setattr(speech, "MAX_AUDIO_BYTES", 1000)

    def chunks():
        for _ in range(20):
            yield b"x" * 100

    with client_from(tmp_path, LAPTOP) as laptop:
        reply = laptop.post("/login", content=chunks(), headers={"Content-Type": "application/json"})

    assert reply.status_code == 413


def test_the_ca_certificate_is_offered_to_phones(tmp_path, tls_folder):
    with client_from(tmp_path, PHONE) as phone:
        reply = phone.get("/ca.crt")

    assert reply.status_code == 200
    assert reply.content == (tls_folder / "ca.crt").read_bytes()
    assert reply.headers["content-type"].startswith("application/x-x509-ca-cert")


@pytest.mark.parametrize("path", [
    "/ca.key", "/tls/ca.key", "/tls/server.key", "/tls/server.crt", "/tls/ca.crt", "/../tls/ca.key",
    "/static/../../tls/ca.key", "/tls/", "/admin/static/../../../tls/ca.key",
])
def test_no_key_and_no_other_file_from_the_tls_folder_is_ever_served(tmp_path, tls_folder, path):
    with client_from(tmp_path, LAPTOP) as laptop:
        reply = laptop.get(path)

    body = reply.content.decode(errors="replace")
    assert "SECRET" not in body
    assert "PUBLIC-SERVER" not in body
    assert reply.status_code in (400, 401, 403, 404, 405)


def test_without_a_certificate_yet_the_page_says_how_to_make_one(tmp_path, monkeypatch):
    monkeypatch.setenv("BOOKINGS_TLS_FOLDER", str(tmp_path / "nothing-here"))
    with client_from(tmp_path, PHONE) as phone:
        reply = phone.get("/ca.crt")

    assert reply.status_code == 404
    assert "make_certificate" in reply.json()["detail"]


def test_the_default_tls_folder_is_inside_bookings_api_and_git_ignored():
    project = Path(__file__).parent.parent
    assert (project / ".gitignore").read_text().split().count("tls/") == 1


def test_the_default_tls_folder_is_the_tls_folder_beside_main_and_git_ignores_its_keys():
    """Where the server looks for the certificates, and where make_certificate.sh writes them, must be the same
    folder, and git must never see its files."""
    import main

    project = Path(__file__).parent.parent
    assert main.TLS_DIR == project / "tls"
    ignored = subprocess.run(["git", "check-ignore", "-q", str(project / "tls" / "ca.key")], cwd=project)
    assert ignored.returncode == 0


# start_lan.sh: the server listens on the certificate's LAN address only. It is run here in dry-run mode, which
# prints the command and starts nothing, so no test listens on the Wi-Fi.

PROJECT = Path(__file__).parent.parent
START = PROJECT / "start_lan.sh"
MAKE = PROJECT / "make_certificate.sh"
LAN_IP = "192.168.1.20"
LAN_NAME = "bookings-laptop.local"


def made_folder(tmp_path):
    folder = tmp_path / "tls"
    reply = subprocess.run(["/bin/bash", str(MAKE), LAN_IP, LAN_NAME, str(folder)], capture_output=True, text=True)
    assert reply.returncode == 0, reply.stderr
    return folder


def start_lan(folder, local_addresses, dry_run=True):
    env = {**os.environ, "BOOKINGS_TLS_FOLDER": str(folder), "BOOKINGS_LOCAL_ADDRESSES": local_addresses}
    if dry_run:
        env["BOOKINGS_START_DRY_RUN"] = "1"
    return subprocess.run(["/bin/bash", str(START)], env=env, capture_output=True, text=True, timeout=60)


def test_the_server_is_started_on_the_certificates_lan_address_only(tmp_path):
    reply = start_lan(made_folder(tmp_path), f"127.0.0.1 {LAN_IP}")

    assert reply.returncode == 0, reply.stderr
    command = reply.stdout.split()
    assert command[command.index("--host") + 1] == LAN_IP
    assert "0.0.0.0" not in reply.stdout
    assert command[command.index("--port") + 1] == "8443"
    assert "--no-proxy-headers" in command
    assert command[command.index("--ssl-certfile") + 1].endswith("/server.crt")
    assert command[command.index("--ssl-keyfile") + 1].endswith("/server.key")
    assert f"BOOKINGS_ALLOWED_HOSTS={LAN_IP},{LAN_NAME}" in reply.stdout


def test_the_server_is_not_started_when_the_certificate_address_is_no_longer_this_computers(tmp_path):
    reply = start_lan(made_folder(tmp_path), "127.0.0.1 192.168.1.77")

    assert reply.returncode == 1
    assert "not on this computer" in reply.stderr
    assert "uvicorn" not in reply.stdout


def test_without_a_certificate_the_server_does_not_start(tmp_path):
    reply = start_lan(tmp_path / "nothing", f"127.0.0.1 {LAN_IP}")

    assert reply.returncode == 1
    assert "make_certificate.sh" in reply.stderr
    assert "uvicorn" not in reply.stdout
