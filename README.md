# HistoVault WSI — Secure Cloud-Enabled Management & Analysis of Histological Whole-Slide Images

**M2 Health AI — Project 2**  
*Proposed by:* Alain Lalande & Ana Roxin (Université Bourgogne Europe / FORTHEM)

A privacy-by-design, disease- and stain-agnostic digital pathology workstation that manages large pyramidal whole-slide images (WSIs) using lazy, tile-based, multi-resolution reading, classical image processing, automatic quantitative parameter extraction plugins, end-to-end anonymization, AES-256-GCM envelope encryption, RBAC, tamper-evident audit logging, and CCuB/MesoBFC-ready HPC container scripts.

> **Data notice:** All pre-seeded demo slides are 100% synthetic (no real patient data), complying with Proposal §5.3.

## Quick Start

```bash
cd /home/antigravity/wsi-platform
pip install -r requirements.txt

# 1. Run automated security, RBAC, anonymizer, KMS, and imaging tests
pytest -q tests/test_platform.py

# 2. Generate real lazy-vs-naive performance benchmark results
python3 benchmarks/run_benchmark.py

# 3. Start the web GUI & REST API (HTTP dev)
uvicorn backend.main:app --host 0.0.0.0 --port 8000

# OR start over TLS 1.2/1.3 (auto-generates ECDSA dev cert)
bash scripts/start_tls.sh
```

Open `http://localhost:8000` (or `https://localhost:8443`).

### Demo Role Accounts (Prototype)
| Role | Username | Password | Capabilities |
| --- | --- | --- | --- |
| Clinician | `clinician` | `Clinician!2026` | Clinical + pseudonymized WSIs, label/macro view, anonymization gate, CHU re-ID vault, annotations, processing, analysis |
| Researcher | `researcher` | `Researcher!2026` | Pseudonymized WSIs ONLY (no PII/label/macro/vault), annotations, processing, analysis, exports |
| Admin | `admin` | `Admin!2026` | Tamper-evident audit log + integrity verifier, KMS key ring & rotation, user management |

## Architecture & Key Features

- **Lazy Multi-Resolution Pyramidal Viewing** (`backend/wsi/reader.py`): Byte-offset segment decoding via `tifffile` (O(tile²) RAM, bounded LRU cache of 256×256 JPEG tiles) with optional `OpenSlide` adapter for `.svs`, `.ndpi`, `.mrxs`.
- **QuPath-Style Web Workstation** (`frontend/`): Smooth cursor-anchored zoom & pan, interactive minimap, dynamic µm/mm scale bar, ROI drawing (rectangle, ellipse, polygon), GeoJSON export, side-by-side/split comparison slider.
- **Classical Image Processing** (`backend/processing/classical.py`): Reinhard & Macenko color normalization, Ruifrok & Johnston stain deconvolution (`H&E`, `H-DAB`, `Masson Trichrome`, `PAS`, `VVG-Elastic`), Gaussian/Median/Unsharp/Sobel/CLAHE filters, Otsu/Adaptive/Yen/Triangle/Multi-Otsu thresholding & morphology.
- **Automatic Quantitative Analysis Plugins** (`backend/analysis/plugins/`): `tissue_area`, `nuclei_count` (with watershed & H-DAB Ki-67 positivity), `stain_fraction` (collagen/elastin/DAB), `wall_thickness` (EDT medial axis in µm), `fibre_orientation` (structure tensor coherence & rose histogram).
- **Anonymization / Pseudonymization Gate** (`backend/security/anonymizer.py`): Lazy tile-streamed TIFF rewrite stripping PII metadata tags and **completely deleting `label` and `macro` IFDs**, replacing case IDs with random keys sealed in an isolated hospital vault (`data/chu_clinical_zone/reidentification_vault.db`).
- **Encryption, RBAC & Audit Log** (`backend/security/`): AES-256-GCM chunked envelope encryption (DEK wrapped by KEK with rotation), TLS 1.2+/1.3 configs, salted `scrypt` passwords, HS256 JWTs, server-side RBAC, SHA-256 hash-chained audit trail with live tamper verification.
- **HPC & Containerization** (`Dockerfile`, `docker-compose.yml`, `nginx.conf`, `hpc/`): Non-root multi-stage Docker image, Apptainer/Singularity recipe (`hpc/wsi_pipeline.def`), Slurm array job script (`hpc/slurm_batch_analysis.sbatch`), and headless CLI with PII refusal guard (`hpc/batch_cli.py`).

## Documentation Dossier (`docs/`)

- [Architecture & Data Flow](docs/architecture.md)
- [Security & Privacy Dossier](docs/security-and-privacy-dossier.md)
- [STRIDE Threat Model](docs/stride-threat-model.md)
- [GDPR & HDS Compliance Checklist](docs/hds-gdpr-compliance.md)
- [Anonymization Procedure](docs/anonymization-procedure.md)
- [Encryption & Key Management](docs/encryption-and-kms.md)
- [CHU vs. CCuB / MesoBFC vs. Commercial HDS Cloud](docs/hpc-ccub-mesobfc-evaluation.md)
- [Deployment Guide (Docker, TLS, Apptainer, Slurm)](docs/deployment-guide.md)
- [Performance Benchmark](docs/performance-benchmark.md)
- [Final Project Report](docs/final-report.md)
