"""SQLite database initialization for platform state and isolated hospital vault.

Uses two physically separate SQLite files:
1. platform.db: users, slides registry, annotations, analysis jobs, tamper-evident audit log
2. chu_clinical_zone/reidentification_vault.db: case_id <-> pseudonym_key table (NEVER leaves CHU)
"""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from backend.config import DB_PATH, HOSPITAL_VAULT_DB, ensure_dirs


@contextmanager
def get_db() -> Iterator[sqlite3.Connection]:
    ensure_dirs()
    conn = sqlite3.connect(str(DB_PATH), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


@contextmanager
def get_vault_db() -> Iterator[sqlite3.Connection]:
    ensure_dirs()
    conn = sqlite3.connect(str(HOSPITAL_VAULT_DB), timeout=30.0, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db() -> None:
    ensure_dirs()
    with get_db() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL CHECK(role IN ('clinician', 'researcher', 'admin')),
                password_salt TEXT NOT NULL,
                password_hash TEXT NOT NULL,
                active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS slides (
                slide_id TEXT PRIMARY KEY,
                display_name TEXT NOT NULL,
                zone TEXT NOT NULL CHECK(zone IN ('clinical', 'pseudonymized')),
                stain TEXT NOT NULL,
                organ TEXT NOT NULL,
                disease_context TEXT NOT NULL,
                file_path TEXT NOT NULL,
                encrypted_blob_path TEXT,
                kms_key_id TEXT,
                file_size_bytes INTEGER NOT NULL,
                width INTEGER NOT NULL,
                height INTEGER NOT NULL,
                levels INTEGER NOT NULL,
                tile_size INTEGER NOT NULL,
                mpp_x REAL NOT NULL,
                mpp_y REAL NOT NULL,
                has_label INTEGER NOT NULL DEFAULT 0,
                has_macro INTEGER NOT NULL DEFAULT 0,
                pii_status TEXT NOT NULL CHECK(pii_status IN ('identifiable', 'pseudonymized', 'synthetic_public')),
                source_slide_id TEXT,
                pseudonym_key TEXT,
                sha256 TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS annotations (
                id TEXT PRIMARY KEY,
                slide_id TEXT NOT NULL,
                name TEXT NOT NULL,
                classification TEXT NOT NULL,
                geometry_type TEXT NOT NULL CHECK(geometry_type IN ('rectangle', 'ellipse', 'polygon')),
                coordinates_json TEXT NOT NULL,
                area_um2 REAL,
                perimeter_um REAL,
                notes TEXT DEFAULT '',
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(slide_id) REFERENCES slides(slide_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS analysis_jobs (
                job_id TEXT PRIMARY KEY,
                slide_id TEXT NOT NULL,
                annotation_id TEXT,
                plugin_name TEXT NOT NULL,
                parameters_json TEXT NOT NULL,
                roi_json TEXT NOT NULL,
                status TEXT NOT NULL,
                results_json TEXT,
                execution_ms REAL,
                compute_target TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                FOREIGN KEY(slide_id) REFERENCES slides(slide_id) ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS audit_log (
                seq INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                actor TEXT NOT NULL,
                role TEXT NOT NULL,
                action TEXT NOT NULL,
                resource_type TEXT NOT NULL,
                resource_id TEXT,
                outcome TEXT NOT NULL,
                client_ip TEXT,
                details_json TEXT NOT NULL,
                prev_hash TEXT NOT NULL,
                entry_hash TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS kms_registry (
                key_id TEXT PRIMARY KEY,
                algorithm TEXT NOT NULL,
                status TEXT NOT NULL CHECK(status IN ('active', 'rotated', 'retired')),
                wrapped_by TEXT NOT NULL,
                created_at TEXT NOT NULL,
                rotated_at TEXT
            );
            """
        )

    with get_vault_db() as vconn:
        vconn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reidentification_keys (
                pseudonym_key TEXT PRIMARY KEY,
                original_slide_id TEXT NOT NULL,
                pseudonym_slide_id TEXT NOT NULL,
                original_case_id_enc TEXT NOT NULL,
                original_patient_meta_enc TEXT NOT NULL,
                encryption_key_id TEXT NOT NULL,
                scrubbed_tags_count INTEGER NOT NULL,
                removed_ifds_json TEXT NOT NULL,
                created_by TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            """
        )
