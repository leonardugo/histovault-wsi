#!/usr/bin/env bash
# Encrypted off-site backup using AES-256-GCM envelope encryption (tar + KMS)
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
BACKUP_DIR="${1:-$ROOT/data/backups}"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TAR_TMP="$(mktemp "/tmp/histovault_backup_${STAMP}_XXXX.tar.gz")"
trap 'rm -f "$TAR_TMP"' EXIT

tar -czf "$TAR_TMP" -C "$ROOT/data" platform.db encrypted_blobs analysis_results

python3 - "$ROOT" "$TAR_TMP" "$BACKUP_DIR/backup_${STAMP}.wsi.enc" <<'PY'
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from backend.security.kms import kms
src = Path(sys.argv[2])
dst_tmp, key_id = kms.encrypt_file_to_vault(src, f"backup_{src.stem}")
dst_tmp.rename(sys.argv[3])
print(f"Encrypted backup saved to {sys.argv[3]} using KMS key {key_id}")
PY

chmod 600 "$BACKUP_DIR/backup_${STAMP}.wsi.enc"
sha256sum "$BACKUP_DIR/backup_${STAMP}.wsi.enc" > "$BACKUP_DIR/backup_${STAMP}.sha256"
echo "Backup integrity checksum saved to $BACKUP_DIR/backup_${STAMP}.sha256"
