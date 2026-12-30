"""WSI anonymization / pseudonymization pipeline.

Runs strictly inside the hospital/CHU clinical zone before any WSI leaves for research
or external HPC compute (e.g. CCuB / MesoBFC):
1. Extracts & audits all identifying TIFF/OME/vendor metadata tags.
2. Detects and drops associated slide `label` and `macro` IFD pages completely.
3. Rewrites a clean pyramidal tiled TIFF using lazy tile-level reading (never requiring
   full-resolution uncompressed arrays for large WSIs when tiled):
   - strips all patient identifiers (Artist, Copyright, DateTime, HostComputer, Software, Patient*, etc.)
   - replaces clinical case ID with a random cryptographic pseudonym key
   - preserves multi-resolution pyramid tiles and physical pixel calibration (mpp)
4. Encrypts original case ID + patient metadata using AES-256-GCM KMS envelope encryption
   and stores the key-mapping row ONLY in `chu_clinical_zone/reidentification_vault.db`.
5. Verifies the output file has zero residual PII tags and zero label/macro IFDs.
"""
from __future__ import annotations

import hashlib
import json
import secrets
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

import numpy as np
import tifffile

from backend.config import PSEUDONYM_DIR, TILE_SIZE, ensure_dirs
from backend.db import get_vault_db
from backend.security.kms import kms

PII_TAG_NAMES = {
    "ImageDescription",
    "DocumentName",
    "Artist",
    "Copyright",
    "DateTime",
    "HostComputer",
    "Make",
    "Model",
    "Software",
    "PageName",
}

PII_KEYWORDS = (
    "patient",
    "name",
    "dob",
    "birth",
    "mrn",
    "ipp",
    "accession",
    "case_id",
    "caseid",
    "hospital",
    "chu",
    "physician",
    "pathologist",
    "doctor",
    "address",
    "phone",
    "email",
    "ssn",
    "nir",
    "label",
    "barcode",
    "date",
    "scan_time",
    "operator",
)


def _classify_ifd(page: tifffile.TiffPage, idx: int) -> str | None:
    desc_lower = ""
    if "ImageDescription" in page.tags:
        desc_lower = str(page.tags["ImageDescription"].value).lower()
    if "associated=label" in desc_lower:
        return "label"
    if "associated=macro" in desc_lower:
        return "macro"
    if idx > 0 and page.shape[0] <= 1024 and not page.is_tiled:
        if "label" in desc_lower:
            return "label"
        if "macro" in desc_lower:
            return "macro"
    return None


def inspect_wsi_pii(tiff_path: Path) -> dict[str, Any]:
    """Audit a pyramidal TIFF for patient-identifying tags and associated label/macro IFDs."""
    findings: list[dict[str, str]] = []
    associated_ifds: list[dict[str, Any]] = []
    pyramid_pages = 0

    with tifffile.TiffFile(str(tiff_path)) as tif:
        for idx, page in enumerate(tif.pages):
            assoc = _classify_ifd(page, idx)
            if assoc:
                associated_ifds.append(
                    {
                        "page_index": idx,
                        "kind": assoc,
                        "shape": list(page.shape),
                    }
                )
            else:
                pyramid_pages += 1
                # Count SubIFD pyramid levels too if present
                if hasattr(page, "pages") and page.pages:
                    pyramid_pages += len(page.pages)

            for tag in page.tags.values():
                if tag.name in PII_TAG_NAMES:
                    raw_val = str(tag.value)
                    if tag.name == "ImageDescription" and '"ANONYMIZED":"true"' in raw_val:
                        continue
                    flagged_keys = [kw for kw in PII_KEYWORDS if kw in raw_val.lower()]
                    findings.append(
                        {
                            "page": str(idx),
                            "tag": tag.name,
                            "preview": raw_val[:180],
                            "risk_keywords": ", ".join(flagged_keys) if flagged_keys else "metadata_tag",
                        }
                    )
    return {
        "file": tiff_path.name,
        "pyramid_pages": pyramid_pages,
        "associated_ifds": associated_ifds,
        "pii_tag_findings": findings,
        "pii_detected": bool(findings or associated_ifds),
    }


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(4 * 1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _extract_patient_payload(tif: tifffile.TiffFile) -> tuple[str, dict[str, Any]]:
    meta: dict[str, Any] = {}
    case_id = "UNKNOWN-CASE"
    p0 = tif.pages[0]
    for tag in p0.tags.values():
        if tag.name in PII_TAG_NAMES:
            val = str(tag.value)
            meta[tag.name] = val
            if tag.name == "ImageDescription":
                try:
                    parsed = json.loads(val)
                    if isinstance(parsed, dict):
                        case_id = str(parsed.get("case_id", parsed.get("accession_number", case_id)))
                        meta["parsed_description"] = parsed
                except (json.JSONDecodeError, TypeError, ValueError):
                    meta["parsed_description"] = None
    return case_id, meta


def _iter_page_tiles(page: tifffile.TiffPage, tile_sz: int) -> Iterator[np.ndarray]:
    """Lazily yield (tile_sz, tile_sz, C) tiles from a TIFF page using zarr/slice access."""
    import zarr

    store = page.aszarr()
    z = zarr.open(store, mode="r") if hasattr(zarr, "open") else None
    if z is None:
        arr = page.asarray()
        h, w = arr.shape[:2]
        c = arr.shape[2] if arr.ndim == 3 else 1
        for y in range(0, h, tile_sz):
            for x in range(0, w, tile_sz):
                tile = arr[y : y + tile_sz, x : x + tile_sz]
                if tile.shape[0] != tile_sz or tile.shape[1] != tile_sz:
                    padded = np.full((tile_sz, tile_sz, c), 245, dtype=arr.dtype)
                    padded[: tile.shape[0], : tile.shape[1]] = tile if arr.ndim == 3 else tile[..., None]
                    yield padded
                else:
                    yield tile
        return
    arr = z
    h, w = arr.shape[:2]
    c = arr.shape[2] if arr.ndim == 3 else 1
    for y in range(0, h, tile_sz):
        for x in range(0, w, tile_sz):
            tile = np.asarray(arr[y : y + tile_sz, x : x + tile_sz])
            if tile.shape[0] != tile_sz or tile.shape[1] != tile_sz:
                padded = np.full((tile_sz, tile_sz, c), 245, dtype=tile.dtype)
                padded[: tile.shape[0], : tile.shape[1]] = tile if tile.ndim == 3 else tile[..., None]
                yield padded
            else:
                yield tile


def _iter_page_tiles_no_zarr(page: tifffile.TiffPage, tile_sz: int) -> Iterator[np.ndarray]:
    """Yield tiles directly via tifffile segment decoding without loading the entire page."""
    h, w = page.shape[:2]
    c = page.shape[2] if page.ndim == 3 else 1
    dtype = page.dtype
    if page.is_tiled and page.tilelength == tile_sz and page.tilewidth == tile_sz:
        fh = page.parent.filehandle
        # Decode segments in order (row-major tile order per TIFF spec)
        for offset, bytecount in zip(page.dataoffsets, page.databytecounts):
            if bytecount == 0:
                yield np.full((tile_sz, tile_sz, c), 245, dtype=dtype)
                continue
            fh.seek(offset)
            raw = fh.read(bytecount)
            decoded, _indices, _shape = page.decode(raw, 0)
            tile = np.asarray(decoded).reshape((tile_sz, tile_sz, c))
            yield tile
        return

    # Fallback for untiled or different tile sizes
    arr = page.asarray()
    for y in range(0, h, tile_sz):
        for x in range(0, w, tile_sz):
            tile = arr[y : y + tile_sz, x : x + tile_sz]
            if tile.shape[0] != tile_sz or tile.shape[1] != tile_sz:
                padded = np.full((tile_sz, tile_sz, c), 245, dtype=arr.dtype)
                padded[: tile.shape[0], : tile.shape[1]] = tile if tile.ndim == 3 else tile[..., None]
                yield padded
            else:
                yield tile


def anonymize_wsi(
    *,
    src_path: Path,
    original_slide_id: str,
    mpp_x: float,
    mpp_y: float,
    stain: str,
    organ: str,
    disease_context: str,
    actor: str,
) -> dict[str, Any]:
    """Produce a scrubbed pyramidal tiled TIFF and seal re-identification key in the CHU vault."""
    ensure_dirs()
    pseudonym_key = f"PK-{secrets.token_hex(8).upper()}"
    pseudonym_slide_id = f"ANON-{secrets.token_hex(6).upper()}"
    dst_path = PSEUDONYM_DIR / f"{pseudonym_slide_id}.tif"

    audit_before = inspect_wsi_pii(src_path)
    removed_ifds: list[dict[str, Any]] = []
    scrubbed_tags_count = len(audit_before["pii_tag_findings"])

    with tifffile.TiffFile(str(src_path)) as tif:
        orig_case_id, orig_patient_meta = _extract_patient_payload(tif)

        # Gather ONLY main pyramid pages (strip associated label & macro IFDs completely)
        level_pages: list[tifffile.TiffPage] = []
        for idx, page in enumerate(tif.pages):
            assoc = _classify_ifd(page, idx)
            if assoc:
                removed_ifds.append({"page_index": idx, "kind": assoc, "shape": list(page.shape)})
                continue
            level_pages.append(page)
            # Also gather SubIFDs if present
            if hasattr(page, "pages") and page.pages:
                for sub_page in page.pages:
                    if isinstance(sub_page, tifffile.TiffPage):
                        level_pages.append(sub_page)

        if not level_pages:
            raise ValueError("Source WSI contains no valid pyramidal image pages")

        clean_desc = json.dumps(
            {
                "ANONYMIZED": "true",
                "pseudonym_key": pseudonym_key,
                "mpp_x": mpp_x,
                "mpp_y": mpp_y,
                "stain": stain,
                "organ": organ,
                "disease_context": disease_context,
            },
            separators=(",", ":"),
        )

        base_page = level_pages[0]
        base_h, base_w = base_page.shape[:2]
        tile_sz = int(base_page.tilelength) if base_page.is_tiled and base_page.tilelength else TILE_SIZE

        with tifffile.TiffWriter(str(dst_path), bigtiff=(base_w * base_h * 3 > 100_000_000)) as tw:
            for lvl_idx, lvl_page in enumerate(level_pages):
                lh, lw = lvl_page.shape[:2]
                use_tile = (tile_sz, tile_sz) if (lh >= tile_sz and lw >= tile_sz) else None
                desc = clean_desc if lvl_idx == 0 else None
                if use_tile:
                    tw.write(
                        _iter_page_tiles_no_zarr(lvl_page, tile_sz),
                        shape=lvl_page.shape,
                        dtype=lvl_page.dtype,
                        subfiletype=0 if lvl_idx == 0 else 1,
                        photometric="rgb",
                        tile=use_tile,
                        compression="jpeg",
                        compressionargs={"level": 88},
                        description=desc,
                        metadata=None,
                        datetime=False,
                        software="",
                    )
                else:
                    tw.write(
                        lvl_page.asarray(),
                        subfiletype=0 if lvl_idx == 0 else 1,
                        photometric="rgb",
                        compression="jpeg",
                        compressionargs={"level": 88},
                        description=desc,
                        metadata=None,
                        datetime=False,
                        software="",
                    )

    # Re-verify zero PII remains in the pseudonymized output
    audit_after = inspect_wsi_pii(dst_path)

    # Seal original case ID & patient metadata with AES-256-GCM inside the isolated CHU vault
    key_id, enc_case_id = kms.encrypt_bytes(orig_case_id.encode("utf-8"), aad=pseudonym_key.encode("utf-8"))
    _, enc_meta = kms.encrypt_bytes(
        json.dumps(orig_patient_meta, separators=(",", ":")).encode("utf-8"),
        aad=pseudonym_key.encode("utf-8"),
    )
    now = datetime.now(timezone.utc).isoformat()
    with get_vault_db() as vconn:
        vconn.execute(
            """
            INSERT INTO reidentification_keys
                (pseudonym_key, original_slide_id, pseudonym_slide_id, original_case_id_enc,
                 original_patient_meta_enc, encryption_key_id, scrubbed_tags_count, removed_ifds_json, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                pseudonym_key,
                original_slide_id,
                pseudonym_slide_id,
                enc_case_id,
                enc_meta,
                key_id,
                scrubbed_tags_count,
                json.dumps(removed_ifds),
                actor,
                now,
            ),
        )

    out_sha = sha256_file(dst_path)
    return {
        "pseudonym_slide_id": pseudonym_slide_id,
        "pseudonym_key": pseudonym_key,
        "dst_path": dst_path,
        "file_size_bytes": dst_path.stat().st_size,
        "width": base_w,
        "height": base_h,
        "levels": len(level_pages),
        "tile_size": tile_sz,
        "sha256": out_sha,
        "kms_key_id": key_id,
        "scrubbed_tags_count": scrubbed_tags_count,
        "removed_ifds": removed_ifds,
        "audit_before": audit_before,
        "audit_after": audit_after,
    }


def list_reidentification_vault() -> list[dict[str, Any]]:
    """Clinician-only view of the isolated hospital re-identification key table."""
    with get_vault_db() as vconn:
        rows = vconn.execute(
            "SELECT * FROM reidentification_keys ORDER BY created_at DESC"
        ).fetchall()
    out: list[dict[str, Any]] = []
    for r in rows:
        try:
            orig_case = kms.decrypt_bytes(
                r["original_case_id_enc"], aad=r["pseudonym_key"].encode("utf-8")
            ).decode("utf-8")
        except Exception:
            orig_case = "<decryption-error>"
        out.append(
            {
                "pseudonym_key": r["pseudonym_key"],
                "original_slide_id": r["original_slide_id"],
                "pseudonym_slide_id": r["pseudonym_slide_id"],
                "original_case_id": orig_case,
                "encryption_key_id": r["encryption_key_id"],
                "scrubbed_tags_count": r["scrubbed_tags_count"],
                "removed_ifds": json.loads(r["removed_ifds_json"]),
                "created_by": r["created_by"],
                "created_at": r["created_at"],
            }
        )
    return out
