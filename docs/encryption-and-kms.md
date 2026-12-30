# Encryption & Key Management Strategy

## 1. Encryption at Rest (`backend/security/kms.py`)
- **Algorithm**: **AES-256-GCM** (Authenticated Encryption with Associated Data — provides both confidentiality and integrity against tampering).
- **Envelope Encryption Hierarchy**:
  - Every stored WSI blob (`data/encrypted_blobs/<slide_id>.wsi.enc`), backup archive, and hospital vault record gets its **own unique random 256-bit Data Encryption Key (DEK)**.
  - Each DEK is wrapped (encrypted) by the active **256-bit Key Encryption Key (KEK)** using AES-256-GCM with the object ID as AAD.
- **Streaming Chunked Format** (never loads multi-GB WSIs into RAM):
  - `MAGIC (8B: WSIENV01) | header_len (4B) | header_json | [chunk_len (4B) | AES-GCM ciphertext]...`
  - 4 MB chunks with nonce = `8-byte random base || 4-byte chunk counter`, AAD = `<object_name>:<chunk_idx>` to prevent chunk reordering or truncation attacks.
- **Key Rotation**:
  - Admins can trigger `POST /api/kms/rotate` to generate a new active KEK version (`kek-YYYYMMDDHHMMSS-<hex>`).
  - Older wrapped DEKs remain decryptable using the retained retired KEK ring until background re-wrapping finishes.

## 2. Key Custody & Separation Justification
| Component | Prototype Location | Production HDS Target |
| --- | --- | --- |
| Master KEK | `data/kms_isolated/master_kek_ring.json` (`0600`) or `WSI_MASTER_KEK_B64` env var | FIPS 140-3 HSM or HashiCorp Vault (Transit Engine) with split-knowledge unseal |
| JWT Signing Secret | `data/kms_isolated/jwt_signing.key` (`0600`) or `WSI_JWT_SECRET` env var | Vault KV v2 / RS256 asymmetric key pair rotated every 90 days |
| Encrypted Blobs | `data/encrypted_blobs/` (`0700`) | HDS-certified S3-compatible object storage (MinIO/Ceph) with SSE-KMS |
| TLS Private Key | `data/tls/server.key` (`0600`) | Automated ACME / CHU internal PKI certificate with short lifetime |

**Why keys are separated from ciphertext:** Storing the KEK on a distinct mount/service (`kms_isolated` / separate Docker volume `wsi_kms`) ensures that a stolen disk snapshot or S3 bucket dump containing encrypted WSIs cannot be decrypted without separate access to the KMS/HSM.

## 3. Encryption in Transit
- **Web GUI ↔ API**: TLS 1.2+ / **TLS 1.3** enforced by `nginx.conf` (AEAD ciphers only: `AES-256-GCM`, `ChaCha20-Poly1305`, HSTS, `session_tickets off`) or direct HTTPS via `scripts/start_tls.sh`.
- **CHU ↔ CCuB / MesoBFC Batch Link**: Dedicated mutual-TLS (mTLS) reverse proxy or **WireGuard / SSH bastion VPN tunnel**; only DPO-approved anonymized slides traverse this link.
