# Anonymization & Pseudonymization Procedure

Implemented in `backend/security/anonymizer.py` and executed strictly **inside the CHU clinical perimeter** prior to any slide entering the research zone or leaving for external compute.

## Step-by-Step Pipeline
1. **Pre-Scrub Inspection (`inspect_wsi_pii`)**
   - Scans every TIFF IFD page for identifying tags: `ImageDescription`, `DocumentName`, `Artist`, `Copyright`, `DateTime`, `HostComputer`, `Make`, `Model`, `Software`, `PageName`.
   - Flags risk keywords (`patient`, `name`, `dob`, `mrn`, `ipp`, `accession`, `case_id`, `chu`, `barcode`, `operator`, etc.).
   - Detects associated **slide `label`** and **macro** images (which frequently display handwritten/printed names or barcodes).
2. **Associated IFD Deletion**
   - Drops all `label` and `macro` pages completely when rewriting the output pyramid — pixels are deleted, not merely masked.
3. **Random Cryptographic Pseudonym Key Generation**
   - Replaces the hospital case ID with `PK-<16 hex uppercase>` and slide filename with `ANON-<12 hex uppercase>.tif`.
4. **Lazy Tile-Streamed TIFF Rewrite**
   - Streams `256×256` tiles directly from the source pyramid pages via `tifffile` byte-offset decoding into a clean JPEG-tiled TIFF/BigTIFF (`metadata=None, datetime=False, software=""`).
   - Preserves physical pixel calibration (`mpp_x`, `mpp_y`), stain, organ, and disease context only.
5. **Isolated Vault Sealing**
   - Encrypts the original `case_id` and stripped metadata tags with **AES-256-GCM envelope encryption** (AAD = `pseudonym_key`).
   - Writes the re-identification row strictly into `data/chu_clinical_zone/reidentification_vault.db`.
   - Access is restricted to the `clinician` role; `researcher` and `admin` requests return `HTTP 403` and log an audited `DENY`.
6. **Post-Scrub Verification**
   - Re-runs `inspect_wsi_pii` on the output TIFF file and records `audit_before`, `audit_after`, `scrubbed_tags_count`, `removed_ifds`, and SHA-256 checksum in the audit log.

> **Residual risk note for real hospital slides:** Proprietary formats (e.g., `.ndpi`, `.mrxs`, `.svs` vendor-specific XML tags) should additionally undergo a vendor-tag fuzz check (e.g. `tifftools`/`openslide`) and visual review of thumbnails before declaring a cohort clean for DPO sign-off.
