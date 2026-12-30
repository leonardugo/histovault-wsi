"""Synthetic multi-resolution pyramidal histological WSI generator.

Generates realistic, stain-accurate pyramidal tiled TIFF slides for development,
demo, and benchmarking WITHOUT any real patient data (per proposal section 5.3):
1. Breast invasive ductal tissue (H&E stain) — pink stroma, purple nuclei clusters, ducts, adipose vacuoles
2. Ascending aortic wall (Masson's Trichrome stain) — layered elastin/collagen lamellae, blue collagen fibers, red muscle bands, lumen
3. Tumor proliferation marker (H-DAB IHC stain) — blue hematoxylin counterstain with brown DAB-positive nuclei

Each clinical-zone demo slide deliberately includes:
- Synthetic identifying TIFF metadata tags (fake patient name, IPP, case ID, DOB, CHU host)
- Associated `label` IFD image (simulated barcode & fake patient sticker)
- Associated `macro` IFD image (low-res glass slide photograph)
So the anonymization/pseudonymization pipeline can be demonstrated end-to-end on real files!
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Iterator

import numpy as np
import tifffile
from PIL import Image, ImageDraw, ImageFont
from scipy.ndimage import gaussian_filter

from backend.config import TILE_SIZE


def _make_tile_he_breast(y0: int, x0: int, th: int, tw: int, full_h: int, full_w: int, rng: np.random.Generator) -> np.ndarray:
    """Synthesize a crisp tile of H&E-stained breast tissue with stroma, lobules, ducts, and nuclei."""
    yy = np.linspace(y0 / full_h, (y0 + th) / full_h, th, endpoint=False)[:, None]
    xx = np.linspace(x0 / full_w, (x0 + tw) / full_w, tw, endpoint=False)[None, :]

    # Glass background (warm clinical white)
    tile = np.full((th, tw, 3), [244, 241, 243], dtype=np.float32)

    # Organic tissue silhouette mask
    cx, cy = 0.50, 0.50
    angle = np.arctan2(yy - cy, xx - cx)
    rad = np.sqrt(((xx - cx) / 0.41) ** 2 + ((yy - cy) / 0.37) ** 2)
    wobble = 0.08 * np.sin(3 * angle + 0.4) + 0.05 * np.cos(5 * angle - 0.8) + 0.03 * np.sin(9 * angle + 1.2)
    tissue_mask = np.clip((1.0 + wobble - rad) * 18.0, 0.0, 1.0)

    if tissue_mask.max() < 0.02:
        return tile.astype(np.uint8)

    # Fibrous eosinophilic stroma wave texture (pinks)
    fiber1 = np.sin(xx * 90 + 2.2 * np.sin(yy * 28)) * 0.5 + 0.5
    fiber2 = np.cos(yy * 75 - 1.8 * np.cos(xx * 32)) * 0.5 + 0.5
    stroma = 0.55 * fiber1 + 0.45 * fiber2
    noise = rng.normal(0.0, 0.04, (th, tw)).astype(np.float32)
    stroma = np.clip(stroma + noise, 0.0, 1.0)

    r = 228 - 22 * stroma
    g = 172 - 44 * stroma
    b = 198 - 32 * stroma

    # Blend tissue over background
    tile[..., 0] = tile[..., 0] * (1 - tissue_mask) + r * tissue_mask
    tile[..., 1] = tile[..., 1] * (1 - tissue_mask) + g * tissue_mask
    tile[..., 2] = tile[..., 2] * (1 - tissue_mask) + b * tissue_mask

    # Adipose tissue clear vacuoles (deterministic world-space grid jitter)
    for (vcx, vcy, vr) in [
        (0.22, 0.32, 0.028), (0.26, 0.35, 0.024), (0.24, 0.27, 0.022), (0.78, 0.65, 0.032),
        (0.73, 0.70, 0.026), (0.81, 0.59, 0.021), (0.31, 0.72, 0.030), (0.36, 0.75, 0.025),
    ]:
        dist = np.sqrt((xx - vcx) ** 2 + (yy - vcy) ** 2)
        vac = np.clip((vr - dist) * 180.0, 0.0, 1.0) * tissue_mask
        rim = np.exp(-((dist - vr) / 0.0028) ** 2) * tissue_mask
        tile[..., 0] = tile[..., 0] * (1 - vac) + 247 * vac
        tile[..., 1] = tile[..., 1] * (1 - vac) + 245 * vac
        tile[..., 2] = tile[..., 2] * (1 - vac) + 247 * vac
        tile[..., 0] -= 32 * rim
        tile[..., 1] -= 52 * rim
        tile[..., 2] -= 28 * rim

    # Tumor/ductal cellular regions (hyperchromatic purple zones)
    lobules = [
        (0.42, 0.44, 0.095), (0.58, 0.48, 0.085), (0.49, 0.61, 0.078),
        (0.35, 0.55, 0.068), (0.64, 0.35, 0.072), (0.47, 0.32, 0.062),
    ]
    local_density = np.zeros((th, tw), dtype=np.float32)
    for lx, ly, lr in lobules:
        d = np.sqrt((xx - lx) ** 2 + (yy - ly) ** 2)
        lobe = np.clip((lr - d) * 35.0, 0.0, 1.0)
        # Central ductal lumen clearing
        lumen = np.clip((lr * 0.28 - d) * 90.0, 0.0, 1.0)
        local_density = np.maximum(local_density, lobe * (1.0 - lumen * 0.85))
        tile[..., 0] = tile[..., 0] * (1 - lumen * 0.85) + 242 * (lumen * 0.85)
        tile[..., 1] = tile[..., 1] * (1 - lumen * 0.85) + 236 * (lumen * 0.85)
        tile[..., 2] = tile[..., 2] * (1 - lumen * 0.85) + 241 * (lumen * 0.85)

    # Slightly darker eosinophilic surround inside lobules
    tile[..., 0] -= local_density * 28
    tile[..., 1] -= local_density * 48
    tile[..., 2] -= local_density * 14

    # Stamp crisp hematoxylin nuclei (dark blue-violet ovoids)
    mean_local_density = float(local_density.mean())
    n_nuclei = int((35 + 240 * mean_local_density) * (tissue_mask.mean()))
    if n_nuclei > 0:
        img = Image.fromarray(np.clip(tile, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(img)
        for _ in range(n_nuclei):
            nx = int(rng.integers(2, tw - 3))
            ny = int(rng.integers(2, th - 3))
            if tissue_mask[ny, nx] < 0.35:
                continue
            in_lobe = local_density[ny, nx] > 0.3
            if not in_lobe and rng.random() > 0.28:
                continue
            rx = int(rng.integers(3, 7 if in_lobe else 5))
            ry = int(rng.integers(2, 6 if in_lobe else 4))
            nr = int(rng.integers(58, 102))
            ng = int(rng.integers(36, 72))
            nb = int(rng.integers(112, 165))
            draw.ellipse((nx - rx, ny - ry, nx + rx, ny + ry), fill=(nr, ng, nb))
        tile = np.asarray(img, dtype=np.float32)

    return np.clip(tile, 0, 255).astype(np.uint8)


def _make_tile_masson_aorta(y0: int, x0: int, th: int, tw: int, full_h: int, full_w: int, rng: np.random.Generator) -> np.ndarray:
    """Synthesize a Masson's Trichrome ascending aortic wall section.

    Features curved layered media (red smooth muscle + wavy blue collagen lamellae),
    clear lumen, adventitia rich in collagen, and dark elongated nuclei — ideal for
    collagen fraction, wall thickness, and fibre orientation plugins!
    """
    yy = np.linspace(y0 / full_h, (y0 + th) / full_h, th, endpoint=False)[:, None]
    xx = np.linspace(x0 / full_w, (x0 + tw) / full_w, tw, endpoint=False)[None, :]

    tile = np.full((th, tw, 3), [245, 246, 248], dtype=np.float32)

    # Curved aortic wall ring arc
    cx, cy = 0.50, 0.92
    r = np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2)
    theta = np.arctan2(yy - cy, xx - cx)
    inner_r = 0.38 + 0.015 * np.sin(theta * 6.0)
    outer_r = 0.66 + 0.022 * np.cos(theta * 5.0 + 0.7)
    angle_mask = np.clip((1.15 - np.abs(theta + math.pi / 2)) * 12.0, 0.0, 1.0)
    wall_mask = np.clip((r - inner_r) * 70.0, 0.0, 1.0) * np.clip((outer_r - r) * 70.0, 0.0, 1.0) * angle_mask

    if wall_mask.max() < 0.02:
        return tile.astype(np.uint8)

    rel_r = (r - inner_r) / np.maximum(outer_r - inner_r, 1e-4)

    # Concentric elastic/collagen lamellae waves (anisotropic fibers)
    lamellae = np.sin(rel_r * 115.0 + 0.9 * np.sin(theta * 48.0)) * 0.5 + 0.5
    fine_wave = np.sin(rel_r * 240.0 - 0.6 * np.cos(theta * 72.0)) * 0.5 + 0.5
    # Collagen dominates outer media/adventitia (blue), muscle dominates inner media (red-magenta)
    collagen_prob = np.clip(0.28 + 0.68 * rel_r + 0.35 * (lamellae - 0.5) + 0.14 * fine_wave, 0.0, 1.0)
    noise = rng.normal(0.0, 0.035, (th, tw)).astype(np.float32)
    collagen_prob = np.clip(collagen_prob + noise, 0.0, 1.0)

    # Masson's Trichrome palette: Blue collagen (44, 112, 186) vs Red/Magenta muscle (182, 58, 78)
    cr = 186 * (1 - collagen_prob) + 42 * collagen_prob
    cg = 58 * (1 - collagen_prob) + 118 * collagen_prob
    cb = 82 * (1 - collagen_prob) + 194 * collagen_prob

    # Subtle bright elastin lamina gaps
    elastin_line = np.clip((lamellae - 0.86) * 6.0, 0.0, 1.0) * (1.0 - rel_r * 0.5)
    cr = cr * (1 - elastin_line * 0.4) + 215 * (elastin_line * 0.4)
    cg = cg * (1 - elastin_line * 0.4) + 86 * (elastin_line * 0.4)
    cb = cb * (1 - elastin_line * 0.4) + 108 * (elastin_line * 0.4)

    tile[..., 0] = tile[..., 0] * (1 - wall_mask) + cr * wall_mask
    tile[..., 1] = tile[..., 1] * (1 - wall_mask) + cg * wall_mask
    tile[..., 2] = tile[..., 2] * (1 - wall_mask) + cb * wall_mask

    # Elongated dark smooth muscle nuclei aligned tangentially
    n_nuc = int(95 * wall_mask.mean())
    if n_nuc > 0:
        img = Image.fromarray(np.clip(tile, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(img)
        for _ in range(n_nuc):
            nx = int(rng.integers(4, tw - 5))
            ny = int(rng.integers(4, th - 5))
            if wall_mask[ny, nx] < 0.5:
                continue
            draw.ellipse((nx - 5, ny - 2, nx + 5, ny + 2), fill=(36, 28, 52))
        tile = np.asarray(img, dtype=np.float32)

    return np.clip(tile, 0, 255).astype(np.uint8)


def _make_tile_hdab(y0: int, x0: int, th: int, tw: int, full_h: int, full_w: int, rng: np.random.Generator) -> np.ndarray:
    """Synthesize an H-DAB immunohistochemistry slide (Ki-67-like brown positive nuclei vs blue negative)."""
    yy = np.linspace(y0 / full_h, (y0 + th) / full_h, th, endpoint=False)[:, None]
    xx = np.linspace(x0 / full_w, (x0 + tw) / full_w, tw, endpoint=False)[None, :]

    tile = np.full((th, tw, 3), [245, 246, 248], dtype=np.float32)
    rad = np.sqrt(((xx - 0.50) / 0.42) ** 2 + ((yy - 0.50) / 0.39) ** 2)
    ang = np.arctan2(yy - 0.50, xx - 0.50)
    mask = np.clip((1.0 + 0.07 * np.sin(4 * ang) - rad) * 20.0, 0.0, 1.0)
    if mask.max() < 0.02:
        return tile.astype(np.uint8)

    stroma = np.sin(xx * 65 + yy * 42) * 0.5 + 0.5 + rng.normal(0, 0.03, (th, tw)).astype(np.float32)
    stroma = np.clip(stroma, 0, 1)
    tile[..., 0] = tile[..., 0] * (1 - mask) + (212 - 14 * stroma) * mask
    tile[..., 1] = tile[..., 1] * (1 - mask) + (220 - 16 * stroma) * mask
    tile[..., 2] = tile[..., 2] * (1 - mask) + (234 - 12 * stroma) * mask

    hotspot = np.exp(-((xx - 0.45) ** 2 + (yy - 0.46) ** 2) / 0.018) + np.exp(-((xx - 0.62) ** 2 + (yy - 0.57) ** 2) / 0.014)
    hotspot = np.clip(hotspot, 0, 1)
    n_nuc = int((65 + 150 * hotspot.mean()) * mask.mean())
    if n_nuc > 0:
        img = Image.fromarray(np.clip(tile, 0, 255).astype(np.uint8))
        draw = ImageDraw.Draw(img)
        for _ in range(n_nuc):
            nx = int(rng.integers(3, tw - 4))
            ny = int(rng.integers(3, th - 4))
            if mask[ny, nx] < 0.4:
                continue
            r = int(rng.integers(3, 6))
            is_dab = rng.random() < (0.12 + 0.68 * hotspot[ny, nx])
            if is_dab:
                col = (int(rng.integers(108, 148)), int(rng.integers(58, 86)), int(rng.integers(24, 46)))
            else:
                col = (int(rng.integers(72, 108)), int(rng.integers(96, 134)), int(rng.integers(164, 202)))
            draw.ellipse((nx - r, ny - r, nx + r, ny + r), fill=col)
        tile = np.asarray(img, dtype=np.float32)

    return np.clip(tile, 0, 255).astype(np.uint8)


def _create_label_image(fake_patient: str, fake_case_id: str, fake_dob: str, stain: str) -> np.ndarray:
    """Create a synthetic hospital slide label IFD image containing fake PII."""
    img = Image.new("RGB", (512, 256), color=(248, 248, 244))
    draw = ImageDraw.Draw(img)
    draw.rectangle((8, 8, 504, 248), outline=(40, 50, 70), width=3)
    draw.rectangle((8, 8, 504, 52), fill=(26, 62, 112))
    draw.text((22, 20), "CHU DIJON - ANATOMOPATHOLOGY (SYNTHETIC)", fill=(255, 255, 255))
    draw.text((22, 70), f"PATIENT : {fake_patient}", fill=(20, 20, 20))
    draw.text((22, 98), f"DOB     : {fake_dob}", fill=(20, 20, 20))
    draw.text((22, 126), f"CASE ID : {fake_case_id}", fill=(160, 25, 25))
    draw.text((22, 154), f"STAIN   : {stain}", fill=(20, 20, 20))
    # Synthetic barcode lines
    x = 22
    for i in range(44):
        w = 3 if i % 3 == 0 else (2 if i % 2 == 0 else 5)
        if i % 2 == 0:
            draw.rectangle((x, 190, x + w, 232), fill=(15, 15, 15))
        x += w + 4
    draw.text((310, 200), "SYNTHETIC PII DEMO", fill=(160, 25, 25))
    return np.asarray(img, dtype=np.uint8)


def _create_macro_image(thumb: np.ndarray, fake_case_id: str) -> np.ndarray:
    """Create a synthetic glass slide macro photograph with label attached."""
    img = Image.new("RGB", (640, 256), color=(224, 228, 232))
    draw = ImageDraw.Draw(img)
    # Frosted label area on left
    draw.rectangle((16, 20, 200, 236), fill=(248, 248, 244), outline=(140, 145, 155), width=2)
    draw.text((28, 42), "CHU LABEL", fill=(30, 30, 30))
    draw.text((28, 70), fake_case_id, fill=(160, 30, 30))
    draw.text((28, 100), "PII MACRO", fill=(160, 30, 30))
    for i in range(18):
        draw.rectangle((28 + i * 8, 140, 32 + i * 8, 195), fill=(20, 20, 20))
    # Glass slide body on right
    draw.rectangle((200, 20, 624, 236), fill=(238, 240, 244), outline=(150, 160, 175), width=2)
    t_img = Image.fromarray(thumb)
    t_img.thumbnail((360, 196), Image.Resampling.LANCZOS)
    ox = 200 + (424 - t_img.width) // 2
    oy = 20 + (216 - t_img.height) // 2
    img.paste(t_img, (ox, oy))
    return np.asarray(img, dtype=np.uint8)


def generate_pyramidal_wsi(
    *,
    out_path: Path,
    kind: str,  # 'he_breast' | 'masson_aorta' | 'hdab_ihc'
    width: int = 4096,
    height: int = 4096,
    tile_size: int = TILE_SIZE,
    include_pii_and_associated: bool = True,
    fake_patient: str = "SYNTH_DOE_Jane",
    fake_case_id: str = "CHU-2026-SYNTH-001",
    fake_dob: str = "1974-05-12",
    seed: int = 42,
) -> dict[str, object]:
    """Build a genuine multi-resolution pyramidal tiled TIFF slide on disk."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(seed)

    # Render base level into a memmapped/numpy array? Keep tile-friendly for benchmark sizes <= 8K
    # For smooth downsampling without excessive memory, build level 0 via tile strips
    full_img = np.empty((height, width, 3), dtype=np.uint8)
    for y0 in range(0, height, tile_size):
        th = min(tile_size, height - y0)
        for x0 in range(0, width, tile_size):
            tw = min(tile_size, width - x0)
            tile_rng = np.random.default_rng(seed + y0 * 10007 + x0)
            if kind == "masson_aorta":
                full_img[y0 : y0 + th, x0 : x0 + tw] = _make_tile_masson_aorta(y0, x0, th, tw, height, width, tile_rng)
            elif kind == "hdab_ihc":
                full_img[y0 : y0 + th, x0 : x0 + tw] = _make_tile_hdab(y0, x0, th, tw, height, width, tile_rng)
            else:
                full_img[y0 : y0 + th, x0 : x0 + tw] = _make_tile_he_breast(y0, x0, th, tw, height, width, tile_rng)

    stain_label = {
        "he_breast": "H&E",
        "masson_aorta": "Masson Trichrome",
        "hdab_ihc": "H-DAB (Ki-67)",
    }.get(kind, "H&E")

    # Build pyramid levels by 2x downsampling until <= 512px
    levels: list[np.ndarray] = [full_img]
    cur = full_img
    while max(cur.shape[0], cur.shape[1]) > 512:
        nxt = cur[::2, ::2]
        levels.append(np.ascontiguousarray(nxt))
        cur = nxt

    thumb = levels[-1]

    if include_pii_and_associated:
        desc = json.dumps(
            {
                "case_id": fake_case_id,
                "accession_number": f"ACC-{fake_case_id}",
                "patient_name": fake_patient,
                "patient_dob": fake_dob,
                "hospital": "CHU Dijon Bourgogne (SYNTHETIC DEMO)",
                "pathologist": "Dr. Synthetic Example",
                "stain": stain_label,
                "mpp_x": 0.25,
                "mpp_y": 0.25,
            },
            separators=(",", ":"),
        )
        extratags_kwargs = {
            "description": desc,
            "software": "ScannerVendor v4.2 (SYNTHETIC)",
        }
    else:
        desc = json.dumps(
            {
                "ANONYMIZED": "true",
                "stain": stain_label,
                "mpp_x": 0.25,
                "mpp_y": 0.25,
            },
            separators=(",", ":"),
        )
        extratags_kwargs = {
            "description": desc,
            "metadata": None,
            "datetime": False,
            "software": "",
        }

    with tifffile.TiffWriter(str(out_path), bigtiff=(width * height * 3 > 100_000_000)) as tw_file:
        for idx, lvl in enumerate(levels):
            lh, lw = lvl.shape[:2]
            use_tile = (tile_size, tile_size) if (lh >= tile_size and lw >= tile_size) else None
            if idx == 0:
                tw_file.write(
                    lvl,
                    photometric="rgb",
                    tile=use_tile,
                    compression="jpeg",
                    compressionargs={"level": 88},
                    **extratags_kwargs,
                )
            else:
                tw_file.write(
                    lvl,
                    subfiletype=1,
                    photometric="rgb",
                    tile=use_tile,
                    compression="jpeg",
                    compressionargs={"level": 88},
                    metadata=None,
                    datetime=False,
                    software="",
                )

        if include_pii_and_associated:
            label_img = _create_label_image(fake_patient, fake_case_id, fake_dob, stain_label)
            macro_img = _create_macro_image(thumb, fake_case_id)
            tw_file.write(
                label_img,
                photometric="rgb",
                compression="jpeg",
                compressionargs={"level": 85},
                description=f"associated=label;patient={fake_patient};case_id={fake_case_id}",
                metadata=None,
            )
            tw_file.write(
                macro_img,
                photometric="rgb",
                compression="jpeg",
                compressionargs={"level": 85},
                description=f"associated=macro;case_id={fake_case_id}",
                metadata=None,
            )

    return {
        "path": out_path,
        "width": width,
        "height": height,
        "levels": len(levels),
        "tile_size": tile_size,
        "file_size_bytes": out_path.stat().st_size,
        "has_label": include_pii_and_associated,
        "has_macro": include_pii_and_associated,
        "stain": stain_label,
    }
