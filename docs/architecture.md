# System Architecture & Data Flows

## 1. Design Philosophy: Privacy & Memory Efficiency by Design
Histological whole-slide images (WSIs) routinely exceed 1–5 GB uncompressed and constitute **sensitive health data** even when patient names are omitted (due to slide labels, macro photos, barcodes, and embedded vendor/DICOM tags). HistoVault WSI enforces two hard architectural constraints from the start:

1. **Zero Full-Image Loads**: The backend reads individual `256×256` tiles via TIFF byte-offset segment lookups (`tifffile`, with optional `OpenSlide` adapter). The browser GUI receives only visible viewport tiles.
2. **Hard Zone Separation**: Clinical/identifiable assets (`data/chu_clinical_zone/`) and the re-identification key table (`reidentification_vault.db`) are physically and logically separated from the pseudonymized research zone (`data/pseudonymized_zone/`), encrypted blob vault (`data/encrypted_blobs/`), and master KEK (`data/kms_isolated/`).

## 2. Deployment & Network Flow Diagram

```mermaid
flowchart LR
    subgraph CHU["CHU Dijon — HDS-Certified Clinical Perimeter"]
        SCAN["Scanner / Raw WSI\n(.svs / .tif / .ndpi)"] --> CLIN_STORE["Clinical Zone\n(Raw PII + Label + Macro)"]
        CLIN_STORE --> ANON["Anonymization Gate\n(Strip tags + Delete IFDs)"]
        ANON --> VAULT[("Re-ID Key Vault\nAES-256-GCM\n(NEVER leaves CHU)")]
        ANON --> PSEUDO_STORE["Pseudonymized Zone\n(Clean Pyramidal TIFF)"]
        PSEUDO_STORE --> API["HistoVault FastAPI\nLazy Tile Server + RBAC"]
        KMS[("KMS / HSM\nMaster KEK Ring")] --> API
        KMS --> VAULT
        API --> AUDIT[("Hash-Chained\nAudit Log")]
    end

    subgraph CLIENT["Authorized Client Browser"]
        GUI["QuPath-Style Web GUI\n256x256 JPEG Tiles Only"]
    end

    subgraph HPC["External Compute (CCuB Dijon / MesoBFC)"]
        APPT["Apptainer Container\n(Read-Only Anon WSI)"]
        SLURM["Slurm Array Scheduler"]
        PLUGINS["Quantitative Plugins\n(Tissue, Nuclei, Collagen,\nWall Thickness, Orientation)"]
        SLURM --> APPT --> PLUGINS
    end

    GUI <-->|"HTTPS TLS 1.3 + JWT"| API
    PSEUDO_STORE -->|"TLS 1.3 / WireGuard VPN\n(DPO-approved only)"| APPT
    PLUGINS -->|"JSON/CSV metrics only"| API
```

## 3. Component Responsibilities
| Layer | Module | Responsibility |
| --- | --- | --- |
| Lazy WSI Engine | `backend/wsi/reader.py` | Byte-offset tile decode, bounded LRU tile cache, pyramid selection, optional OpenSlide |
| Anonymizer | `backend/security/anonymizer.py` | PII tag audit, label/macro IFD removal, lazy tile-streamed TIFF rewrite, encrypted vault sealing |
| KMS & Vault | `backend/security/kms.py` | AES-256-GCM chunked envelope encryption (DEK wrapped by KEK), key rotation |
| Auth & RBAC | `backend/security/auth.py` | Salted `scrypt` hashing, HMAC-SHA256 JWTs, strict `clinician` / `researcher` / `admin` guards |
| Audit Log | `backend/security/audit.py` | Append-only SQLite log with SHA-256 `prev_hash -> entry_hash` chaining & verifier |
| Classical Processing | `backend/processing/classical.py` | Reinhard/Macenko normalization, Ruifrok-Johnston deconvolution, filters, thresholding |
| Analysis Plugins | `backend/analysis/plugins/` | Stain-agnostic morphometry (`tissue_area`, `nuclei_count`, `stain_fraction`, `wall_thickness`, `fibre_orientation`) |
| Web GUI | `frontend/` | HTML5 Canvas pyramidal viewer, minimap, scale bar, ROI tools, GeoJSON export, compliance views |
| HPC Batch | `hpc/` | Apptainer definition, Slurm array script, headless CLI enforcing zero-PII refusal guard |
