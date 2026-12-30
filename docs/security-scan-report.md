# Security Scan & Hardening Report

Generated as part of Proposal §5.2 (*Security hardening: dependency scanning, signed containers, secrets management, backups with encrypted copies, and a basic penetration or vulnerability test of the application*).

## 1. Static Analysis (`bandit -r backend hpc`)
- **Initial scan**: `0 High`, `1 Medium` (`B608` dynamic SQL `WHERE` clause in `audit.py`), `4 Low` (`B101` asserts in `reader.py`, `B110` broad except in `anonymizer.py`, `B105` false-positive `'bearer'` literal in `main.py`).
- **Remediations applied**:
  - Rewrote `list_audit_events()` in `backend/security/audit.py` to use fully static parameterized SQL.
  - Replaced `assert` statements in `backend/wsi/reader.py` with explicit `RuntimeError` checks.
  - Narrowed exception handling in `backend/security/anonymizer.py` to `(json.JSONDecodeError, TypeError, ValueError)`.
  - Annotated RFC 6750 `"bearer"` scheme string with `# nosec: B105`.
- **Result after remediation**: **`0 High · 0 Medium · 0 Low` issues**.

## 2. Dependency Vulnerability Audit (`pip-audit -r requirements.txt`)
- **Initial pinned scan**: Flagged `113` known vulnerabilities across outdated pinned versions (`python-multipart 0.0.20`, `pillow 11.1.0`, `cryptography 44.0.0`, `pytest 8.3.4`, `starlette 0.41.3`).
- **Remediation applied**: Upgraded `requirements.txt` to current patched versions (`fastapi 0.163.2`, `uvicorn 0.54.0`, `starlette 1.10.0`, `python-multipart 0.0.34`, `Pillow 13.0.0`, `cryptography 50.0.2`, `pytest 9.2.0`, `tifffile 2026.12.12`, `scikit-image 0.26.0`).
- **Remaining findings**: **`1` advisory** (`Pillow 13.0.0` — `CVE-2026-137940`, no fixed release published at scan time).
  - *Compensating controls:* Strict file-extension allowlist (`.tif/.tiff/.svs/.ndpi`), streaming upload size cap (`MAX_UPLOAD_MB=512`), non-root container (`UID 1001`, `cap_drop: [ALL]`, `no-new-privileges`), and internal network isolation. Monitor upstream Pillow releases for a patch.

## 3. Automated API Penetration Test Suite (`tests/test_security_pentest.py`)
Covers:
- JWT `alg=none` forgery, role-claim tampering, and corrupted signature rejection (`401`).
- SQL injection payloads on login & audit filters (neutralized via bound parameters).
- Path traversal attempts on `slide_id` and invalid associated image kinds (`400`/`404`).
- Cross-role IDOR privilege escalation across `clinician`, `researcher`, and `admin` (`403` + audited `DENY`).
- Direct upload of PII-contaminated slide to `pseudonymized` zone (`422` rejected) and unsupported file extensions (`400`).
- Security response headers (`nosniff`, `DENY`, `same-origin`, `no-store`) and audited failed logins.
- AES-256-GCM ciphertext bit-flip detection (`InvalidTag` raised immediately).

## 4. Backup & Restore Verification
- `scripts/backup_encrypted.sh` generates chunked AES-256-GCM archives + SHA-256 manifest.
- `scripts/restore_encrypted.sh` verifies SHA-256 checksum, decrypts & authenticates every 4 MB chunk, and restores cleanly (tested roundtrip: `3 chunks verified OK`).

## 5. Container & TLS Hardening
- Multi-stage non-root `Dockerfile` with `libopenslide0` + healthcheck.
- `docker-compose.yml` validated with `internal_hds` isolated network, separate `wsi_kms` volume, `nginx.conf` TLS 1.2/1.3 proxy, and optional MinIO S3-compatible profile (`--profile s3`).
- Production checklist: sign built container images with **Cosign** (`cosign sign`), integrate **OIDC/SSO + MFA**, and migrate `LocalEnvelopeKMS` to **HashiCorp Vault / HSM**.
