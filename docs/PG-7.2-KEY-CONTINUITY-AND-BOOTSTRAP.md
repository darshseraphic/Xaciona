# PG-7.2 — Cryptographic Key Continuity and Marker Bootstrap

## Purpose

PG-7.2 establishes that the existing XACIONA `audit.key`, `rate_limit.key`, and
`totp.key` remain the same cryptographic foundation when the application uses
the PostgreSQL staging database. The key files stay in the already-protected
`XACIONACHAT_DATA` directory. They are never copied, regenerated, rotated,
renamed, logged, or included in reports.

The SQLite source contains two verified integrity-marker rows that are absent
from the PostgreSQL staging target:

- `security_state.audit_key_check`
- `server_settings.rate_limit_key_check`

The target already has `security_state.bootstrap_completed`. PG-7.2 verifies
that its value matches the SQLite source and leaves it unchanged. The two
cryptographic markers are inserted with their original values and timestamps,
using one PostgreSQL transaction. A mismatch is a hard stop; PG-7.2 never
updates an existing marker to make it fit the key.

## Scope

Included:

1. Validate the supplied successful PG-7.1 report.
2. Re-read the two source marker rows from SQLite in `mode=ro`.
3. Recompute both markers from the original 32-byte key files and constant
   domain separators used by `app.audit` and `app.rate_limit`.
4. Validate the 44-byte Fernet TOTP key and decrypt all source and target TOTP
   ciphertexts in memory without returning plaintext.
5. Re-run the existing source audit-chain verifier.
6. Confirm the existing PostgreSQL `bootstrap_completed` value matches SQLite.
7. Plan and, only with explicit `-Apply`, insert the missing verified audit and
   rate-limit marker rows. Existing matching rows are treated idempotently.
8. Confirm the PostgreSQL audit event/checkpoint/chain-state tables remain
   empty. Audit-chain initialization belongs to PG-7.5 after history import.

Explicitly excluded:

- Copying or creating cryptographic key files.
- Rotating any key.
- Rewriting `bootstrap_completed`.
- Migrating rate-limit buckets, telemetry, recovery codes, verification grants,
  audit events, checkpoints, chain state, alerts or general settings.
- Copying `rate_limit_last_cleanup_at` (reserved for PG-7.3).
- Copying `storage_limit_gb` or other unrelated application settings.
- Initializing a new audit baseline or chain.
- Any production cutover.

## Modes

- Default dry-run: read-only PostgreSQL transaction; reports `ready_for_apply`.
- `-Apply`: one transaction inserts only the two missing marker rows, then
  verifies them before commit.
- `-VerifyOnly -StateMigrationReport <apply-report>`: read-only verification
  against the original successful PG-7.2 Apply report.

Never repeat `-Apply` after a successful commit. Use VerifyOnly instead.

## Safety checks

- Target must be `xaciona_pg42_<suffix>` on loopback port 5432.
- PostgreSQL session/effective identities must be
  `xaciona_migrator` / `xaciona_owner`.
- The `XACIONACHAT_DATA` directory used by PostgreSQL must equal the inspected
  source data directory.
- Existing source HMAC markers must match the exact key files.
- Existing TOTP ciphertexts must still decrypt with the original Fernet key.
- Source audit chain must verify with the application's existing verifier.
- Target `bootstrap_completed` must exist and match source; it is not rewritten.
- Conflicting target markers, unexpected target security rows, or an already
  initialized target audit chain block the operation.
- `xaciona_app` does not receive additional privileges in PG-7.2.
- Redis is not used.

## Expected target result

After successful Apply:

- `security_state.bootstrap_completed` remains unchanged.
- `security_state.audit_key_check` exists and matches `audit.key`.
- `server_settings.rate_limit_key_check` exists and matches
  `rate_limit.key`.
- `totp.key` decrypts all source and PostgreSQL user TOTP ciphertexts.
- PostgreSQL audit events, checkpoints and chain state remain empty pending
  PG-7.5.
- SQLite and all three key files remain unchanged.

## Run on Windows

From the XACIONA repository root:

```powershell
# Dry-run first; no PostgreSQL writes.
.\scripts\database\windows\PG7-Run-KeyContinuity.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test

# After reviewing the dry-run report, explicitly apply the two markers.
.\scripts\database\windows\PG7-Run-KeyContinuity.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -Apply

# Verify against the original Apply report; never Apply twice.
.\scripts\database\windows\PG7-Run-KeyContinuity.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -VerifyOnly `
    -StateMigrationReport <original-PG72-apply-report.json>
```

The Windows runner reads/decrypts the existing CurrentUser DPAPI migrator
credential in process memory, checks ACL/reparse-point safety, and restores
process environment variables. It does not change ACLs or credentials.

Reports are written under `%LOCALAPPDATA%\XACIONA\PG7-Reports` and never
contain key contents, marker values, TOTP plaintext, recovery hashes, or token
material.
