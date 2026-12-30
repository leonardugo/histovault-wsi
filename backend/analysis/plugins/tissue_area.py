"""Tissue area segmentation & quantitative morphometry plugin."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import binary_fill_holes
from skimage import color, filters, morphology


PLUGIN_SPEC = {
    "name": "tissue_area",
    "label": "Tissue Area & Coverage",
    "description": "Separates foreground histological tissue from glass background using HSV saturation + Otsu optical density thresholding.",
    "stains": ["Any (stain-agnostic)"],
    "parameters": [
        {"name": "min_object_px", "label": "Min Object (px)", "type": "int", "default": 120, "min": 10, "max": 5000},
    ],
}


def run(rgb: np.ndarray, mpp_x: float, mpp_y: float, params: dict[str, Any]) -> dict[str, Any]:
    h, w, _ = rgb.shape
    min_obj = int(params.get("min_object_px", 120))
    hsv = color.rgb2hsv(rgb)
    sat = hsv[..., 1]
    gray = color.rgb2gray(rgb)

    # Combine saturation + darkness for robust brightfield glass background rejection
    sat_thr = max(0.06, float(filters.threshold_otsu(sat)) * 0.65)
    mask = (sat > sat_thr) | (gray < 0.86)
    mask = morphology.remove_small_objects(mask, max_size=max(min_obj - 1, 1))
    mask = morphology.closing(mask, morphology.disk(3))
    mask = binary_fill_holes(mask)

    px_area_um2 = mpp_x * mpp_y
    roi_area_mm2 = (h * w * px_area_um2) / 1e6
    tissue_px = int(mask.sum())
    tissue_area_mm2 = (tissue_px * px_area_um2) / 1e6
    coverage_pct = (tissue_px / max(h * w, 1)) * 100.0

    # Render contour overlay in surgical teal
    overlay = rgb.astype(np.float32).copy()
    overlay[mask] = overlay[mask] * 0.72 + np.array([20.0, 184.0, 166.0]) * 0.28
    edges = mask ^ morphology.erosion(mask, morphology.disk(2))
    overlay[edges] = [13.0, 214.0, 188.0]

    return {
        "metrics": {
            "tissue_area_mm2": round(tissue_area_mm2, 4),
            "roi_area_mm2": round(roi_area_mm2, 4),
            "tissue_coverage_pct": round(coverage_pct, 2),
            "tissue_pixels": tissue_px,
            "background_pct": round(100.0 - coverage_pct, 2),
        },
        "overlay_rgb": np.clip(overlay, 0, 255).astype(np.uint8),
        "notes": "Compatible with any brightfield stain (H&E, Trichrome, PAS, IHC).",
    }
