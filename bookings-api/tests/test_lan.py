"""Home Wi-Fi: phones reach the week view and the sign-in over the LAN, but while the admin password is the default,
the admin panel answers only to the laptop itself. Forwarded headers are never trusted. The CA certificate is the
only file offered to phones; the CA key and the server key are never served."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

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
    with client_from(tmp_path, PHONE) as phone:
        assert phone.get("/").status_code == 200
        reply = phone.post("/login", json={"member": "Alice", "pin": "1234"})
        assert reply.status_code == 200
        assert phone.get("/bookings", params={"date": "2030-01-01"}).status_code == 200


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
