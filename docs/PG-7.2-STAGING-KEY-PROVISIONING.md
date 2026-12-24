# PG-7.2 — Staging cryptographic key provisioning addendum

## Why this addendum exists

The first PG-7.2 operation successfully bootstrapped the two PostgreSQL integrity-marker rows. It deliberately did not copy key files. The migration roadmap also requires the PostgreSQL application to have the exact original keys in its own configured data root. This addendum completes that file-provisioning step without changing the successful marker transaction.

## Data-directory separation

Source key files remain in the protected SQLite source data directory. The isolated PostgreSQL app data root is the existing PG-6 staging storage directory:

`%LOCALAPPDATA%\XACIONA\PG6-Staging-Storage`

It already contains the `files` and `uploads_tmp` directories created and ACL-protected by PG-6. PG-7 copies only `audit.key`, `rate_limit.key`, and `totp.key` into the root. It does not copy `officechat.db`, user uploads, or other source data.

The staging runner sets `XACIONACHAT_DATA` to this staging root for the provisioning process and restores the caller's process environment after exit. Future PostgreSQL runtime tests and the staging app must use this same root.

## Copy protocol

1. Validate the accepted PG-7.1 read-only report and successful PG-7.2 marker-Apply report.
2. Re-read the source marker rows in SQLite read-only mode.
3. Validate source audit/rate-limit HMAC markers against the two 32-byte source keys.
4. Validate the TOTP Fernet key and decrypt all source TOTP ciphertexts in memory.
5. Connect to the isolated PostgreSQL database as `xaciona_migrator`, set role `xaciona_owner`, and set the transaction read-only.
6. Verify both target key markers and `bootstrap_completed`; compare target TOTP user material to SQLite; decrypt target TOTP ciphertexts.
7. Verify that target audit-event, checkpoint and chain-state tables remain empty pending PG-7.5.
8. Check staging key paths. Existing exact copies are accepted; conflicting files, symlinks and reparse points are rejected.
9. In Apply mode only, create each missing key through an exclusive temporary file, flush it, atomically rename it into place, and then read it back for exact equality. Never overwrite.
10. Verify the staged audit key with the application's existing SQLite `verify_chain()` implementation; verify TOTP decryption with the staged TOTP key; compare real rate-limit fingerprints using `app.rate_limit.fingerprint()` under source and staged keys.

No key contents or hashes are returned in the report.

## Startup safety lock

`app/lifecycle.py` now invokes `app.pg7_startup_guard.assert_pg7_audit_chain_ready()` after database health validation but before `initialize_audit_key()` and `initialize_audit_chain()`.

The guard recognizes a PG-7 staging descriptor. Until PG-7.5 creates a matching verified-ready marker, PostgreSQL application startup fails closed. SQLite startup is unaffected because the source data directory has no PG-7 staging descriptor. Missing/incomplete guard-marker combinations also block startup.

PG-7.5 writes the `.xaciona-pg7-audit-chain-ready` marker only after its committed import has passed an independent read-only VerifyOnly run, confirmed `audit_chain.status=verified`, matched the target database, and confirmed SQLite/no-cutover safety. `release_marker_payload()` authenticates the canonical marker payload with HMAC-SHA256 using the original 32-byte `audit.key`; the PostgreSQL startup guard verifies that signature before allowing startup. A marker that is unsigned, malformed, signed with a different key, or bound to another target database is rejected. Operators must not create this marker manually.

## Modes

- `dry-run`: no key copies and no PostgreSQL/SQLite writes.
- `apply`: creates only missing staged copies; source keys and databases remain untouched.
- `verify-only`: rechecks the original Apply report, staged file equality, HMAC markers, TOTP decryptability, audit chain and fingerprint compatibility without writes.

## Report hygiene

Reports include boolean results, counts, sanitized phase references, key filenames and staging path name. They do not include key data, key hashes, marker values, encrypted TOTP bytes, decrypted TOTP secrets, user identifiers, recovery-code hashes or session tokens.

## Non-goals

This addendum does not migrate rate-limit buckets, security telemetry, TOTP recovery-code rows, verification grants, audit events, audit checkpoints, audit chain state or audit alerts. Those belong to PG-7.3, PG-7.4 and PG-7.5. It does not grant runtime database privileges; PG-7.6 owns that work. It does not authorize cutover.
