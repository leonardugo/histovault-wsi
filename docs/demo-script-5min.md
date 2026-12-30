# 5-Minute Live Defense Demo Script — HistoVault WSI

**Audience:** Alain Lalande & Ana Roxin (M2 Health AI — Université Bourgogne Europe)  
**Precondition:** App running via `bash scripts/start_tls.sh` (`https://localhost:8443`) or `docker compose up -d`. All slides are 100% synthetic (Proposal §5.3).

| Time | Segment | Live Actions | Key Point to Highlight |
| :---: | --- | --- | --- |
| **0:00–0:45** | **Problem & Architecture** | Open login screen; sign in as `clinician` (`Clinician!2026`). Briefly show **Architecture & HDS** tab. | WSIs are >1 GB & health data even without names. HDS master store & key vault stay at CHU; only verified anonymized data can reach CCuB/MesoBFC. |
| **0:45–1:45** | **Lazy Viewing & ROI** | In **Viewer & Analysis**, open `CLN-AORTA-002` (Masson Trichrome). Zoom/pan smoothly, point out dynamic µm/mm scale bar, HUD pyramid level switch, and minimap. Draw a Rectangle ROI and export **GeoJSON**. | Byte-offset `tifffile`/OpenSlide decoding keeps peak heap **flat ~0.7 MB** even at 8K×8K (**268×** memory savings vs naive load). |
| **1:45–2:30** | **Classical Processing & Plugins** | **Process** tab → Stain Separation (`Masson Trichrome`, `Collagen/Blue`) → slide split-compare. **Analyze** tab → run `fibre_orientation` (or `dl_nuclei_adapter` showing StarDist/Cellpose fallback). | Stain- and disease-agnostic pipeline with pluggable architecture ready for GPU DL models (StarDist/Cellpose). |
| **2:30–3:30** | **Anonymization & RBAC Wall** | **Anonymization & Vault** tab → click **Inspect PII** then **Anonymize →** on `CLN-KI67-003`. Show zero residual PII + deleted label/macro IFDs + encrypted CHU key table. Sign out, sign in as `researcher` (`Researcher!2026`): clinical slides disappear & vault shows **403 Denied**. | Hard privacy-by-design boundary enforced server-side with audited `DENY` events. |
| **3:30–4:15** | **Audit Chain & KMS** | Sign in as `admin` (`Admin!2026`). **Security & Audit** tab → show logged `DENY` event, click **Verify Audit Chain** (SHA-256 intact), and show KMS key ring + rotation. | Tamper-evident logs + AES-256-GCM envelope encryption (DEK wrapped by isolated KEK). |
| **4:15–5:00** | **Benchmarks & HPC Batch** | **Benchmarks & HPC** tab → show real lazy-vs-naive charts, run **Cross-Slide Cohort Batch** + export CSV, and preview `wsi_pipeline.def` / `slurm_batch_analysis.sbatch`. Close with `hpc/batch_cli.py` refusing a raw clinical slide (`exit 3`). | Reproducible, containerized CCuB/MesoBFC-ready pipeline returning JSON/CSV metrics only. |
