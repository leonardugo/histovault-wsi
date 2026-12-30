# Performance Benchmark — Lazy Pyramidal Reading vs. Naive Full-Image Loading

Measured on: `2026-12-23T07:24:27.780528+00:00`  
Tile size: `256×256` px · Samples per slide: `48` cold random level-0 tiles.

| Dimensions | Megapixels | Disk Size | Levels | Lazy Open (ms) | Tile p50 / p95 (ms) | Throughput (MPix/s) | Lazy Peak Heap | Naive Full-Load RGB | Savings Factor |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2048×2048 | 4.19 MP | 0.46 MB | 3 | 6.71 | 0.66 / 0.87 | 99.7 | **0.67 MB** | 12.0 MB | **18.0×** |
| 4096×4096 | 16.78 MP | 1.81 MB | 4 | 7.99 | 0.62 / 0.84 | 104.2 | **0.64 MB** | 48.0 MB | **75.6×** |
| 8192×8192 | 67.11 MP | 7.03 MB | 5 | 14.02 | 0.57 / 0.85 | 109.1 | **0.71 MB** | 192.0 MB | **268.4×** |

## Key Extrapolation for Real >1 GB Clinical WSIs (e.g. 50,000 × 40,000 px)

- **Naive full-image load**: `50,000 × 40,000 × 3` bytes = **~5.72 GB** just for raw `uint8` RGB (easily **>22 GB** once converted to `float32` for stain deconvolution / filtering — instant OOM crash on laptops or multi-user servers).
- **HistoVault lazy byte-offset tile reader**: Memory remains **O(tile_size²)** (~1–3 MB peak heap per reader regardless of image dimensions), enabling multi-user web viewing and bounded-RAM Slurm workers.
- **Reproduce**: `python3 benchmarks/run_benchmark.py`
