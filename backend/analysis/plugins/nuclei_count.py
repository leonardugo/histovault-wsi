"""Nuclei counting, density & morphology plugin (color deconvolution + watershed)."""
from __future__ import annotations

from typing import Any

import numpy as np
from scipy.ndimage import distance_transform_edt, gaussian_filter
from skimage import feature, measure, morphology, segmentation

from backend.processing.classical import STAIN_MATRICES, _normalize_rows, _rgb_to_od

PLUGIN_SPEC = {
    "name": "nuclei_count",
    "label": "Nuclei Count & Density",
    "description": "Classical hematoxylin deconvolution, adaptive thresholding, and distance-transform watershed segmentation. Plug-in interface supports replacing the mask step with StarDist/Cellpose.",
    "stains": ["H&E", "H-DAB", "Masson Trichrome", "PAS"],
    "parameters": [
        {"name": "stain", "label": "Stain Matrix", "type": "select", "options": ["H&E", "H-DAB", "Masson Trichrome", "PAS"], "default": "H&E"},
        {"name": "od_threshold", "label": "OD Threshold", "type": "float", "default": 0.36, "min": 0.1, "max": 1.2, "step": 0.02},
        {"name": "min_area_px", "label": "Min Nucleus (px²)", "type": "int", "default": 12, "min": 4, "max": 200},
    ],
}


def run(rgb: np.ndarray, mpp_x: float, mpp_y: float, params: dict[str, Any]) -> dict[str, Any]:
    h, w, _ = rgb.shape
    stain = str(params.get("stain", "H&E"))
    od_thr = float(params.get("od_threshold", 0.36))
    min_area = int(params.get("min_area_px", 12))

    spec = STAIN_MATRICES.get(stain, STAIN_MATRICES["H&E"])
    mat = _normalize_rows(spec["matrix"])
    inv_mat = np.linalg.inv(mat)
    od = _rgb_to_od(rgb, io=240.0)
    conc = np.maximum(od @ inv_mat, 0.0)
    hema = gaussian_filter(conc[..., 0], sigma=0.8)

    # For H-DAB, also measure DAB-positive brown nuclei separately
    dab_pos_count = 0
    if stain == "H-DAB":
        dab = gaussian_filter(conc[..., 1], sigma=0.8)
        nuc_signal = np.maximum(hema, dab * 0.95)
        dab_mask = dab > od_thr * 0.85
    else:
        nuc_signal = hema
        dab_mask = None

    binary = nuc_signal > od_thr
    binary = morphology.remove_small_objects(binary, max_size=max(min_area - 1, 1))
    binary = morphology.opening(binary, morphology.disk(1))

    # Distance-transform watershed to split touching nuclei
    dist = distance_transform_edt(binary)
    coords = feature.peak_local_max(dist, min_distance=4, labels=binary)
    markers = np.zeros_like(binary, dtype=np.int32)
    for idx, (ry, rx) in enumerate(coords, start=1):
        markers[ry, rx] = idx
    if len(coords) > 0:
        labels = segmentation.watershed(-dist, markers, mask=binary)
    else:
        labels = measure.label(binary)

    props = [p for p in measure.regionprops(labels) if min_area <= p.area <= 900]
    px_area_um2 = mpp_x * mpp_y
    roi_area_mm2 = (h * w * px_area_um2) / 1e6
    count = len(props)
    density = count / max(roi_area_mm2, 1e-6)
    mean_area_um2 = float(np.mean([p.area * px_area_um2 for p in props])) if props else 0.0

    # Overlay segmented nuclei outlines in vivid amber/gold (or brown/teal for H-DAB)
    overlay = rgb.astype(np.float32).copy()
    for p in props:
        ys, xs = p.coords[:, 0], p.coords[:, 1]
        is_dab = False
        if dab_mask is not None and dab_mask[ys, xs].mean() > 0.35:
            is_dab = True
            dab_pos_count += 1
        color_rgb = np.array([239.0, 68.0, 68.0]) if is_dab else np.array([20.0, 184.0, 166.0])
        overlay[ys, xs] = overlay[ys, xs] * 0.35 + color_rgb * 0.65

    metrics: dict[str, Any] = {
        "nuclei_count": count,
        "nuclei_density_per_mm2": round(density, 1),
        "mean_nucleus_area_um2": round(mean_area_um2, 2),
        "roi_area_mm2": round(roi_area_mm2, 4),
    }
    if stain == "H-DAB":
        metrics["dab_positive_nuclei"] = dab_pos_count
        metrics["ki67_positivity_pct"] = round((dab_pos_count / max(count, 1)) * 100.0, 2)

    return {
        "metrics": metrics,
        "overlay_rgb": np.clip(overlay, 0, 255).astype(np.uint8),
        "notes": "Plugin adapter supports optional StarDist/Cellpose deep-learning segmentation drop-in.",
    }
