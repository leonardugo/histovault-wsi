# Deployment Guide (Local, TLS, Docker & HPC Slurm)

## 1. Local Development Run
```bash
cd /home/antigravity/wsi-platform
pip install -r requirements.txt
uvicorn backend.main:app --host 0.0.0.0 --port 8000
```

## 2. HTTPS / TLS 1.2–1.3 Run
```bash
bash scripts/start_tls.sh
# Generates ECDSA P-256 self-signed cert in data/tls/ and starts on https://localhost:8443
```

## 3. Production-Style Docker Compose (Isolated Network + Nginx TLS 1.3)
```bash
bash scripts/generate_tls_cert.sh data/tls   # Replace with real CHU PKI / ACME cert in prod
docker compose up --build -d
# Access via https://localhost:8443
# FastAPI backend is reachable ONLY on internal_hds Docker network
```

## 4. HPC Batch Pipeline (CCuB Dijon / MesoBFC — Apptainer & Slurm)
```bash
# Build Apptainer image (on authorized build host or with --fakeroot)
apptainer build wsi_pipeline.sif hpc/wsi_pipeline.def

# Test locally on ONE anonymized slide (CLI refuses slides with PII tags or label/macro IFDs)
python3 hpc/batch_cli.py \
  --input data/pseudonymized_zone/ANON-XXXX.tif \
  --output /tmp/result.json \
  --plugins tissue_area nuclei_count stain_fraction fibre_orientation

# Submit Slurm array job on CCuB / MesoBFC
ls /scratch/$USER/wsi_anon_input/*.tif | xargs -n1 basename > slides_anon.txt
sbatch hpc/slurm_batch_analysis.sbatch
```

## 5. Encrypted Backups & Security Audit
```bash
# Create AES-256-GCM encrypted backup + SHA-256 manifest
bash scripts/backup_encrypted.sh

# Run permissions check, secret scan, optional pip-audit/bandit, and full pytest suite
bash scripts/security_audit.sh
```
