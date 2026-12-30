"""Fibre orientation & anisotropy analysis plugin via 2D structure tensor."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import gaussian_filter, sobel
from skimage import color, morphology

PLUGIN_SPEC = {
    "name": "fibre_orientation",
    "label": "Fibre Orientation & Coherence",
    "description": "Computes local collagen/elastin fibre dominant angle, orientation histogram, and structural coherence index (0 = isotropic, 1 = perfectly aligned) via 2D structure tensor.",
    "stains": ["Any (stain-agnostic)"],
    "parameters": [
        {"name": "sigma", "label": "Tensor Smoothing (σ)", "type": "float", "default": 2.5, "min": 1.0, "max": 8.0, "step": 0.5},
    ],
}


def run(rgb: np.ndarray, mpp_x: float, mpp_y: float, params: dict[str, Any]) -> dict[str, Any]:
    sigma = float(params.get("sigma", 2.5))
    hsv = color.rgb2hsv(rgb)
    gray = color.rgb2gray(rgb)
    tissue_mask = (hsv[..., 1] > 0.08) | (gray < 0.86)
    tissue_mask = morphology.remove_small_objects(tissue_mask, max_size=99)

    gx = sobel(gray, axis=1)
    gy = sobel(gray, axis=0)
    jxx = gaussian_filter(gx * gx, sigma=sigma)
    jyy = gaussian_filter(gy * gy, sigma=sigma)
    jxy = gaussian_filter(gx * gy, sigma=sigma)

    # Local fibre direction is perpendicular to intensity gradient
    theta_grad = 0.5 * np.arctan2(2.0 * jxy, jxx - jyy)
    theta_fibre = (theta_grad + np.pi / 2.0) % np.pi  # [0, pi)
    coherence_map = np.sqrt((jxx - jyy) ** 2 + 4.0 * jxy**2) / np.maximum(jxx + jyy, 1e-8)

    valid = tissue_mask & ((jxx + jyy) > np.percentile(jxx + jyy, 35))
    angles = theta_fibre[valid]
    weights = coherence_map[valid]

    if angles.size < 32:
        return {
            "metrics": {"dominant_angle_deg": 0.0, "coherence_index": 0.0, "anisotropy_label": "insufficient_signal"},
            "overlay_rgb": rgb.copy(),
            "notes": "Insufficient tissue gradient energy in ROI.",
        }

    # Axial circular mean (doubled-angle representation for undirected fibres)
    cos2 = float(np.average(np.cos(2.0 * angles), weights=weights + 1e-6))
    sin2 = float(np.average(np.sin(2.0 * angles), weights=weights + 1e-6))
    dom_deg = float((0.5 * np.degrees(np.arctan2(sin2, cos2))) % 180.0)
    coherence = float(np.clip(np.hypot(cos2, sin2), 0.0, 1.0))

    hist, bin_edges = np.histogram(np.degrees(angles), bins=12, range=(0.0, 180.0), weights=weights)
    hist_norm = [round(float(v / max(hist.sum(), 1e-6)), 3) for v in hist]

    # Hue-coded orientation overlay weighted by local coherence
    h_map = theta_fibre / np.pi
    s_map = np.clip(coherence_map * 1.4, 0.0, 1.0)
    v_map = np.ones_like(h_map) * 0.92
    ori_rgb = color.hsv2rgb(np.stack([h_map, s_map, v_map], axis=-1)) * 255.0
    overlay = rgb.astype(np.float32).copy()
    overlay[valid] = overlay[valid] * 0.40 + ori_rgb[valid] * 0.60

    label = "Highly aligned" if coherence > 0.65 else ("Moderately aligned" if coherence > 0.35 else "Isotropic / disordered")
    return {
        "metrics": {
            "dominant_angle_deg": round(dom_deg, 1),
            "coherence_index": round(coherence, 3),
            "anisotropy_label": label,
            "mean_local_coherence": round(float(weights.mean()), 3),
            "orientation_histogram_12bin": hist_norm,
        },
        "overlay_rgb": np.clip(overlay, 0, 255).astype(np.uint8),
        "notes": "Color encodes fibre orientation (0°–180°); saturation encodes structural coherence.",
    }
