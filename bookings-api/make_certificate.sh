#!/bin/bash
# Makes the certificates for the bookings server on home Wi-Fi, with the system openssl:
#   ./make_certificate.sh LAN_IP NAME [FOLDER]
#   e.g. ./make_certificate.sh 192.168.1.20 bookings-laptop.local
#
# A local certificate authority (CA) signs a server certificate for the laptop's LAN IP, 127.0.0.1, localhost and
# NAME (the .local name). Phones trust the CA once (see the README). FOLDER defaults to tls/ beside this script,
# which is git-ignored.
#
# The CA can sign only servers (pathlen 0), and only for localhost, *.local names and private IP addresses (a name
# constraint). ca.key and server.key stay on this laptop with mode 0600 and are never served. Only ca.crt is offered
# to phones, at /ca.crt. Running it again keeps the CA, so phones keep trusting it, and makes a new server certificate,
# which is what a new LAN IP needs. The server certificate is valid for 397 days, the most iOS accepts.
#
# The script never changes the mode of a folder that already exists. It refuses to replace a CA: a ca.key with no
# ca.crt, or a ca.crt made before the name constraints, must be moved away by hand first.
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
case "$IP" in
  10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*) ;;
  *) echo "LAN_IP must be a private address (10.x, 172.16-31.x or 192.168.x), not: $IP" >&2; exit 2 ;;
esac
if [ ! -x "$OPENSSL" ]; then
  echo "openssl not found at $OPENSSL (set OPENSSL to the path of the system openssl)" >&2
  exit 1
fi

umask 077
mkdir -p "$FOLDER"  # a folder that already exists keeps its mode; a new one is private by the umask
WORK="$(mktemp -d "${TMPDIR:-/tmp}/bookings-cert.XXXXXX")"
trap 'rm -rf "$WORK"' EXIT

if [ -f "$FOLDER/ca.key" ] && [ ! -f "$FOLDER/ca.crt" ]; then
  echo "$FOLDER has ca.key but no ca.crt, so it will not replace the CA key. Move ca.key away, then run again." >&2
  exit 1
fi
if [ -f "$FOLDER/ca.crt" ] && [ ! -f "$FOLDER/ca.key" ]; then
  echo "$FOLDER has ca.crt but no ca.key, so it cannot sign. Move ca.crt away, then run again." >&2
  exit 1
fi
if [ -f "$FOLDER/ca.crt" ] && ! "$OPENSSL" x509 -in "$FOLDER/ca.crt" -noout -text | grep -q "Name Constraints"; then
  echo "$FOLDER/ca.crt was made before the name limits were added. Phones would trust it for any name, so it is not reused." >&2
  echo "Move the folder away, run again, and install the new ca.crt on each phone." >&2
  exit 1
fi
if [ ! -f "$FOLDER/ca.key" ] || [ ! -f "$FOLDER/ca.crt" ]; then
  "$OPENSSL" genrsa -out "$FOLDER/ca.key" 2048 2>/dev/null
  chmod 600 "$FOLDER/ca.key"
  # The CA's extensions come from a config file: LibreSSL's -addext cannot write name constraints.
  cat > "$WORK/ca.cnf" <<EOF_CA
[req]
distinguished_name = dn
x509_extensions = v3_ca
prompt = no
[dn]
CN = Family Bookings local CA
[v3_ca]
basicConstraints = critical,CA:TRUE,pathlen:0
keyUsage = critical,keyCertSign,cRLSign
nameConstraints = critical,@limits
[limits]
permitted;DNS.1 = .local
permitted;DNS.2 = localhost
permitted;IP.1 = 127.0.0.0/255.0.0.0
permitted;IP.2 = 10.0.0.0/255.0.0.0
permitted;IP.3 = 172.16.0.0/255.240.0.0
permitted;IP.4 = 192.168.0.0/255.255.0.0
EOF_CA
  "$OPENSSL" req -x509 -new -config "$WORK/ca.cnf" -key "$FOLDER/ca.key" -sha256 -days "$DAYS_CA" \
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
