"""Central configuration for the WSI platform.

Enforces separation between:
- Hospital/CHU clinical zone (raw identifiable WSIs, slide labels, macro images, key table)
- Research/pseudonymized zone (scrubbed pyramidal WSIs safe for authorized analysis)
- KMS key storage (isolated from encrypted blobs)
"""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("WSI_DATA_DIR", BASE_DIR / "data"))

# Data zone separation
CLINICAL_DIR = DATA_DIR / "chu_clinical_zone"          # Raw WSIs with PII tags, label & macro IFDs
PSEUDONYM_DIR = DATA_DIR / "pseudonymized_zone"        # Anonymized/pseudonymized pyramidal WSIs
ENCRYPTED_VAULT_DIR = DATA_DIR / "encrypted_blobs"     # AES-256-GCM envelope-encrypted copies
RESULTS_DIR = DATA_DIR / "analysis_results"            # Quantitative extraction outputs (JSON/CSV/overlays)
KMS_DIR = Path(os.environ.get("WSI_KMS_DIR", DATA_DIR / "kms_isolated"))  # Master KEK (separate mount in prod)
DB_PATH = Path(os.environ.get("WSI_DB_PATH", DATA_DIR / "platform.db"))
HOSPITAL_VAULT_DB = Path(os.environ.get("WSI_VAULT_DB", CLINICAL_DIR / "reidentification_vault.db"))
TLS_DIR = DATA_DIR / "tls"

# Security parameters
TOKEN_TTL_SECONDS = int(os.environ.get("WSI_TOKEN_TTL_SECONDS", str(8 * 3600)))
MAX_UPLOAD_MB = int(os.environ.get("WSI_MAX_UPLOAD_MB", "512"))
TILE_SIZE = 256
TILE_CACHE_ITEMS = 256  # Bounded LRU cache of individual 256x256 tiles only (never full WSIs)
MAX_ROI_PROCESS_PX = 2048  # Safety cap per interactive ROI operation

# Environment metadata displayed in compliance views
DEPLOYMENT_ZONE = os.environ.get("WSI_DEPLOYMENT_ZONE", "CHU-HDS-SIMULATED-DEV")
HDS_CERTIFIED_MODE = os.environ.get("WSI_HDS_CERTIFIED", "false").lower() == "true"

# Optional external OpenSlide support
ENABLE_OPENSLIDE = True


def ensure_dirs() -> None:
    """Create isolated directory structure with restrictive permissions."""
    for d in (
        DATA_DIR,
        CLINICAL_DIR,
        PSEUDONYM_DIR,
        ENCRYPTED_VAULT_DIR,
        RESULTS_DIR,
        KMS_DIR,
        TLS_DIR,
    ):
        d.mkdir(parents=True, exist_ok=True)
        try:
            if d in (CLINICAL_DIR, KMS_DIR, ENCRYPTED_VAULT_DIR):
                os.chmod(d, 0o700)
        except OSError:
            pass
