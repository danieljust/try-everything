#!/bin/bash
# Starts the bookings server on home Wi-Fi over https, with the certificate that make_certificate.sh made.
#
# The server listens on the certificate's LAN address only (one uvicorn process takes one address), so the laptop
# itself reaches it at https://LAN_IP:8443/ as well as the phones. It refuses to start if that address is no longer
# one of this computer's addresses, which happens when the Wi-Fi address changes: make a new certificate then.
# The names it answers to (the LAN address, the .local name, localhost and the loopback addresses) are set for the
# app, which refuses any other Host header. Proxy headers are not read.
#
# Settings for tests and for unusual setups:
#   BOOKINGS_TLS_FOLDER         the folder with server.crt and server.key (default: tls/ beside this script)
#   BOOKINGS_LOCAL_ADDRESSES    this computer's addresses, space separated (default: from ifconfig)
#   BOOKINGS_START_DRY_RUN=1    print the settings and the command, and start nothing
set -euo pipefail
cd "$(dirname "$0")"

TLS="${BOOKINGS_TLS_FOLDER:-$PWD/tls}"
CERT="$TLS/server.crt"
KEY="$TLS/server.key"
if [ ! -f "$CERT" ] || [ ! -f "$KEY" ]; then
  echo "No certificate yet in $TLS. Run ./make_certificate.sh LAN_IP NAME first (see the README)." >&2
  exit 1
fi

TEXT="$(/usr/bin/openssl x509 -in "$CERT" -noout -text)"
IP="$(printf '%s\n' "$TEXT" | grep -o 'IP Address:[0-9.]*' | sed 's/^IP Address://' | grep -v '^127\.0\.0\.1$' | head -1 || true)"
NAME="$(printf '%s\n' "$TEXT" | grep -o 'DNS:[^, ]*' | sed 's/^DNS://' | grep -v '^localhost$' | head -1 || true)"
if [ -z "$IP" ] || [ -z "$NAME" ]; then
  echo "$CERT does not name a LAN address and a .local name. Make a new certificate (see the README)." >&2
  exit 1
fi

LOCAL="${BOOKINGS_LOCAL_ADDRESSES:-$(ifconfig 2>/dev/null | awk '$1 == "inet" { print $2 }')}"
LOCAL="$(printf '%s\n' "$LOCAL" | tr '\n' ' ')"
case " $LOCAL " in
  *" $IP "*) ;;
  *)
    echo "The certificate's address $IP is not on this computer any more (it is not one of its addresses)." >&2
    echo "Make a new certificate for the current address, then start again (see the README)." >&2
    exit 1
    ;;
esac

export BOOKINGS_ALLOWED_HOSTS="$IP,$NAME"
COMMAND=(.venv/bin/uvicorn main:create_app --factory --host "$IP" --port 8443
  --ssl-keyfile "$KEY" --ssl-certfile "$CERT" --no-proxy-headers)

if [ "${BOOKINGS_START_DRY_RUN:-}" = "1" ]; then
  echo "BOOKINGS_ALLOWED_HOSTS=$BOOKINGS_ALLOWED_HOSTS"
  printf '%s ' "${COMMAND[@]}"
  echo
  exit 0
fi
exec "${COMMAND[@]}"
