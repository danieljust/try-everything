"""make_certificate.sh, run in a temporary folder with the system openssl: the CA and the server certificate must chain,
the server certificate must suit iOS (subjectAltName with the LAN IP, localhost and the .local name, serverAuth, at
most 398 days), the keys must be private to the owner, and running it again keeps the same CA."""

import datetime
import ipaddress
import os
import stat
import subprocess
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

PROJECT = Path(__file__).parent.parent
SCRIPT = PROJECT / "make_certificate.sh"
LAN_IP = "192.168.1.20"
NAME = "bookings-laptop.local"


def run_script(*arguments, folder=None):
    command = ["/bin/bash", str(SCRIPT), *arguments]
    return subprocess.run(command, capture_output=True, text=True, timeout=120)


@pytest.fixture
def made(tmp_path):
    folder = tmp_path / "tls"
    reply = run_script(LAN_IP, NAME, str(folder))
    assert reply.returncode == 0, reply.stderr
    return folder


def load(path):
    return x509.load_pem_x509_certificate(path.read_bytes())


def test_the_certificates_chain_with_the_system_openssl(made):
    reply = subprocess.run(["/usr/bin/openssl", "verify", "-CAfile", str(made / "ca.crt"), str(made / "server.crt")],
                           capture_output=True, text=True)
    assert reply.returncode == 0, reply.stdout + reply.stderr
    assert "OK" in reply.stdout


def test_the_server_certificate_names_the_lan_ip_localhost_and_the_local_name(made):
    names = load(made / "server.crt").extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address(LAN_IP) in names.get_values_for_type(x509.IPAddress)
    assert ipaddress.ip_address("127.0.0.1") in names.get_values_for_type(x509.IPAddress)
    assert "localhost" in names.get_values_for_type(x509.DNSName)
    assert NAME in names.get_values_for_type(x509.DNSName)


def test_the_server_certificate_is_a_leaf_for_server_authentication_and_short_lived(made):
    certificate = load(made / "server.crt")
    basic = certificate.extensions.get_extension_for_class(x509.BasicConstraints).value
    usage = certificate.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
    assert basic.ca is False
    assert ExtendedKeyUsageOID.SERVER_AUTH in usage
    lifetime = certificate.not_valid_after_utc - certificate.not_valid_before_utc
    assert lifetime <= datetime.timedelta(days=398)
    assert certificate.not_valid_after_utc > datetime.datetime.now(datetime.timezone.utc)


def test_the_ca_is_a_certificate_authority_and_the_server_is_signed_by_it(made):
    authority = load(made / "ca.crt")
    basic = authority.extensions.get_extension_for_class(x509.BasicConstraints).value
    assert basic.ca is True
    server = load(made / "server.crt")
    assert server.issuer == authority.subject


def test_the_ca_key_and_the_server_key_are_readable_by_the_owner_only(made):
    for name in ("ca.key", "server.key"):
        mode = stat.S_IMODE(os.stat(made / name).st_mode)
        assert mode == 0o600, (name, oct(mode))


def test_the_keys_are_not_in_the_certificates_and_the_ca_key_is_not_in_the_server_files(made):
    ca_key = (made / "ca.key").read_bytes()
    server_files = (made / "server.crt").read_bytes() + (made / "server.key").read_bytes()
    assert ca_key not in server_files
    assert b"PRIVATE KEY" not in (made / "ca.crt").read_bytes()


def test_running_it_again_keeps_the_same_ca_so_phones_keep_trusting_it(made):
    before = (made / "ca.crt").read_bytes()
    reply = run_script("192.168.1.99", NAME, str(made))
    assert reply.returncode == 0, reply.stderr
    assert (made / "ca.crt").read_bytes() == before
    names = load(made / "server.crt").extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    assert ipaddress.ip_address("192.168.1.99") in names.get_values_for_type(x509.IPAddress)


def test_a_name_that_is_not_an_ip_address_is_refused(tmp_path):
    reply = run_script("not-an-address", NAME, str(tmp_path / "tls"))
    assert reply.returncode != 0
    assert not (tmp_path / "tls" / "server.crt").exists()


def test_it_writes_only_four_files_into_the_folder_given(tmp_path):
    folder = tmp_path / "only-here"
    reply = run_script(LAN_IP, NAME, str(folder))
    assert reply.returncode == 0, reply.stderr
    assert sorted(path.name for path in folder.iterdir()) == ["ca.crt", "ca.key", "server.crt", "server.key"]
