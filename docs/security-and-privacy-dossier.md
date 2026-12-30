# Security & Privacy Dossier (Index)

This dossier consolidates all mandatory security and privacy deliverables from Proposal §5.1, §5.3, and §6:

1. **Architecture & Data Flows**: [architecture.md](architecture.md) — logical zones, client-server flows, Mermaid diagram, external HPC boundary.
2. **STRIDE Threat Model**: [stride-threat-model.md](stride-threat-model.md) — spoofing, tampering, repudiation, info disclosure, DoS, elevation of privilege.
3. **Anonymization & Pseudonymization Procedure**: [anonymization-procedure.md](anonymization-procedure.md) — metadata scrubbing, `label`/`macro` IFD deletion, random pseudonym keys, isolated CHU vault.
4. **Encryption & Key Management**: [encryption-and-kms.md](encryption-and-kms.md) — AES-256-GCM chunked envelope encryption, KEK/DEK separation, rotation, TLS 1.3 & VPN.
5. **GDPR & HDS Compliance Checklist**: [hds-gdpr-compliance.md](hds-gdpr-compliance.md) — explicit legal answer to *"which data can legally go where?"*, HDS 6 activities, DPO sign-off checklist.
6. **Hosting & HPC Evaluation**: [hpc-ccub-mesobfc-evaluation.md](hpc-ccub-mesobfc-evaluation.md) — CHU Dijon vs. CCuB / MesoBFC vs. Commercial HDS Cloud.

## Security Verification & Hardening Controls
- Automated pytest security suite (`tests/test_platform.py`): verifies unauthenticated 401s, strict RBAC 403s, label/macro blocking, vault isolation, anonymizer zero-PII output, KMS encryption/rotation roundtrip, and hash-chain tamper detection.
- Baseline audit script (`scripts/security_audit.sh`): checks directory permissions, private-key leakage, optional `pip-audit` & `bandit` scans, and executes automated security tests.
- Multi-stage non-root container (`Dockerfile`): runs as UID `1001` (`histovault`), drops all Linux capabilities in `docker-compose.yml` (`cap_drop: [ALL]`, `no-new-privileges:true`), and isolates the API on an internal Docker network behind Nginx TLS 1.3.
- Encrypted backup procedure (`scripts/backup_encrypted.sh`): archives DB + blobs + results encrypted with AES-256-GCM and writes a SHA-256 manifest.
