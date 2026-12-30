# Hosting & Compute Evaluation: CHU Dijon vs. CCuB / MesoBFC vs. Commercial HDS Cloud

Evaluates hosting and heavy batch analysis options per Proposal §5.2 & §5.3.

## 1. Comparative Matrix
| Criterion | CHU Dijon Datacentre | CCuB (Dijon) / MesoBFC Mesocentre | Commercial HDS Cloud (e.g. OVHcloud, Scaleway, Azure HDS) |
| --- | --- | --- | --- |
| **Legal / HDS Certification** | Primary certified clinical perimeter | **Not necessarily HDS-certified** — verify service contract & charter before any health data transfer | Certified HDS (all 6 activities; verify current certificate scope & EU region) |
| **Raw Identifiable WSIs** | **Allowed** (master store) | **Forbidden** | Allowed with signed DPA, EU residency & HDS annex |
| **Re-ID Key Table** | **Allowed** (isolated vault) | **Forbidden** | Avoid — best kept under sole hospital custody |
| **Pseudonymized WSIs** | **Allowed** | **Conditional** (requires DPO review + ethics/legal basis) | **Allowed** |
| **Batch HPC / GPU Power** | Moderate (clinical IT priority) | **Excellent** (Slurm scheduler, Apptainer, multi-node CPU/GPU) | **Elastic** (on-demand GPUs, auto-scaling) |
| **Cost Profile** | Fixed institutional CapEx | Low / subsidized academic compute hours | Pay-as-you-go (watch storage + egress fees for >1 GB WSIs) |
| **Container Runtime** | Docker / Kubernetes | **Apptainer / Singularity** (rootless, required on shared HPC) | Docker / Kubernetes / managed batch |
| **Access Conditions** | Hospital badge, VPN, IT charter | Research project allocation, SSH key + MFA, meso-centre terms of use | Cloud IAM, DPA, SSO, billing agreement |

## 2. Recommended Hybrid Architecture
1. **Keep the Master Store, Anonymizer Gate, and Re-ID Key Vault at the CHU Dijon datacentre** (HDS perimeter).
2. **Offload heavy batch feature extraction / StarDist / Cellpose pipelines to CCuB or MesoBFC** using `hpc/wsi_pipeline.def` (Apptainer) and `hpc/slurm_batch_analysis.sbatch` (Slurm) — **strictly on DPO-approved anonymized/pseudonymized WSIs** mounted read-only (`:ro`).
3. **Return only lightweight quantitative JSON/CSV metrics** back to the CHU platform; wipe scratch directories in the Slurm `EXIT` trap.
4. Use **Commercial HDS Cloud** only if clinical bursts exceed CHU capacity and a formal DPA + budget approval are in place.

## 3. Mesocentre Access & Terms Checklist (Before Submitting Jobs)
- [ ] Verify active research project account & supervisor sponsorship on CCuB / MesoBFC
- [ ] Confirm terms of use allow anonymized histological imaging data (and explicitly document non-HDS status if applicable)
- [ ] Verify outbound SSH/transfer policy and scratch retention/purge timelines
- [ ] Confirm Apptainer `.sif` build policy (build locally/CI and push signed image)
