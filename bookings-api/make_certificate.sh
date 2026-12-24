#!/bin/bash
# Makes the certificates for the bookings server on home Wi-Fi, with the system openssl:
#   ./make_certificate.sh LAN_IP NAME [FOLDER]
#   e.g. ./make_certificate.sh 192.168.1.20 bookings-laptop.local
#
# A local certificate authority (CA) signs a server certificate for the laptop's LAN IP, 127.0.0.1, localhost and
# NAME (the .local name). Phones trust the CA once (see the README). FOLDER defaults to tls/ beside this script,
# which is git-ignored.
#
# ca.key and server.key stay on this laptop with mode 0600 and are never served. Only ca.crt is offered to phones,
# at /ca.crt. Running it again keeps the CA, so phones keep trusting it, and makes a new server certificate, which
# is what a new LAN IP needs. The server certificate is valid for 397 days, the most iOS accepts.
set -euo pipefail

OPENSSL="${OPENSSL:-/usr/bin/openssl}"
DAYS_SERVER=397
DAYS_CA=3650

usage() {
  echo "usage: $0 LAN_IP NAME [FOLDER]" >&2
  echo "  LAN_IP is this laptop's address on home Wi-Fi, e.g. 192.168.1.20" >&2
  echo "  NAME is the .local name of this laptop, e.g. bookings-laptop.local" >&2
  exit 2
}

[ $# -ge 2 ] && [ $# -le 3 ] || usage
IP="$1"
NAME="$2"
HERE="$(cd "$(dirname "$0")" && pwd)"
FOLDER="${3:-$HERE/tls}"

if ! [[ "$IP" =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] \
  || [ "${BASH_REMATCH[1]}" -gt 255 ] || [ "${BASH_REMATCH[2]}" -gt 255 ] \
  || [ "${BASH_REMATCH[3]}" -gt 255 ] || [ "${BASH_REMATCH[4]}" -gt 255 ]; then
  echo "LAN_IP must be an IPv4 address such as 192.168.1.20, not: $IP" >&2
  exit 2
fi
if ! [[ "$NAME" =~ ^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)*$ ]] || [[ "$NAME" =~ ^[0-9.]+$ ]]; then
  echo "NAME must be a host name such as bookings-laptop.local, not: $NAME" >&2
  exit 2
fi
if [ ! -x "$OPENSSL" ]; then
  echo "openssl not found at $OPENSSL (set OPENSSL to the path of the system openssl)" >&2
  exit 1
fi

umask 077
mkdir -p "$FOLDER"
chmod 700 "$FOLDER"
WORK="$(mktemp -d "${TMPDIR:-/tmp}/bookings-cert.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

if [ ! -f "$FOLDER/ca.key" ] || [ ! -f "$FOLDER/ca.crt" ]; then
  "$OPENSSL" genrsa -out "$FOLDER/ca.key" 2048 2>/dev/null
  chmod 600 "$FOLDER/ca.key"
  "$OPENSSL" req -x509 -new -key "$FOLDER/ca.key" -sha256 -days "$DAYS_CA" \
    -subj "/CN=Family Bookings local CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "$FOLDER/ca.crt"
fi

"$OPENSSL" genrsa -out "$FOLDER/server.key" 2048 2>/dev/null
chmod 600 "$FOLDER/server.key"
"$OPENSSL" req -new -key "$FOLDER/server.key" -subj "/CN=$NAME" -out "$WORK/server.csr"
cat > "$WORK/server.ext" <<EOF
basicConstraints=critical,CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=IP:$IP,IP:127.0.0.1,DNS:localhost,DNS:$NAME
EOF
SERIAL="0x$("$OPENSSL" rand -hex 16)"
"$OPENSSL" x509 -req -in "$WORK/server.csr" -CA "$FOLDER/ca.crt" -CAkey "$FOLDER/ca.key" \
  -set_serial "$SERIAL" -days "$DAYS_SERVER" -sha256 -extfile "$WORK/server.ext" -out "$FOLDER/server.crt"

echo "Made $FOLDER/server.crt for $IP, localhost and $NAME."
echo "CA fingerprint (SHA-256): $("$OPENSSL" x509 -noout -fingerprint -sha256 -in "$FOLDER/ca.crt" | cut -d= -f2)"
echo "Check it on the phone against the one shown when the profile or certificate is installed."
echo "Phones install $FOLDER/ca.crt (served at https://$NAME:8443/ca.crt once the server runs)."
