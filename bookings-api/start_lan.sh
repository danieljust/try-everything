#!/bin/bash
# Starts the bookings server on home Wi-Fi over https, with the certificate that make_certificate.sh made.
# Phones open https://LAN_IP:8443/ (the IP given to make_certificate.sh). This laptop also reaches it at
# https://localhost:8443/. Proxy headers are not read: the admin panel's laptop-only rule depends on the real address.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -f tls/server.crt ] || [ ! -f tls/server.key ]; then
  echo "No certificate yet. Run ./make_certificate.sh LAN_IP NAME first (see the README)." >&2
  exit 1
fi
exec .venv/bin/uvicorn main:create_app --factory --host 0.0.0.0 --port 8443 \
  --ssl-keyfile tls/server.key --ssl-certfile tls/server.crt --no-proxy-headers
