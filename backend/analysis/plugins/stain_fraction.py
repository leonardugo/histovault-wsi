"""Stain fraction plugin (collagen, elastin, or DAB area fraction inside tissue)."""
from __future__ import annotations

from typing import Any

import numpy as np
from skimage import color, filters, morphology

from backend.processing.classical import STAIN_MATRICES, _normalize_rows, _rgb_to_od

PLUGIN_SPEC = {
    "name": "stain_fraction",
    "label": "Collagen / Stain Fraction",
    "description": "Quantifies the area fraction of a target histological component (e.g. blue collagen in Masson Trichrome, elastin in VVG, DAB in IHC) relative to foreground tissue.",
    "stains": ["Masson Trichrome", "H-DAB", "H&E", "VVG-Elastic", "PAS"],
    "parameters": [
        {"name": "stain", "label": "Stain Matrix", "type": "select", "options": ["Masson Trichrome", "H-DAB", "H&E", "VVG-Elastic", "PAS"], "default": "Masson Trichrome"},
        {"name": "target_channel", "label": "Channel Index (0-2)", "type": "int", "default": 2, "min": 0, "max": 2},
        {"name": "threshold", "label": "OD Threshold", "type": "float", "default": 0.28, "min": 0.05, "max": 1.2, "step": 0.02},
    ],
}


def run(rgb: np.ndarray, mpp_x: float, mpp_y: float, params: dict[str, Any]) -> dict[str, Any]:
    stain = str(params.get("stain", "Masson Trichrome"))
    ch_idx = max(0, min(int(params.get("target_channel", 2)), 2))
    thr = float(params.get("threshold", 0.28))

    hsv = color.rgb2hsv(rgb)
    gray = color.rgb2gray(rgb)
    tissue_mask = (hsv[..., 1] > 0.08) | (gray < 0.86)
    tissue_mask = morphology.remove_small_objects(tissue_mask, max_size=99)

    if stain == "Masson Trichrome" and ch_idx == 2:
        # Robust blue-collagen detection in HSV hue space combined with saturation
        hue = hsv[..., 0]
        sat = hsv[..., 1]
        pos_mask = tissue_mask & (hue > 0.50) & (hue < 0.72) & (sat > max(0.18, thr * 0.65))
        comp_name = "Collagen (Blue)"
    else:
        spec = STAIN_MATRICES.get(stain, STAIN_MATRICES["Masson Trichrome"])
        mat = _normalize_rows(spec["matrix"])
        od = _rgb_to_od(rgb, io=240.0)
        conc = np.maximum(od @ np.linalg.inv(mat), 0.0)
        pos_mask = tissue_mask & (conc[..., ch_idx] > thr)
        comp_name = spec["names"][ch_idx]

    tissue_px = max(int(tissue_mask.sum()), 1)
    pos_px = int(pos_mask.sum())
    fraction_pct = (pos_px / tissue_px) * 100.0
    px_area_um2 = mpp_x * mpp_y

    overlay = rgb.astype(np.float32).copy()
    overlay[~tissue_mask] = overlay[~tissue_mask] * 0.88 + 20.0
    overlay[pos_mask] = overlay[pos_mask] * 0.28 + np.array([56.0, 189.0, 248.0]) * 0.72

    return {
        "metrics": {
            "target_component": comp_name,
            "stain_fraction_pct": round(fraction_pct, 2),
            "positive_area_mm2": round((pos_px * px_area_um2) / 1e6, 4),
            "tissue_area_mm2": round((tissue_px * px_area_um2) / 1e6, 4),
        },
        "overlay_rgb": np.clip(overlay, 0, 255).astype(np.uint8),
        "notes": f"Measured {comp_name} area relative to foreground tissue area.",
    }
