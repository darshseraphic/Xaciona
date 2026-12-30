# PG-7 cryptographic continuity

The application verified the source and migrated audit chains, including two linked signed checkpoints and the chain head. The live rehearsal also decrypted active and pending TOTP ciphertext using the original synthetic key and checked a generated TOTP code. The restricted runtime role read the migrated rate bucket using the application's fingerprint and cooldown helpers.

## Negative checks

All checks below passed on the disposable PostgreSQL 18 rehearsal. Mutations were made inside transactions and rolled back. The original chain was verified again afterward.

| Scenario | Expected and observed |
|---|---|
| Wrong audit key | Audit key/database marker mismatch |
| Altered audit event | Event hash mismatch |
| Missing audit event | Previous hash mismatch |
| Modified chain head | Chain-state signature mismatch |
| Modified checkpoint | Checkpoint signature mismatch |
| Wrong rate-limit key | Marker mismatch and different application fingerprint |
| Modified rate marker | Marker validation rejected the value |
| Incorrect TOTP key | Fernet rejected the ciphertext |
| Modified TOTP ciphertext | Fernet rejected the ciphertext |
| Missing verification grant | Strict reconciliation detected the missing row |

The separate active-grant test confirmed the existing PG-7.4 rejection. Expired and consumed grants and used/unused recovery codes reconciled field by field. PG-7.7 also exercised real TOTP login, recovery-code single use and audit alert acknowledgement.

The restored database was checked with separately restored synthetic keys. Audit verification, key markers and TOTP decryption passed. No plaintext, key bytes, raw tokens or password hashes appear in this report.
