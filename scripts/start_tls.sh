#!/usr/bin/env bash
# Launch HistoVault WSI over TLS 1.2/1.3 using Uvicorn SSL
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TLS_DIR="$ROOT/data/tls"

if [[ ! -f "$TLS_DIR/server.crt" || ! -f "$TLS_DIR/server.key" ]]; then
  "$ROOT/scripts/generate_tls_cert.sh" "$TLS_DIR"
fi

cd "$ROOT"
exec uvicorn backend.main:app \
  --host 0.0.0.0 \
  --port "${PORT:-8443}" \
  --ssl-keyfile "$TLS_DIR/server.key" \
  --ssl-certfile "$TLS_DIR/server.crt"
