# PG-7.3 — Rate-limit state and security telemetry migration

## Purpose

PG-7.3 transfers the durable rate-limiting state from the production SQLite snapshot into the isolated PostgreSQL staging database. PostgreSQL remains the authoritative durable store after the later, separately authorized cutover. Redis is not used by this migration and is not a source of truth.

The migration scope is deliberately limited to:

- `xaciona.rate_limit_buckets`
- `xaciona.security_events`
- The single `xaciona.server_settings` row whose key is `rate_limit_last_cleanup_at`

The cryptographic integrity marker `rate_limit_key_check` is not migrated or rewritten in PG-7.3. It was provisioned in PG-7.2 and is reverified against the staged original rate-limit key. No other `server_settings` rows are changed.

## Why these records matter

`rate_limit_buckets` contains the persistent token-bucket and failure-cooldown state used by XACIONA authentication, TOTP, signup, upload and sensitive-operation controls. It includes the HMAC fingerprint, remaining tokens, counters, failure count, cooldown deadline and penalty level. Preserving these rows prevents a database migration from silently resetting a user's active security restrictions.

`security_events` contains durable rate-limit telemetry: event ID, timestamp, scope, event type, the application's 20-character HMAC fingerprint prefix, masked source hint, retry interval, optional actor ID and sanitized metadata. Raw credentials, cookies, TOTP values and full IP addresses are not stored in these fields by the application.

`rate_limit_last_cleanup_at` records the last cleanup time displayed by the existing rate-limit dashboard. The original value, timestamp and optional updater relationship are preserved.

## Migration boundaries

PG-7.3 does **not**:

- Copy, replace, rotate or modify `audit.key`, `rate_limit.key` or `totp.key`.
- Change `rate_limit_key_check`, `audit_key_check` or `bootstrap_completed`.
- Migrate TOTP recovery codes or verification grants (PG-7.4).
- Migrate central audit events, checkpoints, chain state or alerts (PG-7.5).
- Grant or revoke application privileges, change role membership, or expose the migration ledger (PG-7.6).
- Create or alter database schema objects. Existing schema versions 0001 and 0002 are used; PG-7.3 does not add a schema version.
- Delete expired rate-limit buckets or old security events.
- Initialize or modify the central audit chain.
- Modify SQLite, source key files, staging key files, or blob storage.
- Use Redis for durable migration.
- Authorize production cutover.

## Retention policy

The current application retention policy considers rate-limit buckets eligible only when they are older than seven days **and** have no active cooldown. Security events older than 30 days are eligible for cleanup. PG-7.3 reports these counts for operator visibility but preserves every source row. Cleanup remains the responsibility of the existing application retention job after PG-7 security migration and controlled runtime enablement.

## Safety and transaction design

1. SQLite is opened through a read-only URI with `query_only=ON`, `trusted_schema=OFF`, and a stable read transaction.
2. Source integrity, foreign keys, semantic constraints, row counts and SHA-256 digests are checked.
3. The PG-7.1 baseline, PG-7.2 marker Apply, PG-7.2 staging-key Apply and PG-7.2 staging-key VerifyOnly reports are validated for phase, database, status and safety flags.
4. The staged `rate_limit.key` is compared byte-for-byte with the original key. XACIONA's actual `app.rate_limit.fingerprint()` function is exercised with a synthetic probe under both keys; no real user fingerprint is disclosed.
5. PostgreSQL identity must be `session_user=xaciona_migrator`, `current_user=xaciona_owner`, the selected database, schema `xaciona`, and a loopback connection on port 5432.
6. The three target objects must be owned by `xaciona_owner`. Conflicting or partially populated target data blocks the migration; only an empty target or an exact source match is accepted.
7. `xaciona_app` must retain its existing CRUD permissions on `rate_limit_buckets`. Direct access to `security_events`, its identity sequence, and writes to `server_settings` remain absent until PG-7.6 defines controlled access.
8. The PostgreSQL audit event, checkpoint and chain-state tables must remain empty, with the PG-7.5 pending startup guard still active.
9. Apply uses one SERIALIZABLE transaction, a transaction-scoped advisory lock and explicit table locks. Inserts use bounded batches of at most 1,000 rows. Source semantic validation also streams bounded batches rather than loading all buckets or event history into memory. Transaction lock and statement timeouts are bounded, and synchronous commit is explicitly enabled. Source IDs are preserved. The identity sequence is advanced only if required and never moved backwards.
10. In-transaction and independent post-commit reconciliation compare row counts and source/target digests. If post-commit verification fails, the report says `blocked_after_commit`; do not repeat Apply blindly.

## Phase workflow

### Dry-run

The default mode is dry-run. It reads SQLite and PostgreSQL in read-only transactions, validates prerequisites, computes a source snapshot and target plan, and writes only a sanitized report. It performs no database or filesystem migration writes.

### Apply

Apply requires a successful dry-run report for the same staging target, not older than 24 hours, with a matching stable source snapshot. The engine revalidates all prerequisites and target state immediately before committing. Apply copies the three migration-scope data objects in one PostgreSQL transaction; it does not change schema or privileges.

### VerifyOnly

VerifyOnly requires the original successful Apply report. It opens SQLite and PostgreSQL read-only and independently reconciles all three migration-scope objects against the source snapshot. It does not repeat Apply.

## Expected source inventory at PG-7.1

The accepted PG-7.1 preflight observed 11 `rate_limit_buckets` rows and 0 `security_events` rows. These are baseline values, not hard-coded migration assumptions: PG-7.3 re-reads the current SQLite snapshot and checks that the two table digests still match PG-7.1. If production SQLite state changes between PG-7.1 and PG-7.3, the migration blocks and requires a fresh PG-7.1 preflight rather than silently accepting drift. The `rate_limit_last_cleanup_at` setting is independently snapshotted at PG-7.3 time.

## Reports

Sanitized reports are written to `%LOCALAPPDATA%\XACIONA\PG7-Reports\` with names similar to:

- `PG73-rate-limit-dry_run-<timestamp>-<nonce>.json`
- `PG73-rate-limit-apply-<timestamp>-<nonce>.json`
- `PG73-rate-limit-verify_only-<timestamp>-<nonce>.json`

Reports include counts, digests, permission booleans, sequence state, insert counts, retention eligibility counts and safety flags. They do not include raw key material, bucket hashes, security-event fingerprints, metadata payloads, masked source hints or user content.

## Expected PG-7.3 acceptance

- `rate_limit_buckets` and `security_events` target rows and SHA-256 digests match the source snapshot.
- `rate_limit_last_cleanup_at` matches exactly.
- All source rate-limit buckets are preserved, including buckets eligible for later retention cleanup.
- The security-events identity sequence is safe for the next inserted ID.
- Application direct `security_events` and sequence access remain absent until PG-7.6.
- The application has no direct write access to `server_settings`.
- PostgreSQL audit-chain tables remain untouched and the PG-7.5 startup guard remains active.
- SQLite and key files remain unchanged; Redis is unused; production cutover remains unauthorized.

## Recovery rule

Never rerun `-Apply` after a report says the transaction committed. Preserve the original Apply report. Resolve the reported issue, then use `-VerifyOnly` with that original Apply report. If the report says `blocked_after_commit`, stop and investigate before any further action.
