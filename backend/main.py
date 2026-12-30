"""FastAPI server for the Secure Cloud-Enabled WSI Management & Analysis Platform.

M2 Health AI — Project 2 (Université Bourgogne Europe / FORTHEM).
Enforces RBAC, zone separation (clinical vs pseudonymized), AES-256-GCM envelope encryption,
lazy pyramidal tile streaming, classical processing, automatic quantitative plugins,
and tamper-evident SHA-256 hash-chained audit logging.
"""
from __future__ import annotations

import base64
import csv
import io
import json
import math
import secrets
import shutil
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image
from pydantic import BaseModel, Field

from backend import __version__
from backend.analysis.registry import list_plugins, run_plugin
from backend.config import (
    BASE_DIR,
    CLINICAL_DIR,
    DEPLOYMENT_ZONE,
    HDS_CERTIFIED_MODE,
    MAX_ROI_PROCESS_PX,
    MAX_UPLOAD_MB,
    PSEUDONYM_DIR,
    TILE_SIZE,
    ensure_dirs,
)
from backend.db import get_db, init_db
from backend.processing.classical import STAIN_MATRICES, run_processing_pipeline
from backend.security.anonymizer import anonymize_wsi, inspect_wsi_pii, list_reidentification_vault
from backend.security.audit import list_audit_events, record_audit_event, verify_audit_chain
from backend.security.auth import (
    ROLE_PERMISSIONS,
    create_access_token,
    get_current_user,
    has_permission,
    hash_password,
    require_permission,
    seed_default_users,
    verify_password,
)
from backend.security.kms import kms
from backend.wsi.reader import READER_POOL, TILE_CACHE, _HAS_OPENSLIDE
from backend.wsi.store import get_slide, list_slides_for_role, register_slide, seed_demo_slides
from backend.wsi.synthetic import generate_pyramidal_wsi

FRONTEND_DIR = BASE_DIR / "frontend"
BENCHMARK_RESULTS_FILE = BASE_DIR / "benchmarks" / "results.json"


@asynccontextmanager
async def lifespan(_app: FastAPI):
    ensure_dirs()
    init_db()
    seed_default_users()
    kms.get_active_key_id()
    seed_demo_slides()
    yield


app = FastAPI(
    title="HistoVault WSI — Secure Histological Slide Platform",
    version=__version__,
    description="M2 Health AI Project 2: Privacy-by-design multi-resolution WSI viewing, anonymization, processing & analysis.",
    lifespan=lifespan,
)


@app.middleware("http")
async def security_headers_middleware(request: Request, call_next):
    response: Response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "same-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    response.headers["X-WSI-Deployment-Zone"] = DEPLOYMENT_ZONE
    if request.url.path.startswith("/api/") and "/tile/" not in request.url.path and not request.url.path.endswith("/thumbnail.jpg"):
        response.headers["Cache-Control"] = "no-store"
    return response


# ── Pydantic request schemas ──────────────────────────────────────────────────

class LoginRequest(BaseModel):
    username: str = Field(..., min_length=1, max_length=64)
    password: str = Field(..., min_length=1, max_length=128)


class CreateUserRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=48)
    full_name: str = Field(..., min_length=2, max_length=120)
    role: str = Field(..., pattern="^(clinician|researcher|admin)$")
    password: str = Field(..., min_length=8, max_length=128)


class GenerateSyntheticRequest(BaseModel):
    kind: str = Field(default="he_breast", pattern="^(he_breast|masson_aorta|hdab_ihc)$")
    size: int = Field(default=4096, ge=1024, le=8192)
    zone: str = Field(default="clinical", pattern="^(clinical|pseudonymized)$")
    patient_name: str = Field(default="SYNTH_DEMO_Patient", max_length=80)
    case_id: str = Field(default="CHU-2026-NEW-001", max_length=64)


class AnnotationCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    classification: str = Field(default="ROI", max_length=64)
    geometry_type: str = Field(..., pattern="^(rectangle|ellipse|polygon)$")
    coordinates: dict[str, Any]
    notes: str = Field(default="", max_length=500)


class ROIRequest(BaseModel):
    x: int = Field(..., ge=0)
    y: int = Field(..., ge=0)
    width: int = Field(..., ge=16, le=4096)
    height: int = Field(..., ge=16, le=4096)
    level: int = Field(default=0, ge=0, le=10)


class ProcessRequest(BaseModel):
    roi: ROIRequest
    operation: str = Field(..., pattern="^(normalize|stain_deconvolution|filter|threshold|pipeline|identity)$")
    params: dict[str, Any] = Field(default_factory=dict)


class AnalyzeRequest(BaseModel):
    roi: ROIRequest
    plugin_name: str
    params: dict[str, Any] = Field(default_factory=dict)
    annotation_id: str | None = None


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _check_slide_access(slide: dict[str, Any], user: dict[str, Any], request: Request) -> None:
    if slide["zone"] == "clinical" and not has_permission(user["role"], "slides:read_clinical"):
        record_audit_event(
            actor=user["username"],
            role=user["role"],
            action="SLIDE_ACCESS_DENIED",
            resource_type="slide",
            resource_id=slide["slide_id"],
            outcome="DENY",
            client_ip=_client_ip(request),
            details={"reason": "clinical_zone_restricted"},
        )
        raise HTTPException(
            status_code=403,
            detail="Clinical-zone WSI contains identifiable data/label; accessible only to clinicians.",
        )


def _compute_roi_region(reader, roi: ROIRequest, mpp_x: float, mpp_y: float) -> tuple[np.ndarray, float, float, int]:
    """Read bounded ROI lazily; downsample if larger than MAX_ROI_PROCESS_PX."""
    lvl = max(0, min(roi.level, reader.level_count - 1))
    info = reader.levels_info[lvl]
    x0 = max(0, min(roi.x, max(info["width"] - 16, 0)))
    y0 = max(0, min(roi.y, max(info["height"] - 16, 0)))
    w = max(16, min(roi.width, info["width"] - x0))
    h = max(16, min(roi.height, info["height"] - y0))
    arr = reader.read_region_rgb(x0, y0, w, h, level=lvl)

    ds = info["downsample"]
    eff_mpp_x = mpp_x * ds
    eff_mpp_y = mpp_y * ds
    if max(w, h) > MAX_ROI_PROCESS_PX:
        scale = MAX_ROI_PROCESS_PX / max(w, h)
        new_w, new_h = max(16, int(w * scale)), max(16, int(h * scale))
        arr = np.asarray(Image.fromarray(arr).resize((new_w, new_h), Image.Resampling.BILINEAR))
        eff_mpp_x /= scale
        eff_mpp_y /= scale
    return arr, eff_mpp_x, eff_mpp_y, lvl


# ── Health & Public Meta ──────────────────────────────────────────────────────

@app.get("/api/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "version": __version__,
        "deployment_zone": DEPLOYMENT_ZONE,
        "hds_certified_mode": HDS_CERTIFIED_MODE,
        "openslide_available": _HAS_OPENSLIDE,
        "active_kms_key": kms.get_active_key_id(),
        "tile_cache_hits": TILE_CACHE.hits,
        "tile_cache_misses": TILE_CACHE.misses,
    }


# ── Auth & Users ──────────────────────────────────────────────────────────────

@app.post("/api/auth/login")
def login(body: LoginRequest, request: Request, response: Response) -> dict[str, Any]:
    with get_db() as conn:
        row = conn.execute(
            "SELECT username, full_name, role, password_salt, password_hash, active FROM users WHERE username = ?",
            (body.username.strip(),),
        ).fetchone()
    if not row or not row["active"] or not verify_password(body.password, row["password_salt"], row["password_hash"]):
        record_audit_event(
            actor=body.username.strip(),
            role="anonymous",
            action="LOGIN_FAILED",
            resource_type="auth",
            outcome="DENY",
            client_ip=_client_ip(request),
            details={"reason": "invalid_credentials"},
        )
        raise HTTPException(status_code=401, detail="Invalid username or password")

    token, exp = create_access_token(row["username"], row["role"], row["full_name"])
    record_audit_event(
        actor=row["username"],
        role=row["role"],
        action="LOGIN_SUCCESS",
        resource_type="auth",
        outcome="ALLOW",
        client_ip=_client_ip(request),
    )
    response.set_cookie("wsi_session", token, httponly=True, samesite="lax", max_age=8 * 3600)
    return {
        "access_token": token,
        "token_type": "bearer",  # nosec: B105
        "expires_at": exp,
        "user": {
            "username": row["username"],
            "full_name": row["full_name"],
            "role": row["role"],
            "permissions": sorted(ROLE_PERMISSIONS.get(row["role"], set())),
        },
    }


@app.post("/api/auth/logout")
def logout(response: Response) -> dict[str, str]:
    response.delete_cookie("wsi_session")
    return {"status": "logged_out"}


@app.get("/api/auth/me")
def me(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    return user


@app.get("/api/admin/users")
def list_users(user: dict[str, Any] = Depends(require_permission("users:manage"))) -> list[dict[str, Any]]:
    with get_db() as conn:
        rows = conn.execute(
            "SELECT id, username, full_name, role, active, created_at FROM users ORDER BY id ASC"
        ).fetchall()
    return [dict(r) for r in rows]


@app.post("/api/admin/users")
def create_user(
    body: CreateUserRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("users:manage")),
) -> dict[str, Any]:
    salt, pw_hash = hash_password(body.password)
    now = datetime.now(timezone.utc).isoformat()
    try:
        with get_db() as conn:
            conn.execute(
                """
                INSERT INTO users (username, full_name, role, password_salt, password_hash, active, created_at)
                VALUES (?, ?, ?, ?, ?, 1, ?)
                """,
                (body.username.strip(), body.full_name.strip(), body.role, salt, pw_hash, now),
            )
    except Exception as exc:
        raise HTTPException(status_code=409, detail="Username already exists") from exc

    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="USER_CREATED",
        resource_type="user",
        resource_id=body.username.strip(),
        client_ip=_client_ip(request),
        details={"assigned_role": body.role},
    )
    return {"username": body.username.strip(), "role": body.role, "full_name": body.full_name.strip()}


# ── Slides & Lazy Pyramidal Tile Streaming ────────────────────────────────────

@app.get("/api/slides")
def list_slides(user: dict[str, Any] = Depends(get_current_user)) -> list[dict[str, Any]]:
    return list_slides_for_role(user["role"])


@app.get("/api/slides/{slide_id}")
def slide_detail(
    slide_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="SLIDE_OPENED",
        resource_type="slide",
        resource_id=slide_id,
        client_ip=_client_ip(request),
        details={"zone": slide["zone"], "pii_status": slide["pii_status"]},
    )
    if user["role"] != "clinician":
        slide["metadata"].pop("tags_summary", None)
    return slide


@app.get("/api/slides/{slide_id}/tile/{level}/{col}/{row}.jpg")
def get_tile(
    slide_id: str,
    level: int,
    col: int,
    row: int,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
):
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    reader = READER_POOL.get(Path(slide["file_path"]))
    data = reader.get_tile_jpeg(level=level, col=col, row=row, tile_size=TILE_SIZE)
    return Response(content=data, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@app.get("/api/slides/{slide_id}/thumbnail.jpg")
def get_thumbnail(
    slide_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
):
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    reader = READER_POOL.get(Path(slide["file_path"]))
    return Response(content=reader.get_thumbnail_jpeg(512), media_type="image/jpeg", headers={"Cache-Control": "private, max-age=300"})


@app.get("/api/slides/{slide_id}/associated/{kind}.jpg")
def get_associated_image(
    slide_id: str,
    kind: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
):
    if kind not in ("label", "macro"):
        raise HTTPException(status_code=400, detail="Associated image kind must be 'label' or 'macro'")
    if not has_permission(user["role"], "slides:view_label_macro"):
        record_audit_event(
            actor=user["username"],
            role=user["role"],
            action="LABEL_MACRO_DENIED",
            resource_type="slide",
            resource_id=f"{slide_id}:{kind}",
            outcome="DENY",
            client_ip=_client_ip(request),
        )
        raise HTTPException(status_code=403, detail="Slide labels and macro images may expose patient PII (clinician-only).")
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    reader = READER_POOL.get(Path(slide["file_path"]))
    data = reader.get_associated_image_jpeg(kind)
    if not data:
        raise HTTPException(status_code=404, detail=f"No '{kind}' associated image present on this slide (stripped or absent).")
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action=f"VIEW_ASSOCIATED_{kind.upper()}",
        resource_type="slide",
        resource_id=slide_id,
        client_ip=_client_ip(request),
    )
    return Response(content=data, media_type="image/jpeg")


@app.post("/api/slides/import")
async def import_slide(
    request: Request,
    file: UploadFile = File(...),
    display_name: str = Form(...),
    stain: str = Form("H&E"),
    organ: str = Form("Unknown"),
    disease_context: str = Form("General"),
    zone: str = Form("clinical"),
    mpp_x: float = Form(0.25),
    mpp_y: float = Form(0.25),
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    if zone == "clinical" and not has_permission(user["role"], "slides:import"):
        raise HTTPException(status_code=403, detail="Only clinicians may import into the clinical zone")
    if zone == "pseudonymized" and not (
        has_permission(user["role"], "slides:import") or has_permission(user["role"], "slides:import_pseudonymized")
    ):
        raise HTTPException(status_code=403, detail="Insufficient permissions to import slides")

    suffix = Path(file.filename or "slide.tif").suffix.lower()
    if suffix not in {".tif", ".tiff", ".svs", ".ndpi"}:
        raise HTTPException(status_code=400, detail="Unsupported format. Upload pyramidal .tif/.tiff/.svs/.ndpi.")

    slide_id = f"{'CLN' if zone == 'clinical' else 'EXT'}-{secrets.token_hex(4).upper()}"
    target_dir = CLINICAL_DIR if zone == "clinical" else PSEUDONYM_DIR
    dst_path = target_dir / f"{slide_id}{suffix}"

    max_bytes = MAX_UPLOAD_MB * 1024 * 1024
    written = 0
    with dst_path.open("wb") as fout:
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            written += len(chunk)
            if written > max_bytes:
                fout.close()
                dst_path.unlink(missing_ok=True)
                raise HTTPException(status_code=413, detail=f"Upload exceeds {MAX_UPLOAD_MB} MB limit")
            fout.write(chunk)

    pii_report = inspect_wsi_pii(dst_path)
    if zone == "pseudonymized" and pii_report["pii_detected"]:
        dst_path.unlink(missing_ok=True)
        record_audit_event(
            actor=user["username"],
            role=user["role"],
            action="IMPORT_REJECTED_PII",
            resource_type="slide",
            resource_id=slide_id,
            outcome="DENY",
            client_ip=_client_ip(request),
            details={"findings": len(pii_report["pii_tag_findings"]), "associated_ifds": len(pii_report["associated_ifds"])},
        )
        raise HTTPException(
            status_code=422,
            detail="Refused direct import to pseudonymized zone: PII tags or label/macro IFDs detected. Import to clinical zone and run anonymization first.",
        )

    slide = register_slide(
        slide_id=slide_id,
        display_name=display_name.strip(),
        zone=zone,
        stain=stain,
        organ=organ,
        disease_context=disease_context,
        file_path=dst_path,
        pii_status="identifiable" if zone == "clinical" else "synthetic_public",
        mpp_x=mpp_x,
        mpp_y=mpp_y,
        created_by=user["username"],
        encrypt_copy=True,
    )
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="SLIDE_IMPORTED",
        resource_type="slide",
        resource_id=slide_id,
        client_ip=_client_ip(request),
        details={"zone": zone, "bytes": written, "pii_detected": pii_report["pii_detected"]},
    )
    return {"slide": slide, "pii_audit": pii_report}


@app.post("/api/slides/generate-synthetic")
def generate_synthetic(
    body: GenerateSyntheticRequest,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    if body.zone == "clinical" and not has_permission(user["role"], "slides:import"):
        raise HTTPException(status_code=403, detail="Only clinicians may generate clinical-zone slides")

    slide_id = f"{'CLN' if body.zone == 'clinical' else 'SYN'}-{secrets.token_hex(4).upper()}"
    target_dir = CLINICAL_DIR if body.zone == "clinical" else PSEUDONYM_DIR
    out_path = target_dir / f"{slide_id}.tif"

    meta_map = {
        "he_breast": ("H&E", "Breast", "Invasive Ductal Carcinoma"),
        "masson_aorta": ("Masson Trichrome", "Aorta", "Thoracic Aortic Aneurysm"),
        "hdab_ihc": ("H-DAB (Ki-67)", "Breast", "Proliferation Index"),
    }
    stain, organ, ctx = meta_map[body.kind]

    generate_pyramidal_wsi(
        out_path=out_path,
        kind=body.kind,
        width=body.size,
        height=body.size,
        include_pii_and_associated=(body.zone == "clinical"),
        fake_patient=body.patient_name,
        fake_case_id=body.case_id,
        seed=secrets.randbelow(100000),
    )
    slide = register_slide(
        slide_id=slide_id,
        display_name=f"Synthetic {organ} ({stain}) {body.size}²",
        zone=body.zone,
        stain=stain,
        organ=organ,
        disease_context=ctx,
        file_path=out_path,
        pii_status="identifiable" if body.zone == "clinical" else "synthetic_public",
        created_by=user["username"],
        encrypt_copy=True,
    )
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="SYNTHETIC_WSI_CREATED",
        resource_type="slide",
        resource_id=slide_id,
        client_ip=_client_ip(request),
        details={"kind": body.kind, "size": body.size, "zone": body.zone},
    )
    return slide


# ── Anonymization & Hospital Re-Identification Vault ──────────────────────────

@app.get("/api/slides/{slide_id}/pii-audit")
def pii_audit(
    slide_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> dict[str, Any]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    return inspect_wsi_pii(Path(slide["file_path"]))


@app.post("/api/slides/{slide_id}/anonymize")
def run_anonymization(
    slide_id: str,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("slides:anonymize")),
) -> dict[str, Any]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    if slide["zone"] != "clinical":
        raise HTTPException(status_code=400, detail="Slide is already in the pseudonymized zone")

    res = anonymize_wsi(
        src_path=Path(slide["file_path"]),
        original_slide_id=slide_id,
        mpp_x=slide["mpp_x"],
        mpp_y=slide["mpp_y"],
        stain=slide["stain"],
        organ=slide["organ"],
        disease_context=slide["disease_context"],
        actor=user["username"],
    )
    anon_slide = register_slide(
        slide_id=res["pseudonym_slide_id"],
        display_name=f"{slide['organ']} ({slide['stain']}) — {res['pseudonym_key']}",
        zone="pseudonymized",
        stain=slide["stain"],
        organ=slide["organ"],
        disease_context=slide["disease_context"],
        file_path=res["dst_path"],
        pii_status="pseudonymized",
        source_slide_id=slide_id,
        pseudonym_key=res["pseudonym_key"],
        created_by=user["username"],
        encrypt_copy=True,
    )
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="SLIDE_ANONYMIZED",
        resource_type="slide",
        resource_id=f"{slide_id}->{res['pseudonym_slide_id']}",
        client_ip=_client_ip(request),
        details={
            "pseudonym_key": res["pseudonym_key"],
            "scrubbed_tags": res["scrubbed_tags_count"],
            "removed_ifds": len(res["removed_ifds"]),
            "residual_pii": res["audit_after"]["pii_detected"],
        },
    )
    return {
        "new_slide": anon_slide,
        "pseudonym_key": res["pseudonym_key"],
        "scrubbed_tags_count": res["scrubbed_tags_count"],
        "removed_ifds": res["removed_ifds"],
        "audit_before": res["audit_before"],
        "audit_after": res["audit_after"],
    }


@app.get("/api/vault/reidentification")
def get_vault(
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    if not has_permission(user["role"], "vault:read_reidentification"):
        record_audit_event(
            actor=user["username"],
            role=user["role"],
            action="VAULT_ACCESS_DENIED",
            resource_type="vault",
            outcome="DENY",
            client_ip=_client_ip(request),
        )
        raise HTTPException(
            status_code=403,
            detail="Re-identification key table stays strictly inside the CHU hospital zone (clinician-only).",
        )
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="VAULT_READ",
        resource_type="vault",
        client_ip=_client_ip(request),
    )
    return list_reidentification_vault()


# ── Annotations & QuPath-compatible GeoJSON Export ────────────────────────────

def _measure_geometry_um(geom_type: str, coords: dict[str, Any], mpp_x: float, mpp_y: float) -> tuple[float, float]:
    avg_mpp = 0.5 * (mpp_x + mpp_y)
    if geom_type == "rectangle":
        w_um = abs(float(coords.get("width", 0))) * mpp_x
        h_um = abs(float(coords.get("height", 0))) * mpp_y
        return round(w_um * h_um, 1), round(2 * (w_um + h_um), 1)
    if geom_type == "ellipse":
        rx = abs(float(coords.get("width", 0))) * 0.5 * mpp_x
        ry = abs(float(coords.get("height", 0))) * 0.5 * mpp_y
        area = math.pi * rx * ry
        perim = math.pi * (3 * (rx + ry) - math.sqrt(max((3 * rx + ry) * (rx + 3 * ry), 0.0)))
        return round(area, 1), round(perim, 1)
    pts = coords.get("points", [])
    if len(pts) < 3:
        return 0.0, 0.0
    area_px = 0.0
    perim_px = 0.0
    for i in range(len(pts)):
        x1, y1 = pts[i]
        x2, y2 = pts[(i + 1) % len(pts)]
        area_px += x1 * y2 - x2 * y1
        perim_px += math.hypot(x2 - x1, y2 - y1)
    return round(abs(area_px) * 0.5 * mpp_x * mpp_y, 1), round(perim_px * avg_mpp, 1)


@app.get("/api/slides/{slide_id}/annotations")
def list_annotations(
    slide_id: str,
    request: Request,
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    with get_db() as conn:
        rows = conn.execute(
            "SELECT * FROM annotations WHERE slide_id = ? ORDER BY created_at DESC",
            (slide_id,),
        ).fetchall()
    return [
        {
            "id": r["id"],
            "slide_id": r["slide_id"],
            "name": r["name"],
            "classification": r["classification"],
            "geometry_type": r["geometry_type"],
            "coordinates": json.loads(r["coordinates_json"]),
            "area_um2": r["area_um2"],
            "perimeter_um": r["perimeter_um"],
            "notes": r["notes"],
            "created_by": r["created_by"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


@app.post("/api/slides/{slide_id}/annotations")
def create_annotation(
    slide_id: str,
    body: AnnotationCreateRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("annotations:write")),
) -> dict[str, Any]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    ann_id = f"ROI-{secrets.token_hex(4).upper()}"
    area_um2, perim_um = _measure_geometry_um(body.geometry_type, body.coordinates, slide["mpp_x"], slide["mpp_y"])
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO annotations (id, slide_id, name, classification, geometry_type, coordinates_json, area_um2, perimeter_um, notes, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ann_id,
                slide_id,
                body.name,
                body.classification,
                body.geometry_type,
                json.dumps(body.coordinates),
                area_um2,
                perim_um,
                body.notes,
                user["username"],
                now,
            ),
        )
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="ANNOTATION_CREATED",
        resource_type="annotation",
        resource_id=ann_id,
        client_ip=_client_ip(request),
        details={"slide_id": slide_id, "type": body.geometry_type, "classification": body.classification},
    )
    return {
        "id": ann_id,
        "slide_id": slide_id,
        "name": body.name,
        "classification": body.classification,
        "geometry_type": body.geometry_type,
        "coordinates": body.coordinates,
        "area_um2": area_um2,
        "perimeter_um": perim_um,
        "notes": body.notes,
        "created_by": user["username"],
        "created_at": now,
    }


@app.delete("/api/annotations/{ann_id}")
def delete_annotation(
    ann_id: str,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("annotations:write")),
) -> dict[str, str]:
    with get_db() as conn:
        conn.execute("DELETE FROM annotations WHERE id = ?", (ann_id,))
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="ANNOTATION_DELETED",
        resource_type="annotation",
        resource_id=ann_id,
        client_ip=_client_ip(request),
    )
    return {"deleted": ann_id}


@app.get("/api/slides/{slide_id}/annotations/export/geojson")
def export_annotations_geojson(
    slide_id: str,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("analysis:export")),
):
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    anns = list_annotations(slide_id, request, user)
    features = []
    for a in anns:
        c = a["coordinates"]
        if a["geometry_type"] == "polygon":
            ring = c.get("points", [])
            if ring and ring[0] != ring[-1]:
                ring = ring + [ring[0]]
        else:
            x, y, w, h = c.get("x", 0), c.get("y", 0), c.get("width", 0), c.get("height", 0)
            ring = [[x, y], [x + w, y], [x + w, y + h], [x, y + h], [x, y]]
        features.append(
            {
                "type": "Feature",
                "id": a["id"],
                "geometry": {"type": "Polygon", "coordinates": [ring]},
                "properties": {
                    "objectType": "annotation",
                    "name": a["name"],
                    "classification": {"name": a["classification"]},
                    "area_um2": a["area_um2"],
                    "perimeter_um": a["perimeter_um"],
                    "notes": a["notes"],
                },
            }
        )
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="ANNOTATIONS_EXPORTED_GEOJSON",
        resource_type="slide",
        resource_id=slide_id,
        client_ip=_client_ip(request),
        details={"count": len(features)},
    )
    return JSONResponse(
        content={"type": "FeatureCollection", "slide_id": slide_id, "features": features},
        headers={"Content-Disposition": f'attachment; filename="{slide_id}_annotations.geojson"'},
    )


# ── Classical Image Processing (Lazy ROI-based) ───────────────────────────────

@app.get("/api/processing/stains")
def list_stains() -> list[dict[str, Any]]:
    return [{"stain": k, "channels": v["names"]} for k, v in STAIN_MATRICES.items()]


@app.post("/api/slides/{slide_id}/process")
def process_roi(
    slide_id: str,
    body: ProcessRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("processing:run")),
) -> dict[str, Any]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    reader = READER_POOL.get(Path(slide["file_path"]))

    t0 = time.perf_counter()
    roi_rgb, eff_mpp_x, eff_mpp_y, lvl = _compute_roi_region(reader, body.roi, slide["mpp_x"], slide["mpp_y"])
    processed_rgb, stats = run_processing_pipeline(roi_rgb, body.operation, body.params)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    orig_buf = io.BytesIO()
    Image.fromarray(roi_rgb).save(orig_buf, format="JPEG", quality=88)
    proc_buf = io.BytesIO()
    Image.fromarray(processed_rgb).save(proc_buf, format="JPEG", quality=88)

    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="IMAGE_PROCESSED",
        resource_type="slide",
        resource_id=slide_id,
        client_ip=_client_ip(request),
        details={"operation": body.operation, "level": lvl, "shape": list(roi_rgb.shape[:2])},
    )
    return {
        "slide_id": slide_id,
        "level": lvl,
        "roi_shape": [int(roi_rgb.shape[1]), int(roi_rgb.shape[0])],
        "effective_mpp": round(eff_mpp_x, 4),
        "execution_ms": round(elapsed_ms, 2),
        "stats": stats,
        "original_jpeg_b64": base64.b64encode(orig_buf.getvalue()).decode("ascii"),
        "processed_jpeg_b64": base64.b64encode(proc_buf.getvalue()).decode("ascii"),
    }


# ── Automatic Quantitative Parameter Extraction (Plugins) ─────────────────────

@app.get("/api/analysis/plugins")
def get_plugins() -> list[dict[str, Any]]:
    return list_plugins()


@app.post("/api/slides/{slide_id}/analyze")
def analyze_roi(
    slide_id: str,
    body: AnalyzeRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("analysis:run")),
) -> dict[str, Any]:
    slide = get_slide(slide_id)
    if not slide:
        raise HTTPException(status_code=404, detail="Slide not found")
    _check_slide_access(slide, user, request)
    reader = READER_POOL.get(Path(slide["file_path"]))
    roi_rgb, eff_mpp_x, eff_mpp_y, lvl = _compute_roi_region(reader, body.roi, slide["mpp_x"], slide["mpp_y"])
    try:
        result = run_plugin(body.plugin_name, roi_rgb, eff_mpp_x, eff_mpp_y, body.params)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    job_id = f"JOB-{secrets.token_hex(4).upper()}"
    now = datetime.now(timezone.utc).isoformat()
    with get_db() as conn:
        conn.execute(
            """
            INSERT INTO analysis_jobs (
                job_id, slide_id, annotation_id, plugin_name, parameters_json,
                roi_json, status, results_json, execution_ms, compute_target, created_by, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, 'completed', ?, ?, 'local-hds-worker', ?, ?)
            """,
            (
                job_id,
                slide_id,
                body.annotation_id,
                body.plugin_name,
                json.dumps(body.params),
                json.dumps({**body.roi.model_dump(), "level": lvl}),
                json.dumps(result["metrics"]),
                result["execution_ms"],
                user["username"],
                now,
            ),
        )

    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="ANALYSIS_EXECUTED",
        resource_type="analysis_job",
        resource_id=job_id,
        client_ip=_client_ip(request),
        details={"slide_id": slide_id, "plugin": body.plugin_name, "ms": result["execution_ms"]},
    )
    return {
        "job_id": job_id,
        "slide_id": slide_id,
        "level": lvl,
        "created_at": now,
        **result,
    }


class BatchAnalyzeRequest(BaseModel):
    slide_ids: list[str] = Field(..., min_length=1, max_length=25)
    plugins: list[str] = Field(default_factory=lambda: ["tissue_area", "nuclei_count", "stain_fraction"])
    level: int = Field(default=1, ge=0, le=5)
    roi_size: int = Field(default=1024, ge=128, le=2048)


@app.post("/api/analysis/batch")
def batch_analyze_cohort(
    body: BatchAnalyzeRequest,
    request: Request,
    user: dict[str, Any] = Depends(require_permission("analysis:run")),
) -> dict[str, Any]:
    """Run multiple quantitative plugins lazily across a cohort of authorized WSIs."""
    batch_id = f"BATCH-{secrets.token_hex(4).upper()}"
    now = datetime.now(timezone.utc).isoformat()
    rows: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []

    for sid in body.slide_ids:
        slide = get_slide(sid)
        if not slide:
            skipped.append({"slide_id": sid, "reason": "not_found"})
            continue
        if slide["zone"] == "clinical" and not has_permission(user["role"], "slides:read_clinical"):
            skipped.append({"slide_id": sid, "reason": "forbidden_clinical_zone"})
            continue

        reader = READER_POOL.get(Path(slide["file_path"]))
        lvl = max(0, min(body.level, reader.level_count - 1))
        info = reader.levels_info[lvl]
        w = min(info["width"], body.roi_size)
        h = min(info["height"], body.roi_size)
        x0 = max(0, (info["width"] - w) // 2)
        y0 = max(0, (info["height"] - h) // 2)
        rgb = reader.read_region_rgb(x0, y0, w, h, level=lvl)
        eff_mpp_x = slide["mpp_x"] * info["downsample"]
        eff_mpp_y = slide["mpp_y"] * info["downsample"]

        for pname in body.plugins:
            try:
                res = run_plugin(pname, rgb, eff_mpp_x, eff_mpp_y, params={}, encode_overlay=False)
            except KeyError:
                skipped.append({"slide_id": sid, "reason": f"unknown_plugin:{pname}"})
                continue
            job_id = f"JOB-{secrets.token_hex(4).upper()}"
            with get_db() as conn:
                conn.execute(
                    """
                    INSERT INTO analysis_jobs (
                        job_id, slide_id, annotation_id, plugin_name, parameters_json,
                        roi_json, status, results_json, execution_ms, compute_target, created_by, created_at
                    ) VALUES (?, ?, NULL, ?, '{}', ?, 'completed', ?, ?, 'batch-cohort-runner', ?, ?)
                    """,
                    (
                        job_id,
                        sid,
                        pname,
                        json.dumps({"x": x0, "y": y0, "width": w, "height": h, "level": lvl, "batch_id": batch_id}),
                        json.dumps(res["metrics"]),
                        res["execution_ms"],
                        user["username"],
                        now,
                    ),
                )
            rows.append(
                {
                    "job_id": job_id,
                    "slide_id": sid,
                    "zone": slide["zone"],
                    "stain": slide["stain"],
                    "plugin": pname,
                    "execution_ms": res["execution_ms"],
                    "metrics": res["metrics"],
                }
            )

    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="BATCH_ANALYSIS_EXECUTED",
        resource_type="batch_job",
        resource_id=batch_id,
        client_ip=_client_ip(request),
        details={"slides": len(body.slide_ids), "plugins": body.plugins, "completed_jobs": len(rows), "skipped": len(skipped)},
    )
    return {
        "batch_id": batch_id,
        "completed_jobs": len(rows),
        "skipped": skipped,
        "created_at": now,
        "results": rows,
    }


@app.get("/api/analysis/jobs")
def list_analysis_jobs(
    slide_id: str | None = None,
    user: dict[str, Any] = Depends(get_current_user),
) -> list[dict[str, Any]]:
    with get_db() as conn:
        if slide_id:
            rows = conn.execute(
                "SELECT * FROM analysis_jobs WHERE slide_id = ? ORDER BY created_at DESC LIMIT 100",
                (slide_id,),
            ).fetchall()
        else:
            rows = conn.execute("SELECT * FROM analysis_jobs ORDER BY created_at DESC LIMIT 100").fetchall()
    return [
        {
            "job_id": r["job_id"],
            "slide_id": r["slide_id"],
            "plugin_name": r["plugin_name"],
            "parameters": json.loads(r["parameters_json"]),
            "roi": json.loads(r["roi_json"]),
            "status": r["status"],
            "results": json.loads(r["results_json"] or "{}"),
            "execution_ms": r["execution_ms"],
            "compute_target": r["compute_target"],
            "created_by": r["created_by"],
            "created_at": r["created_at"],
        }
        for r in rows
    ]


@app.get("/api/analysis/jobs/export/csv")
def export_jobs_csv(
    request: Request,
    user: dict[str, Any] = Depends(require_permission("analysis:export")),
):
    jobs = list_analysis_jobs(user=user)
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["job_id", "slide_id", "plugin_name", "status", "execution_ms", "compute_target", "created_by", "created_at", "metrics_json"])
    for j in jobs:
        writer.writerow([
            j["job_id"], j["slide_id"], j["plugin_name"], j["status"], j["execution_ms"],
            j["compute_target"], j["created_by"], j["created_at"], json.dumps(j["results"]),
        ])
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="ANALYSIS_RESULTS_EXPORTED_CSV",
        resource_type="analysis_job",
        client_ip=_client_ip(request),
        details={"rows": len(jobs)},
    )
    return PlainTextResponse(
        content=buf.getvalue(),
        media_type="text/csv",
        headers={"Content-Disposition": 'attachment; filename="wsi_analysis_results.csv"'},
    )


# ── Audit Log, KMS & Compliance Posture ───────────────────────────────────────

@app.get("/api/audit")
def get_audit(
    limit: int = Query(default=100, ge=1, le=500),
    action: str | None = None,
    actor: str | None = None,
    outcome: str | None = None,
    user: dict[str, Any] = Depends(require_permission("audit:read")),
) -> list[dict[str, Any]]:
    return list_audit_events(limit=limit, action=action, actor=actor, outcome=outcome)


@app.get("/api/audit/verify")
def verify_audit(user: dict[str, Any] = Depends(require_permission("audit:verify"))) -> dict[str, Any]:
    return verify_audit_chain()


@app.get("/api/kms/keys")
def get_kms_keys(user: dict[str, Any] = Depends(require_permission("security:read"))) -> dict[str, Any]:
    return {"active_key_id": kms.get_active_key_id(), "keys": kms.list_keys()}


@app.post("/api/kms/rotate")
def rotate_kms_key(
    request: Request,
    user: dict[str, Any] = Depends(require_permission("kms:manage")),
) -> dict[str, Any]:
    new_id = kms.rotate_master_key()
    record_audit_event(
        actor=user["username"],
        role=user["role"],
        action="KMS_KEY_ROTATED",
        resource_type="kms",
        resource_id=new_id,
        client_ip=_client_ip(request),
    )
    return {"new_active_key_id": new_id, "keys": kms.list_keys()}


@app.get("/api/compliance/overview")
def compliance_overview(user: dict[str, Any] = Depends(get_current_user)) -> dict[str, Any]:
    chain = verify_audit_chain()
    with get_db() as conn:
        clinical_count = conn.execute("SELECT COUNT(*) FROM slides WHERE zone='clinical'").fetchone()[0]
        anon_count = conn.execute("SELECT COUNT(*) FROM slides WHERE zone='pseudonymized'").fetchone()[0]
        encrypted_count = conn.execute("SELECT COUNT(*) FROM slides WHERE encrypted_blob_path IS NOT NULL").fetchone()[0]
        job_count = conn.execute("SELECT COUNT(*) FROM analysis_jobs").fetchone()[0]
    return {
        "deployment_zone": DEPLOYMENT_ZONE,
        "hds_certified_mode": HDS_CERTIFIED_MODE,
        "encryption_at_rest": "AES-256-GCM (Chunked Envelope DEK wrapped by KEK)",
        "encryption_in_transit": "TLS 1.2+/1.3 (reverse proxy / uvicorn TLS launcher + WireGuard/SSH tunnel)",
        "active_kms_key": kms.get_active_key_id(),
        "audit_chain_valid": chain["valid"],
        "audit_entries": chain["checked_entries"],
        "clinical_slides": clinical_count if user["role"] == "clinician" else None,
        "pseudonymized_slides": anon_count,
        "encrypted_vault_blobs": encrypted_count,
        "analysis_jobs": job_count,
        "hds_activities": [
            {"id": 1, "activity": "Physical sites & housing", "host_responsibility": "CHU Datacentre / HDS Tier-III+ facility (badge + biometric + CCTV)", "status": "Documented"},
            {"id": 2, "activity": "Hardware infrastructure", "host_responsibility": "Dedicated redundant servers, SAN/Ceph storage, hardware RAID", "status": "Documented"},
            {"id": 3, "activity": "Virtual infrastructure", "host_responsibility": "Isolated VLAN/hypervisor, encrypted volumes, firewall rules", "status": "Documented"},
            {"id": 4, "activity": "Application platform (PaaS)", "host_responsibility": "Hardened Linux, Docker/Apptainer non-root runtime, TLS 1.3 proxy", "status": "Implemented"},
            {"id": 5, "activity": "Administration & operations", "host_responsibility": "RBAC, MFA/SSO roadmap, hash-chained audit logs, patching", "status": "Implemented"},
            {"id": 6, "activity": "Backup & disaster recovery", "host_responsibility": "AES-256-GCM off-site encrypted backup script + restore SOP", "status": "Implemented"},
        ],
        "data_placement_matrix": [
            {"data_class": "Raw WSIs (with label/macro & PII tags)", "chu_hds": "ALLOWED", "ccub_mesobfc": "FORBIDDEN", "commercial_hds": "ALLOWED (contract + DPA)", "note": "Identifiable health data — strict HDS perimeter"},
            {"data_class": "Re-identification key table", "chu_hds": "ALLOWED (isolated vault)", "ccub_mesobfc": "FORBIDDEN", "commercial_hds": "AVOID (keep at CHU)", "note": "Key table never leaves hospital"},
            {"data_class": "Pseudonymized WSIs (scrubbed tags, no label/macro)", "chu_hds": "ALLOWED", "ccub_mesobfc": "CONDITIONAL (DPO sign-off)", "commercial_hds": "ALLOWED", "note": "GDPR Art. 4(5) — still personal data until DPO confirms anonymization"},
            {"data_class": "Synthetic / Public WSIs (TCGA, Camelyon)", "chu_hds": "ALLOWED", "ccub_mesobfc": "ALLOWED", "commercial_hds": "ALLOWED", "note": "Recommended for M2 dev & benchmarking"},
            {"data_class": "Aggregated quantitative metrics (no IDs)", "chu_hds": "ALLOWED", "ccub_mesobfc": "ALLOWED", "commercial_hds": "ALLOWED", "note": "Only results return from HPC compute"},
        ],
    }


@app.get("/api/benchmarks")
def get_benchmarks() -> dict[str, Any]:
    if not BENCHMARK_RESULTS_FILE.exists():
        return {"available": False, "runs": []}
    return {"available": True, **json.loads(BENCHMARK_RESULTS_FILE.read_text(encoding="utf-8"))}


# ── Static Frontend Hosting ───────────────────────────────────────────────────

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/")
def serve_index():
    index_file = FRONTEND_DIR / "index.html"
    if not index_file.exists():
        return JSONResponse({"message": "HistoVault WSI API running. Frontend not built yet."})
    return FileResponse(str(index_file))
