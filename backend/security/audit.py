"""Tamper-evident append-only audit log with SHA-256 hash chaining."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from backend.db import get_db

GENESIS_HASH = "0" * 64


def _compute_entry_hash(
    seq_hint: str,
    timestamp: str,
    actor: str,
    role: str,
    action: str,
    resource_type: str,
    resource_id: str | None,
    outcome: str,
    client_ip: str | None,
    details_json: str,
    prev_hash: str,
) -> str:
    payload = json.dumps(
        {
            "seq_hint": seq_hint,
            "timestamp": timestamp,
            "actor": actor,
            "role": role,
            "action": action,
            "resource_type": resource_type,
            "resource_id": resource_id or "",
            "outcome": outcome,
            "client_ip": client_ip or "",
            "details": details_json,
            "prev_hash": prev_hash,
        },
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def record_audit_event(
    *,
    actor: str,
    role: str,
    action: str,
    resource_type: str,
    resource_id: str | None = None,
    outcome: str = "ALLOW",
    client_ip: str | None = None,
    details: dict[str, Any] | None = None,
) -> dict[str, Any]:
    timestamp = datetime.now(timezone.utc).isoformat()
    details_json = json.dumps(details or {}, sort_keys=True, separators=(",", ":"))
    with get_db() as conn:
        last = conn.execute(
            "SELECT seq, entry_hash FROM audit_log ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_hash = last["entry_hash"] if last else GENESIS_HASH
        next_seq = (last["seq"] + 1) if last else 1
        entry_hash = _compute_entry_hash(
            str(next_seq),
            timestamp,
            actor,
            role,
            action,
            resource_type,
            resource_id,
            outcome,
            client_ip,
            details_json,
            prev_hash,
        )
        conn.execute(
            """
            INSERT INTO audit_log
                (timestamp, actor, role, action, resource_type, resource_id, outcome, client_ip, details_json, prev_hash, entry_hash)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                timestamp,
                actor,
                role,
                action,
                resource_type,
                resource_id,
                outcome,
                client_ip,
                details_json,
                prev_hash,
                entry_hash,
            ),
        )
    return {"seq": next_seq, "timestamp": timestamp, "entry_hash": entry_hash}


def list_audit_events(
    limit: int = 100,
    action: str | None = None,
    actor: str | None = None,
    outcome: str | None = None,
) -> list[dict[str, Any]]:
    action_pattern = f"%{action}%" if action else None
    safe_limit = min(max(limit, 1), 500)
    with get_db() as conn:
        rows = conn.execute(
            """
            SELECT * FROM audit_log
            WHERE (? IS NULL OR action LIKE ?)
              AND (? IS NULL OR actor = ?)
              AND (? IS NULL OR outcome = ?)
            ORDER BY seq DESC
            LIMIT ?
            """,
            (action_pattern, action_pattern, actor, actor, outcome, outcome, safe_limit),
        ).fetchall()
    return [
        {
            "seq": r["seq"],
            "timestamp": r["timestamp"],
            "actor": r["actor"],
            "role": r["role"],
            "action": r["action"],
            "resource_type": r["resource_type"],
            "resource_id": r["resource_id"],
            "outcome": r["outcome"],
            "client_ip": r["client_ip"],
            "details": json.loads(r["details_json"]),
            "prev_hash": r["prev_hash"],
            "entry_hash": r["entry_hash"],
        }
        for r in rows
    ]


def verify_audit_chain() -> dict[str, Any]:
    """Recompute the entire SHA-256 chain to detect tampering or row deletion."""
    with get_db() as conn:
        rows = conn.execute("SELECT * FROM audit_log ORDER BY seq ASC").fetchall()
    expected_prev = GENESIS_HASH
    checked = 0
    for idx, r in enumerate(rows, start=1):
        recomputed = _compute_entry_hash(
            str(r["seq"]),
            r["timestamp"],
            r["actor"],
            r["role"],
            r["action"],
            r["resource_type"],
            r["resource_id"],
            r["outcome"],
            r["client_ip"],
            r["details_json"],
            r["prev_hash"],
        )
        if r["prev_hash"] != expected_prev:
            return {
                "valid": False,
                "checked_entries": checked,
                "broken_at_seq": r["seq"],
                "reason": "Chain discontinuity: prev_hash mismatch",
            }
        if r["entry_hash"] != recomputed:
            return {
                "valid": False,
                "checked_entries": checked,
                "broken_at_seq": r["seq"],
                "reason": "Entry content tampered: entry_hash mismatch",
            }
        expected_prev = r["entry_hash"]
        checked = idx
    return {
        "valid": True,
        "checked_entries": checked,
        "head_hash": expected_prev,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }
