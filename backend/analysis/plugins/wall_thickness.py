"""Vessel / tissue wall thickness estimation plugin via Euclidean distance transform & medial axis."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import binary_fill_holes, distance_transform_edt
from skimage import color, morphology

PLUGIN_SPEC = {
    "name": "wall_thickness",
    "label": "Wall Thickness (Medial Axis)",
    "description": "Computes local tissue/vessel wall thickness distribution in micrometers (µm) along the skeleton medial axis (ideal for ascending aorta wall histology).",
    "stains": ["Any (stain-agnostic)"],
    "parameters": [
        {"name": "min_object_px", "label": "Min Tissue Block (px)", "type": "int", "default": 400, "min": 50, "max": 5000},
    ],
}


def run(rgb: np.ndarray, mpp_x: float, mpp_y: float, params: dict[str, Any]) -> dict[str, Any]:
    min_obj = int(params.get("min_object_px", 400))
    hsv = color.rgb2hsv(rgb)
    gray = color.rgb2gray(rgb)
    mask = (hsv[..., 1] > 0.10) | (gray < 0.85)
    mask = morphology.remove_small_objects(mask, max_size=max(min_obj - 1, 1))
    mask = morphology.closing(mask, morphology.disk(4))
    mask = binary_fill_holes(mask)

    if mask.sum() < 100:
        return {
            "metrics": {"mean_thickness_um": 0.0, "median_thickness_um": 0.0, "p95_thickness_um": 0.0, "samples": 0},
            "overlay_rgb": rgb.copy(),
            "notes": "No contiguous tissue wall detected in selected ROI.",
        }

    dist_px = distance_transform_edt(mask)
    skel = morphology.skeletonize(mask)
    avg_mpp = 0.5 * (mpp_x + mpp_y)
    # Full thickness ≈ 2 * distance to nearest wall boundary
    thickness_um = dist_px[skel] * 2.0 * avg_mpp
    if thickness_um.size == 0:
        thickness_um = dist_px[mask] * 2.0 * avg_mpp

    # Colorize thickness heatmap inside mask + crisp medial axis line
    max_d = max(float(dist_px.max()), 1e-6)
    norm_d = np.clip(dist_px / max_d, 0.0, 1.0)
    overlay = rgb.astype(np.float32).copy()
    heat = np.stack(
        [
            norm_d * 245.0,
            (1.0 - np.abs(norm_d - 0.5) * 2.0) * 190.0 + 40.0,
            (1.0 - norm_d) * 220.0,
        ],
        axis=-1,
    )
    overlay[mask] = overlay[mask] * 0.45 + heat[mask] * 0.55
    skel_thick = morphology.dilation(skel, morphology.disk(1))
    overlay[skel_thick] = [255.0, 255.0, 255.0]

    return {
        "metrics": {
            "mean_thickness_um": round(float(thickness_um.mean()), 1),
            "median_thickness_um": round(float(np.median(thickness_um)), 1),
            "min_thickness_um": round(float(np.percentile(thickness_um, 5)), 1),
            "max_thickness_um": round(float(np.percentile(thickness_um, 95)), 1),
            "medial_axis_points": int(thickness_um.size),
        },
        "overlay_rgb": np.clip(overlay, 0, 255).astype(np.uint8),
        "notes": "White line shows medial axis; color encodes local wall diameter in µm.",
    }
