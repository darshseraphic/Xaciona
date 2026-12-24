# PG-7.1 — Read-only Security Preflight

## Purpose

PG-7.1 inspects the XACIONA SQLite security state, PostgreSQL staging schema and
role boundary, and the three server-side cryptographic key files before any
PG-7 migration is attempted. It is an assessment only. It does not migrate
security data, initialize keys, create integrity markers, change ACLs, apply
schema changes, or start the application.

## Scope derived from the application

The preflight inspects the following SQLite tables and PostgreSQL counterparts:

- `rate_limit_buckets`
- `security_events`
- `totp_recovery_codes`
- `security_verification_grants`
- `security_audit_events`
- `security_audit_checkpoints`
- `security_audit_chain_state`
- `security_audit_alerts`
- `security_state`
- `server_settings` (only the `rate_limit_key_check` marker is read)
- `users` (only TOTP-encryption flags, ciphertext fields and replay counter)
- `sessions` (only to validate active verification-grant bindings)

The preflight uses the application's existing `app.audit.verify_chain` routine
for an already-initialized source/target audit chain. It never calls
`initialize_audit_key`, `initialize_audit_chain`, `initialize_rate_limit_key`,
or any TOTP key generator.

## Key-file checks

- `audit.key`: exact 32-byte format and HMAC marker `audit_key_check`.
- `rate_limit.key`: exact 32-byte format and HMAC marker
  `rate_limit_key_check`.
- `totp.key`: valid Fernet key; every stored encrypted active/pending TOTP
  secret is decrypted in memory to prove key continuity.

Key contents, derived HMAC values, recovery-code hashes, token hashes, session
identifiers, usernames, event metadata and source addresses are never written
into the report. Key-file ACLs are checked on Windows against the current
user, LocalSystem and local Administrators; unexpected allow principals block
readiness. DACL inheritance is reported but is not by itself considered an
exposure if the resulting allow principals are limited to the approved SIDs.

## Read-only guarantees

- SQLite is opened with `mode=ro`, `PRAGMA query_only=ON`, and a read snapshot.
- PostgreSQL starts a `READ ONLY` transaction as `xaciona_migrator`, then uses
  `SET LOCAL ROLE xaciona_owner` for read-only metadata/data inspection.
- No SQL DDL or DML is issued.
- Key files are opened read-only and never copied, created, rotated or chmod'ed.
- Windows ACLs are read only; no ACL repair is attempted. The runner reads and
  decrypts the existing CurrentUser DPAPI migrator credential without calling
  the normal credential helper, because that helper repairs file ACLs.
- If the report directory does not exist, it is created beneath the already
  inspected `%LOCALAPPDATA%\XACIONA` directory and inherits that directory's
  ACL. Existing ACLs are never rewritten.
- The only intended filesystem output is the sanitized operator report under
  `%LOCALAPPDATA%\XACIONA\PG7-Reports` (and that directory if it must be
  created).
- Redis is not used.
- Production cutover remains unauthorized.

## Preflight checks

1. Verify passed PG-6 metadata-only data verification and PG-6.7 runtime reports.
2. Verify SQLite integrity, schema shape and foreign-key relationships.
3. Inventory security table counts and SHA-256 table digests.
4. Validate security telemetry fingerprints and JSON shape without reporting
   their values. Nonzero operational inventory (active grants, recovery-code
   counts, alert counts, and retention-age counts) is reported but is not
   misclassified as malformed source data.
5. Validate TOTP user material against the already-migrated PostgreSQL users.
6. Validate `audit.key`, `rate_limit.key`, `totp.key` and database integrity
   markers without printing key material.
7. Verify the existing audit chain when it is initialized. Legacy-only events
   without a chain are reported as requiring a later signed baseline; the
   source is not modified to create one.
8. Inspect PostgreSQL security tables, schema, sequences, ownership, role flags,
   application grants (including column-level and sequence privileges) and
   migration-ledger isolation. Confirm the PG-6 rate-limit grants remain usable
   and `server_settings` access stays limited to the required read-only columns.
9. Confirm that the application role has no direct access to protected audit
   chain state before PG-7.6.

## Run on Windows

From the XACIONA repository root:

```powershell
.\scripts\database\windows\PG7-Run-SecurityPreflight.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test
```

The runner reuses the existing CurrentUser DPAPI-protected
`xaciona_migrator` credential. It defaults to the accepted PG-6 reports dated
2026-12-16. Alternate report paths can be supplied with `-PG6DataReport` and
`-PG6RuntimeReport`.

## Status meanings

- `ready_for_pg7_2`: no blocking issues or warnings.
- `ready_for_pg7_2_with_warnings`: security state is readable, but an explicit
  bootstrap/baseline task needs to be designed in PG-7.2/PG-7.5.
- `blocked`: source integrity, cryptographic continuity, schema, role security,
  audit integrity, or Windows key-file ACL checks require remediation.

PG-7.1 does not authorize PG-7.2 or later phases automatically. The report
must be reviewed before any key bootstrap or security-data migration begins.

## Additional validation details

- `security_events.key_fingerprint` is validated as a 20-character lowercase
  hexadecimal prefix. The application deliberately stores the first 20
  characters of the full rate-limit HMAC in telemetry; the full 64-character
  HMAC remains in `rate_limit_buckets.key_hash`.
- Recovery-code and verification-grant hashes are checked as 64-character
  hexadecimal SHA-256 digests. Grant expiration/consumption timestamps are
  checked for valid ordering, and audit alert details must be valid JSON.
- The runtime application role may need sequence `USAGE` on
  `security_events_id_seq` and `totp_recovery_codes_id_seq` for direct telemetry
  and recovery-code inserts. PG-7.1 reports these as pending PG-7.6 runtime
  grants, not as a preflight blocker.
- Direct application access to the identity sequences for
  `security_audit_events`, `security_audit_checkpoints`, and
  `security_audit_alerts` must remain absent. PG-7.6 is expected to provide
  controlled owner-executed write paths instead.
- The sequence high-water check accounts for PostgreSQL `is_called`: when it
  is false, the next `nextval()` returns `last_value` itself, so that value
  must be strictly greater than the table's current maximum ID.
- The Windows runner checks the SQLite database file ACL separately from the
  data-directory and key-file ACLs.
