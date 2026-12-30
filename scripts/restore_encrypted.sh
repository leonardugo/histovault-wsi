#!/usr/bin/env bash
# Verify SHA-256 manifest and restore an AES-256-GCM encrypted HistoVault backup
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_FILE="${1:?Usage: restore_encrypted.sh <backup_file.wsi.enc> [restore_dir]}"
RESTORE_DIR="${2:-$ROOT/data/restored_verify}"
SHA_FILE="${BACKUP_FILE%.wsi.enc}.sha256"

if [[ -f "$SHA_FILE" ]]; then
  echo "Verifying SHA-256 manifest: $SHA_FILE"
  sha256sum -c "$SHA_FILE"
fi

TMP_TAR="$(mktemp /tmp/histovault_restore_XXXX.tar.gz)"
trap 'rm -f "$TMP_TAR"' EXIT

python3 - "$ROOT" "$BACKUP_FILE" "$TMP_TAR" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from backend.security.kms import kms
info = kms.decrypt_file_from_vault(Path(sys.argv[2]), Path(sys.argv[3]))
print(f"Decrypted backup OK — key_id={info['key_id']}, chunks_verified={info['chunks_verified']}")
PY

mkdir -p "$RESTORE_DIR"
tar -xzf "$TMP_TAR" -C "$RESTORE_DIR"
echo "Restored archive extracted cleanly to $RESTORE_DIR"
ls -la "$RESTORE_DIR"
