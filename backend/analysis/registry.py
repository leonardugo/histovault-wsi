"""Plugin registry for automatic quantitative histology parameter extraction."""
from __future__ import annotations

import base64
import io
import time
from typing import Any, Callable

import numpy as np
from PIL import Image

from backend.analysis.plugins import (
    dl_nuclei_adapter,
    fibre_orientation,
    nuclei_count,
    stain_fraction,
    tissue_area,
    wall_thickness,
)

PluginFn = Callable[[np.ndarray, float, float, dict[str, Any]], dict[str, Any]]

PLUGINS: dict[str, tuple[dict[str, Any], PluginFn]] = {
    "tissue_area": (tissue_area.PLUGIN_SPEC, tissue_area.run),
    "nuclei_count": (nuclei_count.PLUGIN_SPEC, nuclei_count.run),
    "dl_nuclei_adapter": (dl_nuclei_adapter.PLUGIN_SPEC, dl_nuclei_adapter.run),
    "stain_fraction": (stain_fraction.PLUGIN_SPEC, stain_fraction.run),
    "wall_thickness": (wall_thickness.PLUGIN_SPEC, wall_thickness.run),
    "fibre_orientation": (fibre_orientation.PLUGIN_SPEC, fibre_orientation.run),
}


def list_plugins() -> list[dict[str, Any]]:
    return [spec for spec, _fn in PLUGINS.values()]


def run_plugin(
    plugin_name: str,
    rgb: np.ndarray,
    mpp_x: float,
    mpp_y: float,
    params: dict[str, Any] | None = None,
    encode_overlay: bool = True,
) -> dict[str, Any]:
    if plugin_name not in PLUGINS:
        raise KeyError(f"Unknown analysis plugin '{plugin_name}'")
    spec, fn = PLUGINS[plugin_name]
    t0 = time.perf_counter()
    res = fn(rgb, mpp_x, mpp_y, params or {})
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    overlay_b64: str | None = None
    if encode_overlay and "overlay_rgb" in res:
        buf = io.BytesIO()
        Image.fromarray(res["overlay_rgb"]).save(buf, format="JPEG", quality=88)
        overlay_b64 = base64.b64encode(buf.getvalue()).decode("ascii")

    return {
        "plugin": spec["name"],
        "label": spec["label"],
        "metrics": res["metrics"],
        "notes": res.get("notes", ""),
        "execution_ms": round(elapsed_ms, 2),
        "overlay_jpeg_b64": overlay_b64,
    }
