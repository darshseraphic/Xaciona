# Changelog

## 2026-12-28 — PG-9.4.1 through PG-9.4.3 operational readiness implementation

- Retain the existing PG-9.4.1 read-only operational inventory and its regression coverage; Windows staging execution and operator acceptance remain pending.
- Add an offline PG-9.4.2 evaluator that consumes sanitized PG-9.4.1 reports, validates operator-approved thresholds, classifies warning/critical conditions and records local-only findings without sending alerts or connecting to PostgreSQL.
- Add a draft monitoring-policy template with null thresholds and unassigned ownership/recipients; no operational thresholds or alert recipients are invented.
- Add a PG-9.4.3 Windows CurrentUser DPAPI credential-store verifier for credential presence, ACL scope, reparse-point rejection and decryptability without emitting plaintext or changing PostgreSQL credentials.
- Document credential role separation, DPAPI identity dependencies, controlled rotation/revocation/recovery procedures and paired cryptographic-key continuity; add an unapproved owner/identity register template.
- Update PG-9 handoff and roadmap status. Windows DPAPI/ACL execution, PG-9.4.1 host inventory, policy approvals and owner sign-offs remain outstanding. No production cutover or database/credential/key changes are performed.

## 2026-12-28 — PG-9.3 backup, restore and recovery acceptance

- Accept the PG-9.3 custom-format PostgreSQL backup and disposable restore against local staging `xaciona_pg42_test`.
- Verify all 34 restored tables and exact source/restore migration-ledger identity at staging version `0006`; migrations `0007` and `0008` remain pending on staging and are not implicitly applied by recovery acceptance.
- Verify audit-chain integrity, cryptographic key markers, two TOTP decryptions, and the matching durable-data manifest.
- Add SHA-256 identity reconciliation for the five PG-6.3 operator-waived unavailable legacy file payloads; the excluded bytes remain unavailable and are not represented as recovered.
- Accept the operator-controlled PostgreSQL restart drill after the existing application pool reconnects, a read-only query succeeds, and table-count snapshots remain unchanged.
- Record final PG-9.3 recovery report `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json` and restart report `PG93-restart-drill-20261228-110915-809-ce094c86da33.json` as local evidence; do not commit per-run reports, database backups, key material or staging data.
- PG-9.3 acceptance does not authorize production cutover or complete PG-11 ongoing backup management. PG-9.4 through PG-9.6 remain.

## 2026-12-25 — Pre-push repository readiness

- Move the PG-6 read-only storage diagnostic from the repository root to `tools/diagnostics/`.
- Remove the accidental root-level `cls` file containing a saved ANSI-colored Git diff.
- Add GitHub Actions continuous integration for the full test suite on Ubuntu and Windows with Python 3.13/3.14.
- Add a non-root, SQLite-first Docker image and loopback-bound Docker Compose deployment with persistent application data.
- Document container startup, host allowlisting, TLS reverse-proxy requirements, and persistent-volume handling.
- Record explicitly that CI does not publish or deploy images and that PG-9/PG-10 production readiness and cutover remain pending.
- No production database switch, PostgreSQL service deployment, or data migration is performed by these repository-readiness changes.

## 2026-12-24 — PG-7.7 runtime wrapper schema gate

- Updated `PG7-Run-RuntimeAcceptance.ps1` to require the PG-7.6 VerifyOnly report to show schema version `0004`, no pending migrations, installed security functions, and a verified audit chain.
- This aligns the PowerShell preflight with the Python PG-7.7 runtime prerequisite check and the forward-only authentication/session privilege migration.
- No database data, migration SQL, credentials, staging keys, or startup markers are changed by this patch.
