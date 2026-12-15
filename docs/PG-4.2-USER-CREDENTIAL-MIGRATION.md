# PG-4.2 — User and Authentication Credential Migration

**Priority:** Critical  
**Implementation status:** Code and synthetic tests implemented; live Windows/PostgreSQL acceptance pending.  
**Production cutover:** Not authorized. SQLite remains the active production database.

## 1. Scope

PG-4.2 imports only the core `users` records and the one-way
`security_state.bootstrap_completed` marker. It preserves user primary keys,
usernames, display names, biographies, avatar MIME/blob values, Argon2 password
hashes, administrator/activation state, timestamps, deactivation state,
encrypted active/pending TOTP values, and the TOTP replay counter.

It does not import `join_requests` (PG-4.3), `user_settings` or
`privacy_exceptions` (PG-4.4), `sessions` or `login_challenges` (PG-4.5),
recovery codes, verification grants, rate-limit/audit/security event state
(PG-7), groups/messages (PG-5), or files/polls (PG-6).

The `bootstrap_completed` marker is the only PG-7-owned state copied as a
cross-phase prerequisite. This preserves first-administrator setup protection;
no other `security_state` values are imported.

## 2. Preconditions

1. PG-4.1 must have a recent (`<=24h`) real-host report with overall and source
   statuses exactly `passed` (warnings are not accepted by PG-4.2).
2. The report must refer to the same source filename and exact isolated target
   database selected for PG-4.2.
3. Re-run PG-4.1 against the current source must still pass. The original
   `totp.key` must decrypt every encrypted active/pending TOTP value.
4. Create a separate, disposable PostgreSQL database named
   `xaciona_pg42_<suffix>` using the established PG-3 provisioning process.
   Apply the existing PG-3 schema/migration baseline. Do not point PG-4.2 at
   `xaciona`, production, or `xaciona_pg39_test`.
5. Run PG-4.1 against that exact PG-4.2 target using the read-only
   `xaciona_app` role. The target must have the expected schema and restricted
   runtime role.
6. PG-4.2 connects as `xaciona_migrator`, uses transaction-local
   `SET ROLE xaciona_owner`, and refuses an unexpected connected database or
   effective role.

Example PG-4.1 command (after the dedicated target has been provisioned):

```powershell
.\scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1 `
  -PostgreSQLDatabase 'xaciona_pg42_test'
```

## 3. Migration behavior and safeguards

- SQLite opens in URI read-only mode with `query_only` enabled and a consistent
  read transaction. The application initialization path is not invoked.
- Source TOTP ciphertext is copied byte-for-byte. The importer never decrypts,
  logs, displays, or regenerates TOTP secrets and never changes `totp.key`.
- Password hashes are copied byte-for-byte. No password reset or rehash occurs.
- Existing user IDs are inserted explicitly; the PostgreSQL identity sequence
  is reset to the imported maximum within the import flow.
- A PostgreSQL transaction-scoped advisory lock serializes PG-4.2 importers for
  this database. The actual import, bootstrap marker copy and reconciliation
  run in one PostgreSQL transaction.
- The target must be clean: only the schema migration ledger may contain its
  expected baseline record; application tables owned by other phases must be
  empty; `security_state` may contain only the exact source bootstrap marker.
- `users` must be empty for `--apply`. Use `--verify-only` to reconcile a prior
  successful import; never rerun `--apply` against an imported table.
- Deterministic typed SHA-256 digests compare every migrated user column,
  including binary avatar and encrypted TOTP values. Digests are held in memory
  and are not emitted to reports.
- Failure rolls back the PostgreSQL import transaction. SQLite is never written.
- Reports contain aggregate counts/booleans only. They exclude usernames,
  password hashes, token hashes, TOTP ciphertext/cleartext, avatar bytes,
  session details, IPs, and user-agent values.
- No command-line password arguments are accepted. The Windows wrapper reads
  the existing DPAPI-protected `xaciona_migrator` credential, injects it only
  into the child process environment, and restores the parent process values.

## 4. Execution

From the XACIONA project root, under the Windows profile owning the DPAPI
credential:

```powershell
# Default: dry run; no PostgreSQL writes.
.\scripts\database\windows\PG4-Run-UserCredentialMigration.ps1 `
  -PreflightReport '<path-to-pg41-report.json>'

# Apply only after reviewing a successful ready_for_apply dry-run.
.\scripts\database\windows\PG4-Run-UserCredentialMigration.ps1 `
  -PreflightReport '<path-to-pg41-report.json>' -Apply

# Reconcile an already imported target without writing.
.\scripts\database\windows\PG4-Run-UserCredentialMigration.ps1 `
  -PreflightReport '<path-to-pg41-report.json>' -VerifyOnly
```

The wrapper defaults to `xaciona_pg42_test`. It writes unique sanitized JSON
reports below `%LOCALAPPDATA%\XACIONA\PG42-Reports`. It does not create,
truncate, drop, or reset PostgreSQL databases. A report destination is never
overwritten.

Python-only entry point:

```powershell
.\.venv\Scripts\python.exe .\scripts\database\pg4_migrate_accounts.py `
  --sqlite-path '.\data\officechat.db' `
  --preflight-report '<path-to-pg41-report.json>' `
  --report '<new-report-path.json>'
```

The Python CLI defaults to dry-run. `--apply` performs the import; alternatively
`--verify-only` checks an existing import. These flags are mutually exclusive.

## 5. Acceptance criteria

- Dry-run returns `ready_for_apply`, `writes_performed=false`, and leaves the
  target unchanged.
- Apply returns `passed`, with exact user row count and digest equality,
  bootstrap marker equality, and identity sequence reset confirmation.
- Verify-only returns `passed` without modifying PostgreSQL.
- All existing account identifiers, password hashes, TOTP ciphertext,
  replay counters, profile fields, avatar blobs, flags and timestamps match.
- The source SQLite database and original key material remain unchanged.
- No unexpected records exist in tables assigned to PG-4.3/4.4/4.5, PG-5,
  PG-6, or PG-7.
- The migration report confirms `sqlite_source_modified=false` and
  `cutover_authorized=false`.
- Real application authentication checks are part of PG-4.6 acceptance; a
  successful data import alone does not close PG-4.

## 6. Redis architecture for PG-4.2 runtime authentication

PostgreSQL remains authoritative for accounts, password hashes, encrypted TOTP
secrets, recovery codes, durable sessions, revocation, audit records, and the
persistent rate-limit state. Redis is an optional, disposable secondary
service for ephemeral authentication protection and cross-worker consistency.
It is not used by the one-time PG-4.2 data importer itself.

PG-4.2 runtime integration adds Redis-backed secondary controls for:

- Login and TOTP request-budget checks.
- Brute-force cooldown counters.
- Temporary OTP challenge attempt counters.
- Short-lived challenge metadata (user ID and expiry only; the raw challenge
  token is never stored in Redis).

Every authentication challenge is still validated against its PostgreSQL
record. Redis cannot independently grant a login. PostgreSQL rate-limit buckets
and challenge-attempt records remain authoritative; Redis adds a second
cross-worker guard. If Redis is unavailable, the existing database-backed
protections continue. If Redis is explicitly enabled but `redis-py` is missing,
startup fails with a configuration error rather than silently pretending Redis
is active.

Redis is disabled by default. Install the optional dependency only when using
it:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-redis.txt
```

Configuration:

- `XACIONA_REDIS_ENABLED=1`
- `XACIONA_REDIS_URL=redis://<acl-user>:<url-encoded-secret>@127.0.0.1:6379/0`
  for loopback-only Redis, or `rediss://...` for non-loopback/TLS deployments.
- `XACIONA_REDIS_KEY_PREFIX=xaciona` (optional, bounded namespace).
- Connection count/timeouts are bounded by application settings.

A dedicated Redis ACL user is mandatory; the `default` ACL user is rejected.
Non-loopback Redis requires TLS with certificate and hostname verification.
Do not put the URL/password in Git, command-line arguments, logs, screenshots,
or a committed `.env` file. Supply it through the deployment's protected
secret-injection mechanism for the application process. Every XACIONA worker
sharing the same PostgreSQL/Redis deployment must use the same protected
`data/rate_limit.key`; its HMAC fingerprints must be consistent across workers.
Do not rotate this key while persisted rate-limit state exists; the application's
key-integrity marker is designed to detect accidental replacement.

Minimum command/key ACL shape for the current ephemeral operations (adapt the
password and server policy locally; never commit the literal secret):

```text
ACL SETUSER xaciona_runtime reset on >REPLACE_WITH_RANDOM_SECRET ~xaciona:* +ping +eval +hget +hset +pexpire +expire +exists +hincrby +del
```

The Redis user must not have administrative commands, `FLUSH*`, keyspace-wide
access, or `+@all`. Use a dedicated Redis database/instance and a non-default
ACL user. Lua scripts use only the explicitly passed namespaced keys and the
listed hash/expiry operations.

User-profile caching, API response caching, and general distributed
coordination are intentionally deferred to PG-8. They require separate
privacy-aware cache keys, explicit invalidation on account/profile/permission
changes, safe handling of authenticated response variation, bounded TTLs and
load measurements. No user profile or API response is cached by this PG-4.2
change.

## 7. Test coverage

Synthetic tests cover: clean/recent PG-4.1 report binding, isolated target
restriction, SQLite read-only source, valid TOTP ciphertext preservation, dry
run with no writes, atomic apply behavior, exact field reconciliation,
bootstrap marker preservation, sequence alignment, verify-only operation,
secret-free reports, Redis URL policy, Redis key fingerprinting, Redis rate
limits/challenge metadata and database fallback when Redis is unavailable.

Live acceptance remains required on the user's Windows/PostgreSQL host with the
actual source database, original TOTP key, DPAPI credential and Redis server
(if Redis is enabled).
