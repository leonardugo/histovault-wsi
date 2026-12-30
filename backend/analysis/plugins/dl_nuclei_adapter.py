"""Optional StarDist / Cellpose deep-learning nuclei segmentation adapter plugin.

Demonstrates the extensible plug-in architecture requested in Proposal §5.2:
- If `stardist` or `cellpose` is installed in the runtime (e.g. GPU container on CCuB / MesoBFC),
  this plugin runs the pre-trained model directly on the lazy ROI crop.
- When neither heavy DL dependency is installed (CPU-only prototype), it transparently reports
  the detected backend status and executes the calibrated classical watershed baseline so the
  API contract, batch pipeline, and UI work consistently without breaking.
"""
from __future__ import annotations

from typing import Any

import numpy as np

from backend.analysis.plugins import nuclei_count as classical_nuclei

PLUGIN_SPEC = {
    "name": "dl_nuclei_adapter",
    "label": "DL Nuclei Adapter (StarDist / Cellpose)",
    "description": "Extensible deep-learning segmentation adapter: automatically invokes StarDist or Cellpose when installed (e.g. GPU HPC), or falls back transparently to calibrated watershed baseline.",
    "stains": ["H&E", "H-DAB", "Any brightfield"],
    "parameters": [
        {
            "name": "engine",
            "label": "Preferred Engine",
            "type": "select",
            "options": ["auto", "stardist", "cellpose", "classical_fallback"],
            "default": "auto",
        },
        {
            "name": "stain",
            "label": "Stain Matrix",
            "type": "select",
            "options": ["H&E", "H-DAB", "Masson Trichrome", "PAS"],
            "default": "H&E",
        },
        {
            "name": "prob_threshold",
            "label": "Probability / OD Threshold",
            "type": "float",
            "default": 0.42,
            "min": 0.1,
            "max": 0.95,
            "step": 0.02,
        },
    ],
}


def detect_dl_backends() -> dict[str, bool]:
    available = {"stardist": False, "cellpose": False}
    try:
        import stardist  # type: ignore  # noqa: F401
        available["stardist"] = True
    except ImportError:
        pass
    try:
        import cellpose  # type: ignore  # noqa: F401
        available["cellpose"] = True
    except ImportError:
        pass
    return available


def _run_stardist(rgb: np.ndarray, prob_thr: float) -> np.ndarray:
    from stardist.models import StarDist2D  # type: ignore
    from csbdeep.utils import normalize  # type: ignore

    model = StarDist2D.from_pretrained("2D_versatile_he")
    img_norm = normalize(rgb, 1, 99.8, axis=(0, 1))
    labels, _details = model.predict_instances(img_norm, prob_thresh=prob_thr)
    return labels


def _run_cellpose(rgb: np.ndarray) -> np.ndarray:
    from cellpose import models  # type: ignore

    model = models.CellposeModel(model_type="nuclei")
    masks, _flows, _styles = model.eval(rgb, diameter=None, channels=[0, 0])
    return masks


def run(rgb: np.ndarray, mpp_x: float, mpp_y: float, params: dict[str, Any]) -> dict[str, Any]:
    h, w, _ = rgb.shape
    preferred = str(params.get("engine", "auto"))
    stain = str(params.get("stain", "H&E"))
    prob_thr = float(params.get("prob_threshold", 0.42))
    backends = detect_dl_backends()

    chosen = "classical_fallback"
    if preferred in ("auto", "stardist") and backends["stardist"]:
        chosen = "stardist"
    elif preferred in ("auto", "cellpose") and backends["cellpose"]:
        chosen = "cellpose"

    if chosen in ("stardist", "cellpose"):
        from skimage import measure

        labels = _run_stardist(rgb, prob_thr) if chosen == "stardist" else _run_cellpose(rgb)
        props = [p for p in measure.regionprops(labels) if p.area >= 8]
        px_area_um2 = mpp_x * mpp_y
        roi_area_mm2 = (h * w * px_area_um2) / 1e6
        count = len(props)
        overlay = rgb.astype(np.float32).copy()
        for p in props:
            ys, xs = p.coords[:, 0], p.coords[:, 1]
            overlay[ys, xs] = overlay[ys, xs] * 0.35 + np.array([56.0, 189.0, 248.0]) * 0.65
        return {
            "metrics": {
                "engine_used": chosen,
                "stardist_installed": backends["stardist"],
                "cellpose_installed": backends["cellpose"],
                "nuclei_count": count,
                "nuclei_density_per_mm2": round(count / max(roi_area_mm2, 1e-6), 1),
                "mean_nucleus_area_um2": round(float(np.mean([p.area * px_area_um2 for p in props])) if props else 0.0, 2),
                "roi_area_mm2": round(roi_area_mm2, 4),
            },
            "overlay_rgb": np.clip(overlay, 0, 255).astype(np.uint8),
            "notes": f"Executed pre-trained {chosen} deep-learning model on lazy ROI crop.",
        }

    # Transparent calibrated fallback keeping identical output schema
    fallback = classical_nuclei.run(rgb, mpp_x, mpp_y, {"stain": stain, "od_threshold": min(max(prob_thr, 0.2), 0.85)})
    fallback["metrics"] = {
        "engine_used": "classical_watershed_fallback",
        "stardist_installed": backends["stardist"],
        "cellpose_installed": backends["cellpose"],
        **fallback["metrics"],
    }
    fallback["notes"] = (
        "StarDist/Cellpose not installed in this CPU environment — ran calibrated watershed fallback. "
        "Install `stardist` or `cellpose` on GPU/HPC to switch automatically without code changes."
    )
    return fallback
