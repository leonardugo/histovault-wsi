# GDPR & HDS Compliance Checklist ("Which Data Can Legally Go Where?")

## 1. Core Legal Question (Proposal §5.3)
> **Which data can legally go where?**

Under **French Public Health Code Art. L.1111-8** and **GDPR Art. 9 & Art. 4(5)**, health data hosted on behalf of healthcare establishments in France must reside on an **HDS-certified provider** (*Hébergeur de Données de Santé*).

- **Identifiable WSIs** (containing patient metadata, barcodes, slide labels, or macro images) **MUST NEVER leave the HDS perimeter** (e.g., CHU Dijon datacentre).
- **Re-identification key tables** (`case_id ↔ pseudonym_key`) **stay strictly at the hospital**.
- **Pseudonymized WSIs** remain **personal data under GDPR** as long as the hospital retains the re-identification key. They may only be sent to a non-HDS research cluster (such as CCuB or MesoBFC) **after** formal legal/GDPR assessment, DPO validation, data-processing agreement (DPA), and supervisor sign-off — or after irreversible anonymization verified against re-identification risks.
- **Synthetic or public benchmark WSIs** (e.g. TCGA, Camelyon) may be used freely during development.
- **Aggregated quantitative outputs** containing no patient identifiers may safely return from compute nodes.

## 2. Data Placement Decision Matrix
| Data Class | CHU Dijon (HDS) | CCuB / MesoBFC (verify HDS) | Commercial HDS Cloud | Notes |
| --- | :---: | :---: | :---: | --- |
| Raw WSIs (PII tags, label, macro) | ALLOWED | **FORBIDDEN** | ALLOWED (DPA + EU) | Strictly inside HDS |
| Re-identification key vault | ALLOWED (isolated) | **FORBIDDEN** | AVOID (keep at CHU) | Single custody at hospital |
| Pseudonymized WSIs (scrubbed) | ALLOWED | CONDITIONAL (DPO sign-off) | ALLOWED | Still GDPR personal data if reversible |
| Synthetic / Public (TCGA/Camelyon) | ALLOWED | ALLOWED | ALLOWED | Development & benchmarking |
| Aggregated metrics (JSON/CSV) | ALLOWED | ALLOWED | ALLOWED | No patient identifiers |

## 3. HDS 6 Certified Activities Coverage
French HDS certification (referential v2 / ISO 27001-based) spans 6 core activities:

| # | HDS Activity | Host Responsibility (CHU / Certified Provider) | Application Control Implemented |
| --- | --- | --- | --- |
| 1 | Physical sites & housing | Tier-III+ datacentre, badge/biometric entry, CCTV, HVAC, power redundancy | Documented boundary (`CHU-HDS`) |
| 2 | Hardware infrastructure | Redundant servers, RAID/Ceph SAN storage, hardware lifecycle | Documented storage sizing |
| 3 | Virtual infrastructure | Isolated VLANs, hardened hypervisors, firewall segmentation | `docker-compose.yml` internal network separation |
| 4 | Application platform (PaaS) | OS patching, TLS termination, container runtime isolation | Multi-stage non-root Docker, `nginx.conf` TLS 1.3 |
| 5 | Administration & operations | Privileged access management, monitoring, incident response | RBAC, KMS rotation API, hash-chained audit trail |
| 6 | Backup & disaster recovery | Immutable off-site backups, tested RPO/RTO restoration drills | `scripts/backup_encrypted.sh` (AES-256-GCM + SHA-256) |

## 4. Pre-Production GDPR / DPO Sign-Off Checklist
- [x] Synthetic-only dataset used during development (no real patient data)
- [x] Automated metadata & label/macro IFD stripping implemented and tested
- [x] Re-identification key table isolated in separate encrypted database
- [x] Encryption at rest (AES-256-GCM envelope) and in transit (TLS 1.2+/1.3)
- [x] RBAC least-privilege roles (`clinician`, `researcher`, `admin`) enforced server-side
- [x] Tamper-evident hash-chained audit trail with live verification
- [ ] **Pending real-data use:** Hospital DPO review & Record of Processing Activities (Art. 30 GDPR)
- [ ] **Pending real-data use:** Data Protection Impact Assessment (DPIA / AIPD, Art. 35 GDPR)
- [ ] **Pending real-data use:** Patient information notice / MR-004 or ethics approval (if research cohort)
- [ ] **Pending real-data use:** Signed DPA with any external HPC/cloud operator confirming security & EU residency
