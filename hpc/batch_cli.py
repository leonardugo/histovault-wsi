"""Headless CLI for containerized HPC batch analysis (CCuB / MesoBFC / Slurm).

Accepts ONLY anonymized/pseudonymized pyramidal WSIs, verifies zero PII tags before
executing quantitative analysis plugins lazily tile-by-tile, and outputs JSON results.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from backend.analysis.registry import run_plugin
from backend.security.anonymizer import inspect_wsi_pii, sha256_file
from backend.wsi.reader import LazyWSIReader


def main() -> int:
    parser = argparse.ArgumentParser(description="HistoVault WSI Headless HPC Batch Analyzer")
    parser.add_argument("--input", required=True, help="Path to anonymized pyramidal WSI (.tif/.tiff/.svs)")
    parser.add_argument("--output", required=True, help="Path to output JSON report")
    parser.add_argument("--plugins", nargs="+", default=["tissue_area", "nuclei_count", "stain_fraction"])
    parser.add_argument("--level", type=int, default=1, help="Pyramid level to analyze lazily (default 1)")
    parser.add_argument("--mpp", type=float, default=0.25, help="Base level-0 pixel size in µm/px")
    parser.add_argument("--allow-unverified", action="store_true", help="Skip PII refusal guard (synthetic dev only)")
    args = parser.parse_args()

    wsi_path = Path(args.input)
    if not wsi_path.exists():
        print(f"ERROR: Input slide not found: {wsi_path}", file=sys.stderr)
        return 2

    pii_check = inspect_wsi_pii(wsi_path)
    if pii_check["pii_detected"] and not args.allow_unverified:
        print(
            "REFUSED: Input WSI contains potential PII tags or label/macro IFDs. "
            "Non-HDS HPC clusters (CCuB/MesoBFC) must receive ONLY anonymized WSIs.",
            file=sys.stderr,
        )
        return 3

    reader = LazyWSIReader(wsi_path)
    try:
        lvl = max(0, min(args.level, reader.level_count - 1))
        info = reader.levels_info[lvl]
        eff_mpp = args.mpp * info["downsample"]
        roi_w = min(info["width"], 2048)
        roi_h = min(info["height"], 2048)
        x0 = max(0, (info["width"] - roi_w) // 2)
        y0 = max(0, (info["height"] - roi_h) // 2)
        rgb = reader.read_region_rgb(x0, y0, roi_w, roi_h, level=lvl)

        plugin_results = {}
        for pname in args.plugins:
            res = run_plugin(pname, rgb, eff_mpp, eff_mpp, params={}, encode_overlay=False)
            plugin_results[pname] = {
                "metrics": res["metrics"],
                "execution_ms": res["execution_ms"],
                "notes": res["notes"],
            }

        report = {
            "slide_file": wsi_path.name,
            "sha256": sha256_file(wsi_path),
            "pii_verified_clean": not pii_check["pii_detected"],
            "analyzed_level": lvl,
            "roi_shape": [roi_w, roi_h],
            "effective_mpp": eff_mpp,
            "dimensions_level0": [reader.width, reader.height],
            "results": plugin_results,
        }
    finally:
        reader.close()

    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(f"OK: Wrote {out_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
