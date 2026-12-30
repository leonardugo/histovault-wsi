"""Envelope encryption KMS using AES-256-GCM.

Architecture:
- Master Key Encryption Key (KEK) resides in isolated storage (KMS_DIR or env var WSI_MASTER_KEK_B64),
  standing in for an HSM / HashiCorp Vault / cloud KMS in production HDS deployments.
- Every encrypted object (WSI blob, patient re-identification row, backup archive) uses a unique
  256-bit Data Encryption Key (DEK) wrapped by the active KEK with AES-256-GCM.
- Rotating the KEK creates a new active key version while keeping older wrapped KEKs readable
  until re-wrapping completes.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from backend.config import ENCRYPTED_VAULT_DIR, KMS_DIR, ensure_dirs
from backend.db import get_db

KEYSTORE_FILE = KMS_DIR / "master_kek_ring.json"
ENVELOPE_MAGIC = b"WSIENV01"


class LocalEnvelopeKMS:
    def __init__(self) -> None:
        ensure_dirs()

    def _load_ring(self) -> dict[str, Any]:
        env_kek = os.environ.get("WSI_MASTER_KEK_B64")
        if KEYSTORE_FILE.exists():
            data = json.loads(KEYSTORE_FILE.read_text(encoding="utf-8"))
        else:
            data = {"active_key_id": None, "keys": {}}
        if env_kek:
            key_id = "kek-env-primary"
            data["keys"][key_id] = env_kek
            data["active_key_id"] = key_id
        return data

    def _save_ring(self, data: dict[str, Any]) -> None:
        # Never persist an externally injected env secret to disk
        to_write = {
            "active_key_id": data["active_key_id"],
            "keys": {k: v for k, v in data["keys"].items() if k != "kek-env-primary"},
        }
        if not to_write["keys"] and "kek-env-primary" in data["keys"]:
            return
        KEYSTORE_FILE.write_text(json.dumps(to_write, indent=2), encoding="utf-8")
        try:
            os.chmod(KEYSTORE_FILE, 0o600)
        except OSError:
            pass

    def _ensure_active_key(self) -> str:
        ring = self._load_ring()
        if ring.get("active_key_id") and ring["active_key_id"] in ring["keys"]:
            key_id = ring["active_key_id"]
            self._sync_registry(key_id, "active")
            return key_id
        return self.rotate_master_key()

    def _sync_registry(self, key_id: str, status: str) -> None:
        now = datetime.now(timezone.utc).isoformat()
        with get_db() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kms_registry (
                    key_id TEXT PRIMARY KEY,
                    algorithm TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active', 'rotated', 'retired')),
                    wrapped_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    rotated_at TEXT
                )
                """
            )
            row = conn.execute("SELECT key_id FROM kms_registry WHERE key_id = ?", (key_id,)).fetchone()
            if not row:
                conn.execute(
                    """
                    INSERT INTO kms_registry (key_id, algorithm, status, wrapped_by, created_at)
                    VALUES (?, 'AES-256-GCM', ?, 'HSM-SIMULATED-LOCAL-KEK', ?)
                    """,
                    (key_id, status, now),
                )

    def rotate_master_key(self) -> str:
        ring = self._load_ring()
        now = datetime.now(timezone.utc).isoformat()
        old_active = ring.get("active_key_id")
        new_id = f"kek-{datetime.now(timezone.utc).strftime('%Y%m%d%H%M%S')}-{secrets.token_hex(3)}"
        ring["keys"][new_id] = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
        ring["active_key_id"] = new_id
        self._save_ring(ring)
        with get_db() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS kms_registry (
                    key_id TEXT PRIMARY KEY,
                    algorithm TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('active', 'rotated', 'retired')),
                    wrapped_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    rotated_at TEXT
                )
                """
            )
            if old_active:
                conn.execute(
                    "UPDATE kms_registry SET status = 'rotated', rotated_at = ? WHERE key_id = ?",
                    (now, old_active),
                )
            conn.execute(
                """
                INSERT OR REPLACE INTO kms_registry (key_id, algorithm, status, wrapped_by, created_at)
                VALUES (?, 'AES-256-GCM', 'active', 'HSM-SIMULATED-LOCAL-KEK', ?)
                """,
                (new_id, now),
            )
        return new_id

    def get_active_key_id(self) -> str:
        return self._ensure_active_key()

    def _get_kek(self, key_id: str) -> bytes:
        ring = self._load_ring()
        if key_id not in ring["keys"]:
            raise KeyError(f"KEK '{key_id}' not found in keystore")
        return base64.b64decode(ring["keys"][key_id])

    def list_keys(self) -> list[dict[str, Any]]:
        self._ensure_active_key()
        with get_db() as conn:
            rows = conn.execute(
                "SELECT key_id, algorithm, status, wrapped_by, created_at, rotated_at FROM kms_registry ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]

    def encrypt_bytes(self, plaintext: bytes, aad: bytes = b"") -> tuple[str, str]:
        """Return (key_id, base64-encoded JSON envelope) encrypted with AES-256-GCM."""
        key_id = self.get_active_key_id()
        kek = self._get_kek(key_id)
        dek = secrets.token_bytes(32)
        dek_nonce = secrets.token_bytes(12)
        data_nonce = secrets.token_bytes(12)

        wrapped_dek = AESGCM(kek).encrypt(dek_nonce, dek, key_id.encode("utf-8"))
        ciphertext = AESGCM(dek).encrypt(data_nonce, plaintext, aad or key_id.encode("utf-8"))

        envelope = {
            "v": 1,
            "alg": "AES-256-GCM-ENVELOPE",
            "key_id": key_id,
            "dek_nonce": base64.b64encode(dek_nonce).decode("ascii"),
            "wrapped_dek": base64.b64encode(wrapped_dek).decode("ascii"),
            "data_nonce": base64.b64encode(data_nonce).decode("ascii"),
            "ct": base64.b64encode(ciphertext).decode("ascii"),
        }
        return key_id, base64.b64encode(json.dumps(envelope, separators=(",", ":")).encode("utf-8")).decode("ascii")

    def decrypt_bytes(self, envelope_b64: str, aad: bytes = b"") -> bytes:
        envelope = json.loads(base64.b64decode(envelope_b64).decode("utf-8"))
        key_id = envelope["key_id"]
        kek = self._get_kek(key_id)
        dek = AESGCM(kek).decrypt(
            base64.b64decode(envelope["dek_nonce"]),
            base64.b64decode(envelope["wrapped_dek"]),
            key_id.encode("utf-8"),
        )
        return AESGCM(dek).decrypt(
            base64.b64decode(envelope["data_nonce"]),
            base64.b64decode(envelope["ct"]),
            aad or key_id.encode("utf-8"),
        )

    def encrypt_file_to_vault(self, src_path: Path, object_name: str, chunk_size: int = 4 * 1024 * 1024) -> tuple[Path, str]:
        """Stream-encrypt a large WSI file in 4 MB AES-256-GCM chunks using an envelope-wrapped DEK.

        Never loads the full WSI into memory!
        Format: MAGIC(8) | header_len(4) | header_json | [chunk_len(4) | ciphertext]...
        """
        ensure_dirs()
        key_id = self.get_active_key_id()
        kek = self._get_kek(key_id)
        dek = secrets.token_bytes(32)
        dek_nonce = secrets.token_bytes(12)
        base_nonce = secrets.token_bytes(8)  # Combined with 4-byte chunk counter => 12-byte GCM nonce
        wrapped_dek = AESGCM(kek).encrypt(dek_nonce, dek, object_name.encode("utf-8"))

        header = json.dumps(
            {
                "v": 1,
                "alg": "AES-256-GCM-CHUNKED-ENVELOPE",
                "key_id": key_id,
                "object_name": object_name,
                "dek_nonce": base64.b64encode(dek_nonce).decode("ascii"),
                "wrapped_dek": base64.b64encode(wrapped_dek).decode("ascii"),
                "base_nonce": base64.b64encode(base_nonce).decode("ascii"),
                "chunk_size": chunk_size,
            },
            separators=(",", ":"),
        ).encode("utf-8")

        dst_path = ENCRYPTED_VAULT_DIR / f"{object_name}.wsi.enc"
        aes = AESGCM(dek)
        with src_path.open("rb") as fin, dst_path.open("wb") as fout:
            fout.write(ENVELOPE_MAGIC)
            fout.write(len(header).to_bytes(4, "big"))
            fout.write(header)
            chunk_idx = 0
            while True:
                chunk = fin.read(chunk_size)
                if not chunk:
                    break
                nonce = base_nonce + chunk_idx.to_bytes(4, "big")
                aad = f"{object_name}:{chunk_idx}".encode("utf-8")
                ct = aes.encrypt(nonce, chunk, aad)
                fout.write(len(ct).to_bytes(4, "big"))
                fout.write(ct)
                chunk_idx += 1
        try:
            os.chmod(dst_path, 0o600)
        except OSError:
            pass
        return dst_path, key_id

    def decrypt_file_from_vault(self, enc_path: Path, dst_path: Path) -> dict[str, Any]:
        """Stream-decrypt a chunked AES-256-GCM encrypted WSI blob verifying every chunk's tag."""
        with enc_path.open("rb") as fin:
            magic = fin.read(8)
            if magic != ENVELOPE_MAGIC:
                raise ValueError("Invalid encrypted WSI envelope magic header")
            header_len = int.from_bytes(fin.read(4), "big")
            header = json.loads(fin.read(header_len).decode("utf-8"))
            kek = self._get_kek(header["key_id"])
            dek = AESGCM(kek).decrypt(
                base64.b64decode(header["dek_nonce"]),
                base64.b64decode(header["wrapped_dek"]),
                header["object_name"].encode("utf-8"),
            )
            base_nonce = base64.b64decode(header["base_nonce"])
            aes = AESGCM(dek)
            chunk_idx = 0
            with dst_path.open("wb") as fout:
                while True:
                    len_bytes = fin.read(4)
                    if not len_bytes:
                        break
                    ct_len = int.from_bytes(len_bytes, "big")
                    ct = fin.read(ct_len)
                    nonce = base_nonce + chunk_idx.to_bytes(4, "big")
                    aad = f"{header['object_name']}:{chunk_idx}".encode("utf-8")
                    fout.write(aes.decrypt(nonce, ct, aad))
                    chunk_idx += 1
        return {"key_id": header["key_id"], "chunks_verified": chunk_idx}


kms = LocalEnvelopeKMS()
