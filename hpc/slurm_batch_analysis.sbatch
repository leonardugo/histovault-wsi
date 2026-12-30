#!/bin/bash
#SBATCH --job-name=histovault-wsi-batch
#SBATCH --partition=compute
#SBATCH --cpus-per-task=4
#SBATCH --mem=4G
#SBATCH --time=01:00:00
#SBATCH --array=0-9%4
#SBATCH --output=logs/wsi_%A_%a.out
#SBATCH --error=logs/wsi_%A_%a.err

# ---------------------------------------------------------------------------
# HistoVault WSI — Slurm Array Job for CCuB (Dijon) / MesoBFC
# PRECONDITION: ONLY DPO-approved anonymized/pseudonymized WSIs in ANON_DIR.
# Zero patient identifiers, zero label/macro IFDs, zero re-ID key tables.
# ---------------------------------------------------------------------------
set -euo pipefail

SIF_IMAGE="${SIF_IMAGE:-./wsi_pipeline.sif}"
SLIDE_LIST="${SLIDE_LIST:-./slides_anon.txt}"
ANON_DIR="${ANON_DIR:-/scratch/${USER}/wsi_anon_input}"
OUT_DIR="${OUT_DIR:-/scratch/${USER}/wsi_json_results}"
WORK_TMP="$(mktemp -d "${SLURM_TMPDIR:-/tmp}/wsi_job_${SLURM_JOB_ID}_${SLURM_ARRAY_TASK_ID}_XXXX")"
trap 'rm -rf "$WORK_TMP"' EXIT

mkdir -p "$OUT_DIR" logs

SLIDE_FILE="$(sed -n "$((SLURM_ARRAY_TASK_ID + 1))p" "$SLIDE_LIST")"
if [[ -z "${SLIDE_FILE}" ]]; then
  echo "No slide at array index ${SLURM_ARRAY_TASK_ID}, exiting cleanly."
  exit 0
fi

echo "[$(date -Is)] Task ${SLURM_ARRAY_TASK_ID}: processing ${SLIDE_FILE}"
# Read-only input bind, isolated cleanenv, zero host secrets leaked into container
apptainer run \
  --cleanenv \
  --no-home \
  --containall \
  --bind "${ANON_DIR}:/in:ro" \
  --bind "${OUT_DIR}:/out:rw" \
  --bind "${WORK_TMP}:/tmp:rw" \
  "${SIF_IMAGE}" \
  --input "/in/${SLIDE_FILE}" \
  --output "/out/${SLIDE_FILE%.tif}.json" \
  --level 1 \
  --plugins tissue_area nuclei_count stain_fraction wall_thickness fibre_orientation

echo "[$(date -Is)] Completed ${SLIDE_FILE}; SHA-256 recorded inside output JSON."
