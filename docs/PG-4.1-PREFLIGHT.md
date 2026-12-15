# PG-4.1 — Authentication and Account Inventory / Preflight

**Priority:** Critical  
**Implementation status:** Implemented in the supplied PG-4.1 source bundle; Windows/live-database execution is still required for acceptance.  
**Scope:** Read-only inventory and readiness checks. No data migration is performed.

## 1. Purpose

PG-4.1 inventories the existing SQLite authentication/account data and determines whether the source and an isolated PostgreSQL target are ready for PG-4.2. It is deliberately separate from the FastAPI runtime and is not exposed as an HTTP route.

The source SQLite database remains authoritative. PG-4.1 does not change the selected application backend and does not authorize a production cutover.

## 2. Table ownership and scope

PG-4.1 examines these account-owned tables:

| Table | PG-4 ownership | Inventory purpose |
|---|---|---|
| `users` | PG-4 | Accounts, profile fields, password hashes, admin/activation state, TOTP ciphertext and avatar metadata/blob sizes. |
| `join_requests` | PG-4 | Pending/denied/approved registration state, purge markers, submitted profile and credential completeness. |
| `login_challenges` | PG-4 | Outstanding and expired authentication challenges, attempts and account references. |
| `sessions` | PG-4 | Unexpired/expired session counts and account references. |
| `user_settings` | PG-4 | Account preferences. |
| `privacy_exceptions` | PG-4 | Per-user privacy exceptions and relationship validity. |
| `security_state` | Limited cross-phase prerequisite | Reads only `bootstrap_completed`; it does not inventory or migrate audit/security state owned by PG-7. |

The following remain out of scope: `blocked_users` and messaging/group relationships (PG-5); files, uploads and polls (PG-6); recovery codes, verification grants, rate-limit state, security events and audit-chain records (PG-7).

## 3. Source safety controls

The source SQLite file is opened using SQLite URI `mode=ro`. The connection also enables `PRAGMA query_only=ON`, verifies that setting, and begins a consistent read transaction before inventory queries. The tool does not call the application's SQLite initialization path and does not apply SQLite migrations.

The tool rejects a source database that is a symbolic link or Windows reparse-point file. It checks the current SQLite schema against the pinned PG-4 column contract and reports missing tables/columns rather than repairing them.

The connection is rolled back and closed in a `finally` block. SQLite integrity and foreign-key checks are read-only. WAL/SHM sidecars must remain accessible if the source database is in WAL mode; the tool never checkpoints or deletes them.

## 4. TOTP key safety

If encrypted active or pending TOTP values exist, PG-4.1 requires the existing `<SQLite directory>/totp.key` (or an explicitly supplied `--totp-key`). It validates the key format and decrypts each stored encrypted TOTP value in memory. Plaintext seeds are discarded immediately and are never written to the report or logs.

The tool never creates, rotates, replaces, or copies the key. A missing key, invalid key, or decryption mismatch is a blocking issue. The original key must be restored from the protected backup; do not generate a replacement. On Windows, also inspect the key's NTFS ACL with `Get-Acl` and verify that broad principals such as `Everyone`, `Users`, and `Authenticated Users` do not have read/write access; this preflight validates decryptability but does not rewrite or certify Windows ACLs.

## 5. Checks performed

- SQLite `integrity_check`.
- SQLite `foreign_key_check` across the source database.
- Required table and column inventory.
- Account counts, administrator/activation state, TOTP enrollment counts and avatar byte totals.
- Case-insensitive duplicate/empty username checks and missing password-hash checks (counts only).
- Pending registration collisions against existing users.
- Registration status validity and purged-record residual-data check.
- Session and login-challenge expiry counts, invalid lifetime checks, attempts checks and orphan checks.
- User-settings/privacy-exception counts and reference validity.
- One-way `bootstrap_completed` marker state.
- TOTP key availability, format and decryptability when encrypted values exist.
- Optional PostgreSQL schema/role/SELECT readiness using a server-enforced read-only transaction.

A PostgreSQL readiness check validates the existing PG-3 schema using `app.database.backends.postgresql_schema.validate_postgresql_schema`. It checks the current identity is the restricted `xaciona_app` role, is not a superuser, does not inherit privileges or hold PostgreSQL role memberships, cannot create databases/roles, replicate, bypass RLS, create in the schema, or create database TEMP objects, has schema usage and has SELECT access to the PG-4 account tables, and cannot SELECT the migration ledger. It does not read application rows or access the migration ledger contents.

## 6. Reports and privacy

The report contains counts, schema names/columns, issue codes, validation statuses, PostgreSQL database/role names and a source filename. It does not contain usernames, password hashes, token hashes, session IDs, CSRF hashes, IP addresses, user-agent strings, TOTP seeds/keys, avatar bytes or file contents.

The Windows wrapper writes reports under:

`%LOCALAPPDATA%\XACIONA\PG41-Preflight`

The Python report writer refuses to overwrite an existing report. Generated reports should remain local and must not be committed unless they have been reviewed and sanitized.

## 7. Windows execution

Run from the XACIONA project root using the same Windows user profile that owns the existing DPAPI-protected PostgreSQL credentials:

```powershell
.\scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1
```

The default PostgreSQL target is the isolated `xaciona_pg39_test` database and the `xaciona_app` role. The wrapper does not start/stop PostgreSQL; it checks the existing service and listener, decrypts the existing app credential through the DPAPI helper, sets process-scoped environment variables, invokes the Python preflight, and restores the original environment in `finally`.

To inventory only SQLite and skip PostgreSQL connectivity:

```powershell
.\scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1 -SkipPostgreSQL
```

To use an explicitly selected SQLite file:

```powershell
.\scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1 -SQLitePath 'C:\path\to\officechat.db'
```

The optional PostgreSQL database name must start with `xaciona_pg`; the wrapper refuses a non-test database name. It does not accept database passwords on the command line.

The Python entry point can also be invoked directly:

```powershell
.\.venv\Scripts\python.exe .\scripts\database\pg4_preflight.py --check-postgresql
```

Use `--report <new-file-path>` to save a sanitized JSON report. If `--sqlite-path` is omitted, the current `app.database.config` data-directory resolution is used.

## 8. Exit status

- `0`: source checks passed or passed with non-blocking warnings; if PostgreSQL was requested, its readiness check also passed.
- `2`: blocked preflight or execution/configuration failure.

Do not proceed to PG-4.2 while status is `blocked`. Review every warning before proceeding. A `passed_with_warnings` result requires an explicit operator disposition documented in the PG-4 acceptance record.

## 9. Local unit tests

```powershell
python -m pytest tests/database_migration/test_pg4_preflight.py -q
```

Tests create temporary synthetic databases. They do not require the production SQLite database, TOTP key, PostgreSQL server, or DPAPI credentials.

## 10. Acceptance gate

PG-4.1 is accepted only when all of the following are true:

1. The preflight has been run on the real source SQLite database on the Windows host.
2. The source schema, integrity and foreign-key checks pass.
3. Any TOTP values are decryptable with the original key.
4. Account, request, session and challenge anomalies are either absent or explicitly remediated/dispositioned.
5. The isolated PostgreSQL target schema/role readiness check passes.
6. The JSON report confirms `writes_performed=false` and `cutover_authorized=false`.
7. The existing SQLite file and key material remain unchanged.
8. The sanitized report and operator disposition are retained locally.

PG-4.1 acceptance does not itself migrate any records. PG-4.2 will implement the user/account/credential import only after this preflight is accepted.

## 11. Redis architecture boundary

Redis is not required for PG-4.1 itself. The user approved optional Redis integration
for PG-4.2 runtime authentication protections: secondary login/TOTP rate
limiting, brute-force cooldowns, temporary OTP attempt counters and short-lived
challenge metadata. PostgreSQL remains authoritative for authentication and
account records; the PG-4.2 one-time user-data importer does not depend on Redis.

Redis is disabled by default. If enabled, use a dedicated ACL identity,
namespaced HMAC fingerprints only, bounded TTL/connection/timeouts, and TLS
with certificate/hostname verification for non-loopback connections. A Redis
outage falls back to persistent PostgreSQL/SQLite controls. User-profile and API
response caching and general distributed coordination are deferred to PG-8
after privacy-aware invalidation and performance review. See
`docs/PG-4.2-USER-CREDENTIAL-MIGRATION.md`.
