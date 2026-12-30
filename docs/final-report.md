# Final Project Report — HistoVault WSI (M2 Health AI, Project 2)

**Project:** Secure cloud-enabled management and automatic analysis of histological whole-slide images (WSIs)  
**Supervisors:** Alain Lalande & Ana Roxin — Université Bourgogne Europe / FORTHEM  

## 1. Executive Summary
We designed and implemented **HistoVault WSI**, an end-to-end, privacy-by-design digital pathology platform addressing every mandatory goal (§5.1), optional extension (§5.2), and compliance mandate (§5.3) of the project proposal.

## 2. Requirements Coverage
| Proposal Requirement | Status | Implementation |
| --- | :---: | --- |
| Ergonomic disease- & stain-agnostic GUI | Done | `frontend/` (QuPath-style 3-pane HTML5 Canvas workbench) |
| Lazy, tile-based, multi-resolution reading | Done | `backend/wsi/reader.py` (`tifffile` byte-offset tiles + optional `OpenSlide`) |
| Zoom, pan, minimap, dynamic scale bar, ROI selection | Done | HTML5 Canvas viewport + Rect/Ellipse/Polygon ROIs + GeoJSON export |
| Colour normalization | Done | Reinhard (CIE Lab), Macenko (OD SVD), Gray-World |
| Stain separation / deconvolution | Done | Ruifrok & Johnston (`H&E`, `H-DAB`, `Masson Trichrome`, `PAS`, `VVG-Elastic`) |
| Filtering & thresholding | Done | Gaussian, Median, Unsharp, Sobel, CLAHE + Otsu/Adaptive/Yen/Triangle/Multi-Otsu + morphology |
| Anonymization & label/macro deletion | Done | `backend/security/anonymizer.py` + isolated CHU `reidentification_vault.db` |
| Encryption in transit & at rest + KMS | Done | AES-256-GCM chunked envelope encryption + rotation + TLS 1.3 scripts/Nginx |
| RBAC (`clinician`, `researcher`, `admin`) + Audit Log | Done | Salted `scrypt`, HS256 JWT, zone guards, SHA-256 hash-chained audit trail |
| Architecture diagram, STRIDE & HDS/GDPR dossier | Done | `docs/` + interactive Compliance tab inside GUI |
| Automatic quantitative analysis plugins | Done | `tissue_area`, `nuclei_count`, `stain_fraction`, `wall_thickness`, `fibre_orientation` |
| Containerized HPC / Slurm pipeline | Done | `Dockerfile`, `docker-compose.yml`, `hpc/wsi_pipeline.def`, `hpc/slurm_batch_analysis.sbatch` |
| Performance benchmark (lazy vs naive) | Done | `benchmarks/run_benchmark.py` + `docs/performance-benchmark.md` + GUI charts |

## 3. Compliance Conclusion
No real patient data was used during development (100% synthetic pyramidal WSIs covering H&E breast ductal carcinoma, Masson's Trichrome ascending aortic wall, and H-DAB Ki-67 IHC). Before clinical deployment, the hospital DPO must validate the GDPR Art. 30/35 assessment and confirm whether pseudonymized WSIs may leave the CHU HDS perimeter for CCuB/MesoBFC batch analysis.

## 4. Suggested Next Extensions for M2 Cohort Demo
1. Add optional `OpenSlide` system package (`libopenslide0` + `openslide-python`) for direct testing on public TCGA / Camelyon `.svs` / `.tif` slides.
2. Drop in an optional **StarDist / Cellpose** adapter implementing the same `run(rgb, mpp_x, mpp_y, params)` plugin contract inside `backend/analysis/plugins/`.
3. Integrate CHU hospital OIDC/SAML2 SSO + MFA and migrate `LocalEnvelopeKMS` to HashiCorp Vault / HSM.
