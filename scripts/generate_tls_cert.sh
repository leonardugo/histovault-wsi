#!/usr/bin/env bash
# Generate a local self-signed TLS 1.3 / SAN certificate for dev/demo HTTPS testing
set -euo pipefail

TLS_DIR="${1:-$(dirname "$0")/../data/tls}"
mkdir -p "$TLS_DIR"
chmod 700 "$TLS_DIR"

openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 \
  -sha256 -days 365 -nodes \
  -keyout "$TLS_DIR/server.key" \
  -out "$TLS_DIR/server.crt" \
  -subj "/C=FR/ST=Bourgogne-Franche-Comte/L=Dijon/O=UBE-M2-Health-AI/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"

chmod 600 "$TLS_DIR/server.key"
echo "Generated TLS certificate at $TLS_DIR/server.crt (ECDSA P-256, SAN localhost/127.0.0.1)"
