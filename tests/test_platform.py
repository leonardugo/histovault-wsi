"""End-to-end automated tests for HistoVault WSI security, privacy, and image processing."""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

import numpy as np
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Isolate test database, vault, and KMS keys in a temp directory
_TMP_DIR = tempfile.TemporaryDirectory(prefix="histovault_test_")
os.environ["WSI_DATA_DIR"] = _TMP_DIR.name
os.environ["WSI_KMS_DIR"] = str(Path(_TMP_DIR.name) / "kms")
os.environ["WSI_DB_PATH"] = str(Path(_TMP_DIR.name) / "platform.db")
os.environ["WSI_VAULT_DB"] = str(Path(_TMP_DIR.name) / "chu_clinical_zone" / "reidentification_vault.db")

from backend.analysis.registry import run_plugin
from backend.db import get_db
from backend.main import app
from backend.processing.classical import run_processing_pipeline
from backend.security.anonymizer import inspect_wsi_pii
from backend.security.audit import verify_audit_chain
from backend.security.kms import kms
from backend.wsi.reader import LazyWSIReader


@pytest.fixture(scope="module")
def client():
    with TestClient(app) as c:
        yield c


def _login(client: TestClient, username: str, password: str) -> str:
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["access_token"]


def test_health_and_security_headers(client: TestClient):
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.headers.get("X-Content-Type-Options") == "nosniff"
    assert r.headers.get("X-Frame-Options") == "DENY"
    assert r.json()["status"] == "ok"


def test_unauthenticated_rejected(client: TestClient):
    assert client.get("/api/slides").status_code == 401
    assert client.get("/api/vault/reidentification").status_code == 401
    assert client.get("/api/audit").status_code == 401


def test_rbac_zone_isolation(client: TestClient):
    c_tok = _login(client, "clinician", "Clinician!2026")
    r_tok = _login(client, "researcher", "Researcher!2026")
    a_tok = _login(client, "admin", "Admin!2026")

    # Clinician sees clinical + pseudonymized slides
    c_slides = client.get("/api/slides", headers={"Authorization": f"Bearer {c_tok}"}).json()
    assert any(s["zone"] == "clinical" for s in c_slides)
    assert any(s["zone"] == "pseudonymized" for s in c_slides)

    # Researcher sees ONLY pseudonymized slides
    r_slides = client.get("/api/slides", headers={"Authorization": f"Bearer {r_tok}"}).json()
    assert len(r_slides) >= 1
    assert all(s["zone"] == "pseudonymized" for s in r_slides)

    # Researcher denied access to clinical slide, label/macro, and re-ID vault
    cln_id = next(s["slide_id"] for s in c_slides if s["zone"] == "clinical")
    assert client.get(f"/api/slides/{cln_id}", headers={"Authorization": f"Bearer {r_tok}"}).status_code == 403
    assert client.get(f"/api/slides/{cln_id}/associated/label.jpg", headers={"Authorization": f"Bearer {r_tok}"}).status_code == 403
    assert client.get("/api/vault/reidentification", headers={"Authorization": f"Bearer {r_tok}"}).status_code == 403

    # Admin denied re-ID vault & label/macro (least privilege)
    assert client.get("/api/vault/reidentification", headers={"Authorization": f"Bearer {a_tok}"}).status_code == 403
    assert client.get(f"/api/slides/{cln_id}/associated/label.jpg", headers={"Authorization": f"Bearer {a_tok}"}).status_code == 403

    # Researcher & clinician denied admin audit log
    assert client.get("/api/audit", headers={"Authorization": f"Bearer {r_tok}"}).status_code == 403
    assert client.get("/api/audit", headers={"Authorization": f"Bearer {a_tok}"}).status_code == 200


def test_anonymization_strips_pii_and_label_macro(client: TestClient):
    c_tok = _login(client, "clinician", "Clinician!2026")
    c_slides = client.get("/api/slides", headers={"Authorization": f"Bearer {c_tok}"}).json()
    pending = next(s for s in c_slides if s["slide_id"] == "CLN-KI67-003")
    assert pending["has_label"] is True
    assert pending["has_macro"] is True

    r = client.post(f"/api/slides/{pending['slide_id']}/anonymize", headers={"Authorization": f"Bearer {c_tok}"})
    assert r.status_code == 200, r.text
    payload = r.json()
    assert payload["audit_before"]["pii_detected"] is True
    assert payload["audit_after"]["pii_detected"] is False
    assert payload["new_slide"]["has_label"] is False
    assert payload["new_slide"]["has_macro"] is False
    assert len(payload["removed_ifds"]) == 2
    assert payload["new_slide"]["zone"] == "pseudonymized"

    # Double-check actual TIFF file on disk has zero PII tags and zero associated IFDs
    recheck = inspect_wsi_pii(Path(payload["new_slide"]["file_path"]))
    assert recheck["pii_detected"] is False

    # Re-identification vault contains encrypted mapping accessible to clinician
    vault = client.get("/api/vault/reidentification", headers={"Authorization": f"Bearer {c_tok}"}).json()
    assert any(v["pseudonym_key"] == payload["pseudonym_key"] for v in vault)


def test_kms_envelope_encryption_and_rotation():
    sample = b"HISTOVAULT-CONFIDENTIAL-WSI-METADATA-TEST"
    key_id_1, env = kms.encrypt_bytes(sample, aad=b"unit-test")
    assert kms.decrypt_bytes(env, aad=b"unit-test") == sample
    key_id_2 = kms.rotate_master_key()
    assert key_id_2 != key_id_1
    # Previously encrypted data remains decryptable after rotation
    assert kms.decrypt_bytes(env, aad=b"unit-test") == sample

    # Chunked file encryption roundtrip
    with tempfile.TemporaryDirectory() as td:
        src = Path(td) / "test.bin"
        dst = Path(td) / "out.bin"
        data = os.urandom(6 * 1024 * 1024 + 123)  # > 1 chunk (4 MB)
        src.write_bytes(data)
        enc_path, _kid = kms.encrypt_file_to_vault(src, "unit_test_blob")
        info = kms.decrypt_file_from_vault(enc_path, dst)
        assert info["chunks_verified"] == 2
        assert dst.read_bytes() == data
        enc_path.unlink(missing_ok=True)


def test_lazy_tile_reading_and_annotations_and_analysis(client: TestClient):
    r_tok = _login(client, "researcher", "Researcher!2026")
    slides = client.get("/api/slides", headers={"Authorization": f"Bearer {r_tok}"}).json()
    slide = slides[0]
    sid = slide["slide_id"]

    # Fetch lazy JPEG tile
    tile_r = client.get(f"/api/slides/{sid}/tile/0/4/4.jpg", headers={"Authorization": f"Bearer {r_tok}"})
    assert tile_r.status_code == 200
    assert tile_r.headers["content-type"] == "image/jpeg"
    assert len(tile_r.content) > 500

    # Create & export GeoJSON annotation
    ann = client.post(
        f"/api/slides/{sid}/annotations",
        headers={"Authorization": f"Bearer {r_tok}"},
        json={
            "name": "Test ROI",
            "classification": "Tumor",
            "geometry_type": "rectangle",
            "coordinates": {"x": 1000, "y": 1000, "width": 512, "height": 512},
        },
    )
    assert ann.status_code == 200
    assert ann.json()["area_um2"] > 0

    geo = client.get(f"/api/slides/{sid}/annotations/export/geojson", headers={"Authorization": f"Bearer {r_tok}"})
    assert geo.status_code == 200
    assert geo.json()["type"] == "FeatureCollection"
    assert len(geo.json()["features"]) == 1

    # Classical processing endpoints
    for op, params in [
        ("normalize", {"method": "reinhard"}),
        ("normalize", {"method": "macenko"}),
        ("stain_deconvolution", {"stain": "H&E", "channel": 0}),
        ("filter", {"method": "clahe"}),
        ("threshold", {"method": "otsu", "morph": "open"}),
    ]:
        pr = client.post(
            f"/api/slides/{sid}/process",
            headers={"Authorization": f"Bearer {r_tok}"},
            json={"roi": {"x": 1024, "y": 1024, "width": 512, "height": 512, "level": 0}, "operation": op, "params": params},
        )
        assert pr.status_code == 200, f"{op}/{params}: {pr.text}"
        assert len(pr.json()["processed_jpeg_b64"]) > 200

    # Quantitative analysis plugins (including optional StarDist/Cellpose DL adapter)
    for plugin in ["tissue_area", "nuclei_count", "dl_nuclei_adapter", "stain_fraction", "wall_thickness", "fibre_orientation"]:
        ar = client.post(
            f"/api/slides/{sid}/analyze",
            headers={"Authorization": f"Bearer {r_tok}"},
            json={"roi": {"x": 1024, "y": 1024, "width": 512, "height": 512, "level": 0}, "plugin_name": plugin, "params": {}},
        )
        assert ar.status_code == 200, f"{plugin}: {ar.text}"
        assert ar.json()["metrics"]

    # Cross-slide cohort batch analysis
    br = client.post(
        "/api/analysis/batch",
        headers={"Authorization": f"Bearer {r_tok}"},
        json={"slide_ids": [sid, "CLN-BRST-001"], "plugins": ["tissue_area", "dl_nuclei_adapter"], "level": 1, "roi_size": 512},
    )
    assert br.status_code == 200, br.text
    assert br.json()["completed_jobs"] == 2
    assert any(sk["reason"] == "forbidden_clinical_zone" for sk in br.json()["skipped"])

    # CSV export
    csv_r = client.get("/api/analysis/jobs/export/csv", headers={"Authorization": f"Bearer {r_tok}"})
    assert csv_r.status_code == 200
    assert "job_id" in csv_r.text


def test_audit_chain_integrity_and_tamper_detection(client: TestClient):
    a_tok = _login(client, "admin", "Admin!2026")
    ver = client.get("/api/audit/verify", headers={"Authorization": f"Bearer {a_tok}"}).json()
    assert ver["valid"] is True
    assert ver["checked_entries"] >= 5

    # Simulate tampering with an entry in SQLite and confirm detection
    with get_db() as conn:
        row = conn.execute("SELECT seq, action FROM audit_log ORDER BY seq ASC LIMIT 1").fetchone()
        conn.execute("UPDATE audit_log SET action = 'FORGED_ACTION' WHERE seq = ?", (row["seq"],))
    tampered = verify_audit_chain()
    assert tampered["valid"] is False
    assert tampered["broken_at_seq"] == row["seq"]
    # Restore so remaining assertions stay clean
    with get_db() as conn:
        conn.execute("UPDATE audit_log SET action = ? WHERE seq = ?", (row["action"], row["seq"]))
    assert verify_audit_chain()["valid"] is True
