"""Authentication and RBAC (clinician, researcher, admin).

Uses Python stdlib scrypt (memory-hard KDF) for password hashing and RFC-7519
compact HMAC-SHA256 tokens signed by a secret stored in the isolated KMS directory.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, Header, HTTPException, Query, Request

from backend.config import KMS_DIR, TOKEN_TTL_SECONDS, ensure_dirs
from backend.db import get_db

JWT_SECRET_FILE = KMS_DIR / "jwt_signing.key"

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "clinician": {
        "slides:read_clinical",
        "slides:read_pseudonymized",
        "slides:import",
        "slides:anonymize",
        "slides:view_label_macro",
        "vault:read_reidentification",
        "annotations:read",
        "annotations:write",
        "processing:run",
        "analysis:run",
        "analysis:export",
    },
    "researcher": {
        "slides:read_pseudonymized",
        "slides:import_pseudonymized",
        "annotations:read",
        "annotations:write",
        "processing:run",
        "analysis:run",
        "analysis:export",
    },
    "admin": {
        "slides:read_pseudonymized",
        "slides:metadata_summary",
        "users:manage",
        "audit:read",
        "audit:verify",
        "kms:manage",
        "security:read",
        "analysis:export",
    },
}


def _get_jwt_secret() -> bytes:
    env_secret = os.environ.get("WSI_JWT_SECRET")
    if env_secret:
        return env_secret.encode("utf-8")
    ensure_dirs()
    if not JWT_SECRET_FILE.exists():
        secret = secrets.token_bytes(32)
        JWT_SECRET_FILE.write_bytes(secret)
        try:
            os.chmod(JWT_SECRET_FILE, 0o600)
        except OSError:
            pass
        return secret
    return JWT_SECRET_FILE.read_bytes()


def hash_password(password: str, salt_hex: str | None = None) -> tuple[str, str]:
    salt = bytes.fromhex(salt_hex) if salt_hex else secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=2**14, r=8, p=1, dklen=32)
    return salt.hex(), dk.hex()


def verify_password(password: str, salt_hex: str, expected_hash_hex: str) -> bool:
    _, computed = hash_password(password, salt_hex)
    return hmac.compare_digest(computed, expected_hash_hex)


def _b64u_encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _b64u_decode(text: str) -> bytes:
    padding = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + padding)


def create_access_token(username: str, role: str, full_name: str) -> tuple[str, int]:
    now = int(time.time())
    exp = now + TOKEN_TTL_SECONDS
    header = {"alg": "HS256", "typ": "JWT"}
    payload = {
        "sub": username,
        "role": role,
        "name": full_name,
        "iat": now,
        "exp": exp,
        "jti": secrets.token_hex(12),
    }
    h_b64 = _b64u_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    p_b64 = _b64u_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    sig = hmac.new(_get_jwt_secret(), signing_input, hashlib.sha256).digest()
    return f"{h_b64}.{p_b64}.{_b64u_encode(sig)}", exp


def decode_access_token(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise HTTPException(status_code=401, detail="Malformed authentication token")
    h_b64, p_b64, s_b64 = parts
    signing_input = f"{h_b64}.{p_b64}".encode("ascii")
    expected_sig = hmac.new(_get_jwt_secret(), signing_input, hashlib.sha256).digest()
    try:
        actual_sig = _b64u_decode(s_b64)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid token encoding") from exc
    if not hmac.compare_digest(expected_sig, actual_sig):
        raise HTTPException(status_code=401, detail="Invalid token signature")
    try:
        payload = json.loads(_b64u_decode(p_b64).decode("utf-8"))
    except Exception as exc:
        raise HTTPException(status_code=401, detail="Invalid token payload") from exc
    if payload.get("exp", 0) < int(time.time()):
        raise HTTPException(status_code=401, detail="Authentication token expired")
    return payload


def has_permission(role: str, permission: str) -> bool:
    return permission in ROLE_PERMISSIONS.get(role, set())


def get_current_user(
    request: Request,
    authorization: str | None = Header(default=None),
    token_qs: str | None = Query(default=None, alias="token"),
) -> dict[str, Any]:
    raw_token: str | None = None
    if authorization and authorization.lower().startswith("bearer "):
        raw_token = authorization.split(" ", 1)[1].strip()
    elif token_qs:
        # Used strictly for <img> tile elements inside the viewer viewport
        raw_token = token_qs
    elif request.cookies.get("wsi_session"):
        raw_token = request.cookies.get("wsi_session")

    if not raw_token:
        raise HTTPException(status_code=401, detail="Authentication required")

    payload = decode_access_token(raw_token)
    with get_db() as conn:
        row = conn.execute(
            "SELECT username, full_name, role, active FROM users WHERE username = ?",
            (payload["sub"],),
        ).fetchone()
    if not row or not row["active"]:
        raise HTTPException(status_code=401, detail="User account inactive or not found")

    return {
        "username": row["username"],
        "full_name": row["full_name"],
        "role": row["role"],
        "permissions": sorted(ROLE_PERMISSIONS.get(row["role"], set())),
    }


def require_permission(permission: str):
    def _guard(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
        if not has_permission(user["role"], permission):
            raise HTTPException(
                status_code=403,
                detail=f"Role '{user['role']}' lacks required permission '{permission}'",
            )
        return user

    return _guard


def seed_default_users() -> None:
    """Seed three clearly labeled demo accounts (one per RBAC role)."""
    defaults = [
        ("clinician", "Dr. Claire Martin (CHU Dijon)", "clinician", "Clinician!2026"),
        ("researcher", "Alex Dupont (M2 Health AI)", "researcher", "Researcher!2026"),
        ("admin", "SecOps Admin (HDS Ops)", "admin", "Admin!2026"),
    ]
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        for username, full_name, role, password in defaults:
            existing = conn.execute(
                "SELECT 1 FROM users WHERE username = ?", (username,)
            ).fetchone()
            if not existing:
                salt, pw_hash = hash_password(password)
                conn.execute(
                    """
                    INSERT INTO users (username, full_name, role, password_salt, password_hash, active, created_at)
                    VALUES (?, ?, ?, ?, ?, 1, ?)
                    """,
                    (username, full_name, role, salt, pw_hash, now),
                )
