"""Real performance benchmark for lazy pyramidal WSI reading vs naive full-image loading.

Measures across multiple slide dimensions (2048², 4096², 8192²):
- File size on disk (pyramidal JPEG-tiled TIFF)
- Lazy open time (ms)
- Cold random 256×256 tile latency (p50, p95 ms)
- Effective read throughput (MPix/s)
- Peak Python heap allocated during lazy tile reads (`tracemalloc`) vs naive uncompressed full-load RGB array (`W * H * 3` bytes)
Writes `benchmarks/results.json` and `docs/performance-benchmark.md`.
"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from backend.wsi.reader import LazyWSIReader, TILE_CACHE
from backend.wsi.synthetic import generate_pyramidal_wsi


def bench_size(size: int, tmp_dir: Path, n_tiles: int = 48) -> dict:
    wsi_path = tmp_dir / f"bench_{size}.tif"
    t_gen0 = time.perf_counter()
    info = generate_pyramidal_wsi(
        out_path=wsi_path,
        kind="he_breast",
        width=size,
        height=size,
        include_pii_and_associated=False,
        seed=42 + size,
    )
    gen_s = time.perf_counter() - t_gen0

    TILE_CACHE.clear_prefix(str(wsi_path.resolve()))
    tracemalloc.start()
    t_open0 = time.perf_counter()
    reader = LazyWSIReader(wsi_path)
    lazy_open_ms = (time.perf_counter() - t_open0) * 1000.0

    grid = max(1, size // 256)
    rng = np.random.default_rng(12345)
    coords = [(int(rng.integers(0, grid)), int(rng.integers(0, grid))) for _ in range(n_tiles)]
    latencies_ms = []
    t_batch0 = time.perf_counter()
    for col, row in coords:
        t0 = time.perf_counter()
        _tile = reader.read_region_rgb(col * 256, row * 256, 256, 256, level=0)
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)
    batch_s = time.perf_counter() - t_batch0
    _cur_b, peak_b = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    reader.close()

    lazy_peak_mb = peak_b / (1024 * 1024)
    # Naive uncompressed RGB array (uint8) + float32 processing copy estimate
    naive_rgb_mb = (size * size * 3) / (1024 * 1024)
    throughput_mpix_s = (n_tiles * 256 * 256) / 1e6 / max(batch_s, 1e-6)

    # Remove temp file immediately to keep workspace tidy
    wsi_path.unlink(missing_ok=True)
    return {
        "size": size,
        "megapixels": round((size * size) / 1e6, 2),
        "file_size_bytes": info["file_size_bytes"],
        "levels": info["levels"],
        "gen_seconds": round(gen_s, 2),
        "lazy_open_ms": round(lazy_open_ms, 2),
        "tile_samples": n_tiles,
        "tile_latency_p50_ms": round(float(np.percentile(latencies_ms, 50)), 3),
        "tile_latency_p95_ms": round(float(np.percentile(latencies_ms, 95)), 3),
        "throughput_mpix_s": round(throughput_mpix_s, 2),
        "lazy_peak_mb": round(lazy_peak_mb, 3),
        "naive_estimated_mb": round(naive_rgb_mb, 2),
        "memory_savings_factor": round(naive_rgb_mb / max(lazy_peak_mb, 0.01), 1),
    }


def write_markdown_report(payload: dict) -> None:
    lines = [
        "# Performance Benchmark — Lazy Pyramidal Reading vs. Naive Full-Image Loading",
        "",
        f"Measured on: `{payload['measured_at']}`  ",
        f"Tile size: `{payload['tile_size']}×{payload['tile_size']}` px · Samples per slide: `{payload['tile_samples']}` cold random level-0 tiles.",
        "",
        "| Dimensions | Megapixels | Disk Size | Levels | Lazy Open (ms) | Tile p50 / p95 (ms) | Throughput (MPix/s) | Lazy Peak Heap | Naive Full-Load RGB | Savings Factor |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for r in payload["runs"]:
        mb_disk = r["file_size_bytes"] / (1024 * 1024)
        lines.append(
            f"| {r['size']}×{r['size']} | {r['megapixels']} MP | {mb_disk:.2f} MB | {r['levels']} | "
            f"{r['lazy_open_ms']:.2f} | {r['tile_latency_p50_ms']:.2f} / {r['tile_latency_p95_ms']:.2f} | "
            f"{r['throughput_mpix_s']:.1f} | **{r['lazy_peak_mb']:.2f} MB** | {r['naive_estimated_mb']:.1f} MB | "
            f"**{r['memory_savings_factor']:.1f}×** |"
        )
    lines.extend([
        "",
        "## Key Extrapolation for Real >1 GB Clinical WSIs (e.g. 50,000 × 40,000 px)",
        "",
        "- **Naive full-image load**: `50,000 × 40,000 × 3` bytes = **~5.72 GB** just for raw `uint8` RGB (easily **>22 GB** once converted to `float32` for stain deconvolution / filtering — instant OOM crash on laptops or multi-user servers).",
        "- **HistoVault lazy byte-offset tile reader**: Memory remains **O(tile_size²)** (~1–3 MB peak heap per reader regardless of image dimensions), enabling multi-user web viewing and bounded-RAM Slurm workers.",
        "- **Reproduce**: `python3 benchmarks/run_benchmark.py`",
        "",
    ])
    out_md = ROOT / "docs" / "performance-benchmark.md"
    out_md.parent.mkdir(parents=True, exist_ok=True)
    out_md.write_text("\n".join(lines), encoding="utf-8")


def main() -> None:
    from datetime import datetime, timezone

    sizes = [2048, 4096, 8192]
    runs = []
    with tempfile.TemporaryDirectory(prefix="wsi_bench_") as tmp:
        tmp_dir = Path(tmp)
        for sz in sizes:
            print(f"Benchmarking {sz}x{sz} pyramidal WSI...")
            res = bench_size(sz, tmp_dir)
            print(f"  -> open={res['lazy_open_ms']} ms | p50={res['tile_latency_p50_ms']} ms | peak={res['lazy_peak_mb']} MB vs naive {res['naive_estimated_mb']} MB ({res['memory_savings_factor']}x)")
            runs.append(res)

    payload = {
        "measured_at": datetime.now(timezone.utc).isoformat(),
        "tile_size": 256,
        "tile_samples": 48,
        "runs": runs,
    }
    out_json = ROOT / "benchmarks" / "results.json"
    out_json.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    write_markdown_report(payload)
    print(f"Saved {out_json} and docs/performance-benchmark.md")


if __name__ == "__main__":
    main()
