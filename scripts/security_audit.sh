#!/usr/bin/env bash
# Security hardening & baseline audit script
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
cd "$ROOT"

echo "=== 1. File permission checks ==="
for d in data/chu_clinical_zone data/kms_isolated data/encrypted_blobs; do
  if [[ -d "$d" ]]; then
    stat -c "%a %n" "$d"
  fi
done

echo "=== 2. Check for accidental hardcoded private keys or tokens ==="
! grep -rnE "BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY" backend frontend hpc || { echo "FAIL: Private key found!"; exit 1; }
echo "OK: No hardcoded private keys."

echo "=== 3. Optional pip-audit / bandit scan (if installed) ==="
if command -v pip-audit >/dev/null 2>&1; then
  pip-audit -r requirements.txt || true
else
  echo "INFO: pip-audit not installed (install with: pip install pip-audit)"
fi
if command -v bandit >/dev/null 2>&1; then
  bandit -q -r backend hpc || true
else
  echo "INFO: bandit not installed (install with: pip install bandit)"
fi

echo "=== 4. Automated RBAC, anonymizer, KMS, audit chain & pentest suites ==="
pytest -q tests/
