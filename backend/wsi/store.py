"""WSI registry and startup seeding (synthetic demo slides + encrypted vault copies)."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.config import CLINICAL_DIR, PSEUDONYM_DIR, ensure_dirs
from backend.db import get_db
from backend.security.anonymizer import anonymize_wsi, sha256_file
from backend.security.kms import kms
from backend.wsi.reader import READER_POOL
from backend.wsi.synthetic import generate_pyramidal_wsi


def register_slide(
    *,
    slide_id: str,
    display_name: str,
    zone: str,
    stain: str,
    organ: str,
    disease_context: str,
    file_path: Path,
    pii_status: str,
    mpp_x: float = 0.25,
    mpp_y: float = 0.25,
    source_slide_id: str | None = None,
    pseudonym_key: str | None = None,
    created_by: str = "system",
    encrypt_copy: bool = True,
) -> dict[str, Any]:
    reader = READER_POOL.get(file_path)
    enc_path_str: str | None = None
    kms_key_id: str | None = None
    if encrypt_copy:
        enc_path, kms_key_id = kms.encrypt_file_to_vault(file_path, slide_id)
        enc_path_str = str(enc_path)

    file_sha = sha256_file(file_path)
    now = datetime.now(timezone.utc).isoformat()
    meta = {
        "backend": reader.backend,
        "levels_info": reader.levels_info,
        "tags_summary": reader.read_tags_summary(),
    }

    with get_db() as conn:
        conn.execute(
            """
            INSERT OR REPLACE INTO slides (
                slide_id, display_name, zone, stain, organ, disease_context,
                file_path, encrypted_blob_path, kms_key_id, file_size_bytes,
                width, height, levels, tile_size, mpp_x, mpp_y,
                has_label, has_macro, pii_status, source_slide_id, pseudonym_key,
                sha256, metadata_json, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                slide_id,
                display_name,
                zone,
                stain,
                organ,
                disease_context,
                str(file_path),
                enc_path_str,
                kms_key_id,
                file_path.stat().st_size,
                reader.width,
                reader.height,
                reader.level_count,
                reader.tile_size,
                mpp_x,
                mpp_y,
                1 if reader.has_label else 0,
                1 if reader.has_macro else 0,
                pii_status,
                source_slide_id,
                pseudonym_key,
                file_sha,
                json.dumps(meta),
                created_by,
                now,
            ),
        )
    return get_slide(slide_id)  # type: ignore[return-value]


def get_slide(slide_id: str) -> dict[str, Any] | None:
    with get_db() as conn:
        row = conn.execute("SELECT * FROM slides WHERE slide_id = ?", (slide_id,)).fetchone()
    if not row:
        return None
    d = dict(row)
    d["has_label"] = bool(d["has_label"])
    d["has_macro"] = bool(d["has_macro"])
    d["metadata"] = json.loads(d.pop("metadata_json"))
    return d


def list_slides_for_role(role: str) -> list[dict[str, Any]]:
    with get_db() as conn:
        if role == "clinician":
            rows = conn.execute("SELECT * FROM slides ORDER BY zone ASC, created_at DESC").fetchall()
        else:
            # Researchers and admins see ONLY pseudonymized/synthetic_public slides in the research zone
            rows = conn.execute(
                "SELECT * FROM slides WHERE zone = 'pseudonymized' ORDER BY created_at DESC"
            ).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["has_label"] = bool(d["has_label"])
        d["has_macro"] = bool(d["has_macro"])
        d["metadata"] = json.loads(d.pop("metadata_json"))
        if role != "clinician":
            d["metadata"].pop("tags_summary", None)
        out.append(d)
    return out


def seed_demo_slides() -> None:
    """Create 3 realistic synthetic pyramidal WSIs (4096x4096) if the database is empty."""
    ensure_dirs()
    with get_db() as conn:
        count = conn.execute("SELECT COUNT(*) FROM slides").fetchone()[0]
    if count > 0:
        return

    specs = [
        {
            "slide_id": "CLN-BRST-001",
            "display_name": "Breast IDC Biopsy (H&E) — Clinical Demo",
            "kind": "he_breast",
            "stain": "H&E",
            "organ": "Breast",
            "disease_context": "Invasive Ductal Carcinoma",
            "fake_patient": "SYNTH_MARTIN_Sophie",
            "fake_case_id": "CHU-2026-BR-00412",
            "fake_dob": "1968-11-04",
            "seed": 101,
            "also_anonymize": True,
        },
        {
            "slide_id": "CLN-AORTA-002",
            "display_name": "Ascending Aorta Wall (Masson Trichrome) — Clinical Demo",
            "kind": "masson_aorta",
            "stain": "Masson Trichrome",
            "organ": "Aorta",
            "disease_context": "Thoracic Aortic Aneurysm",
            "fake_patient": "SYNTH_BERNARD_Luc",
            "fake_case_id": "CHU-2026-AO-00819",
            "fake_dob": "1959-03-22",
            "seed": 202,
            "also_anonymize": True,
        },
        {
            "slide_id": "CLN-KI67-003",
            "display_name": "Breast Ki-67 IHC (H-DAB) — Clinical Demo",
            "kind": "hdab_ihc",
            "stain": "H-DAB (Ki-67)",
            "organ": "Breast",
            "disease_context": "Proliferation Index",
            "fake_patient": "SYNTH_LEFEBVRE_Emma",
            "fake_case_id": "CHU-2026-IH-01204",
            "fake_dob": "1981-08-15",
            "seed": 303,
            "also_anonymize": False,  # Left pending so clinician can click "Anonymize" live in demo!
        },
    ]

    for spec in specs:
        out_path = CLINICAL_DIR / f"{spec['slide_id']}.tif"
        generate_pyramidal_wsi(
            out_path=out_path,
            kind=spec["kind"],
            width=4096,
            height=4096,
            include_pii_and_associated=True,
            fake_patient=spec["fake_patient"],
            fake_case_id=spec["fake_case_id"],
            fake_dob=spec["fake_dob"],
            seed=spec["seed"],
        )
        register_slide(
            slide_id=spec["slide_id"],
            display_name=spec["display_name"],
            zone="clinical",
            stain=spec["stain"],
            organ=spec["organ"],
            disease_context=spec["disease_context"],
            file_path=out_path,
            pii_status="identifiable",
            created_by="system-seed",
            encrypt_copy=True,
        )

        if spec["also_anonymize"]:
            res = anonymize_wsi(
                src_path=out_path,
                original_slide_id=spec["slide_id"],
                mpp_x=0.25,
                mpp_y=0.25,
                stain=spec["stain"],
                organ=spec["organ"],
                disease_context=spec["disease_context"],
                actor="system-seed",
            )
            register_slide(
                slide_id=res["pseudonym_slide_id"],
                display_name=f"{spec['organ']} ({spec['stain']}) — {res['pseudonym_key']}",
                zone="pseudonymized",
                stain=spec["stain"],
                organ=spec["organ"],
                disease_context=spec["disease_context"],
                file_path=res["dst_path"],
                pii_status="pseudonymized",
                source_slide_id=spec["slide_id"],
                pseudonym_key=res["pseudonym_key"],
                created_by="system-seed",
                encrypt_copy=True,
            )
