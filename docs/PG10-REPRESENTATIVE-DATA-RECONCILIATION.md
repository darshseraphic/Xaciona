# PG-10 representative-data reconciliation

## Evidence status

No representative source or target was accessed in WP-6. There are **no actual table matches or cryptographic acceptance results** for representative data. The WP-5 synthetic results remain historical.

## Comparison procedure

Use the protected commands in [the rehearsal procedure](PG10-REPRESENTATIVE-DATA-REHEARSAL.md). The read-only comparison delegates to the existing PG-10 reconciler and uses the PG-4 account-state apply report's exact session cutoff. It compares all mapped fields and counts with a typed, order-independent digest. On mismatch it checks key coverage and duplicates and classifies the table as a value or key-coverage mismatch. Reports omit row values and digests. A matching row digest alone cannot establish runtime or cryptographic continuity.

| Scope | Required evidence |
|---|---|
| PG-4 | User identifiers, password hashes, account state, settings, recovery and TOTP ciphertext; sessions and login challenges use the recorded expiry cutoff. |
| PG-5 | Groups, membership, messages, replies, visibility, deletion state, reactions, stars and reports. The separate migration copy adds the legacy deletion column with default 0 only when absent. |
| PG-6 | File/upload metadata, approvals, attachments, polls and votes. Run the existing PG-6 payload verification against protected source and target storage. Keep the five identity-bound historical payload waivers. Unexpected missing, orphaned or mismatched files block acceptance. |
| PG-7 | Audit events, checkpoints, chain state, alerts, rate buckets, recovery codes, verification grants and approved security settings. Run the existing PG-7 key, audit-chain and runtime checks using the approved original key pairing. |
| Catalog | Compare foreign-key definitions and validation, primary/unique/check constraints, indexes and sequence ownership/next values against the approved schema. Use disposable-only sequence insertion checks. |
| Runtime | Exercise authentication/TOTP, sessions, messaging, file and poll endpoints, security and pool/reconnect using synthetic probe accounts only. Record cleanup and source immutability. |

The existing reconciler covers the three approved `server_settings` keys. Other source or target settings are reported as unclassified and block the comparison. Never silently discard them. Review schema additions and transformations with the owner before extending the mapping.

PG-4 and PG-5/6 runtime selectors have an opt-in synthetic-only guard for representative runs. A fresh marker and exact target identity are mandatory in that mode. Existing default behavior remains available for historical synthetic workflows. See the rehearsal procedure for fixture requirements. This guard does not provision accounts or replace the full runtime checks.

Each discrepancy requires a protected evidence reference, classification, owner disposition and approval. Stop before acceptance if a discrepancy remains unresolved. Keep all per-run evidence outside Git and ordinary artifact uploads.
