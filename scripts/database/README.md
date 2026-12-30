# XACIONA PostgreSQL provisioning scripts (PG-2.1 to PG-2.10)

This directory contains the PostgreSQL version policy, read-only local-instance
inventory, secure installer acquisition, unattended Windows installation,
XACIONA-specific Windows service management, database/role initialization,
DPAPI credential storage, and the automatic PG-3.3–PG-3.5 preparation runner.
PostgreSQL infrastructure and PG-3 runtime/regression acceptance are complete.
SQLite remains the selected production/source-of-truth backend through PG-9
and until the PG-10 production cutover gates are formally accepted. PG-3 through
PG-8 staging acceptance is complete. PG-9.1 and PG-9.2 are accepted. PG-9.2's
disposable PostgreSQL runtime run verified migrations `0001`–`0008` and reported
22 passed, 0 failed/errors/skips, zero known runtime gaps, and successful
disposable database/temporary-file cleanup. The run verified administrator
account deletion and member self-deletion under `xaciona_app`; staging and
production SQLite were not modified. PG-9.3.1 recovery preflight and migration-ledger
reconciliation are implemented: the historical PG-9.1 report remains a point-in-time
0005 record, passed PG-9.2 evidence is required, and the live staging/restore ledgers
are checked dynamically and read-only against the migration registry. PG-9.3
backup/restore and controlled restart acceptance are recorded in the roadmap.
PG-9.4 operational acceptance remains incomplete. See `../../docs/POSTGRESQL-MIGRATION-ROADMAP.md`
and `../../docs/development/AI-HANDOFF.md` for the current handoff. PG-4 began with a read-only
authentication/account inventory before data import.

The normal Windows user entry point is to double-click `start.bat`. It invokes
`bootstrap-xaciona.ps1`, which prepares Python and dependencies and then calls
`ensure-postgresql-stack.ps1`. The standalone `--prepare-postgresql` and
`--download-postgresql` switches are troubleshooting/operator utilities; they
are not required for ordinary first-run setup.

## Pinned installer policy

The approved initial Windows artifact is:

- Product: PostgreSQL 18.7
- EDB packaging revision: 3
- Platform: Windows x64
- File: `postgresql-18.7-3-windows-x64.exe`
- SHA-256: `9ee23b8c189ea41d04c7b65d71cdaead1ed09255ebf038cc6b36e0d1d40b5980`
- Authenticode signer certificate simple name must equal `EnterpriseDB Corporation` and the
  Windows signature status must be `Valid`.

PostgreSQL 19.0 is the newest PostgreSQL major release, but the PostgreSQL
community Windows-installer matrix currently lists EDB-tested Windows platforms
for PostgreSQL 18 and earlier, not 19. XACIONA therefore pins the latest
verified 18.7 Windows installer instead of assuming a PostgreSQL 19 Windows
installer is supported. PostgreSQL 18 remains in upstream support.

The exact expected checksum is checked into `common/installer-manifest.json`.
The provisioner also fetches EDB's `.sha256` sidecar and requires it to agree
with the checked-in pin before accepting a cached or newly downloaded file.

## PG-2.2: read-only detection

Run from a Windows PowerShell 5.1 or PowerShell 7 session:

```powershell
.\scripts\database\windows\detect-postgresql.ps1 -AsJson
```

The detector first verifies the host is Windows 11 x64, Windows Server 2022
x64, or Windows Server 2025 x64. It inventories standard EDB installation
registry entries, PostgreSQL Windows services, and standard installation
directories. It reports binary version metadata, service name/state, executable
and data paths, configured port and loopback TCP listener state.
Multiple PostgreSQL clusters sharing one binary directory are counted as
separate candidates by service/data directory; generic PATH discovery does not
create duplicate candidates for a known instance.

Statuses include `NotInstalled`, `Compatible`, `Incompatible`, `Ambiguous`,
`PortConflict`, `ServiceNotRegistered`, `NotReady`,
`IncompleteInstallation`, `ListenerOwnerUnknown`, and `ServiceTransition`.
The current detector does not start/stop services, execute discovered
PostgreSQL binaries, make configuration changes, or select one of multiple
detected instances. It checks TCP listener presence only; it does not claim
that a database connection/authentication check has passed.

Detection is best-effort for `postgresql.conf` and `postgresql.auto.conf`.
Included external configuration files are not expanded. The authoritative
server version and effective settings will be re-checked by a later connection
and health-check phase before any application use.

## PG-2.3: acquire and verify the installer

```powershell
.\scripts\database\windows\resolve-installer.ps1 -AsJson
```

The script:

1. Validates the fixed manifest and HTTPS host/path allowlist.
2. Retrieves EDB's checksum sidecar and compares it with the pinned hash.
3. Downloads the exact installer into `%LOCALAPPDATA%\XACIONA\InstallerCache`
   using a directory ACL restricted to the current Windows user and SYSTEM.
4. Verifies file size, SHA-256 and Authenticode signature status/publisher.
5. Reuses an existing cached file only after it passes all checks.
6. Returns the verified artifact path without executing it.

Any missing/malformed checksum, mismatch, invalid signature, unexpected signer,
any HTTP redirect, unexpected response status or download failure stops the process; the pinned canonical EDB URL must respond directly. The file is not
executed by PG-2.3.

## Tests

Python manifest tests:

```bash
python -m pytest tests/database_provisioning -q
```

PowerShell helper tests require Pester 5:

```powershell
Invoke-Pester .\tests\database_provisioning\powershell\Provisioning.Common.Tests.ps1
```

PG-2.2 and PG-2.3 have not yet been run on a Windows host in this development
environment. A real Windows verification run is still required before this
work can be marked platform-accepted.

## PG-2.4: unattended PostgreSQL installation

On a supported 64-bit Windows host, run from 64-bit Windows PowerShell 5.1 or
PowerShell 7:

```powershell
.\scripts\database\windows\install-postgresql.ps1
```

The script revalidates the pinned SHA-256 and Authenticode publisher before
execution. It first runs the read-only detector. A fresh installation proceeds only when
the result is `NotInstalled`. An already-present compatible instance is reused
only when its service name, binary directory, data directory and port match the
XACIONA-managed configuration, and it passes PG-2.5 authenticated readiness.
Other compatible installations are not silently adopted; ambiguous,
incompatible or incomplete states fail closed. The installer checks the
selected TCP port and refuses to stop another process to free it.

A UAC consent prompt is requested for the elevated install worker. The EDB
installer runs unattended using a temporary option file protected by a
current-user/SYSTEM ACL. The database bootstrap superuser password is random
and is protected with Windows DPAPI in
`%LOCALAPPDATA%\XACIONA\Secrets\postgresql-superuser-bootstrap.dpapi` for the
installing Windows user. The Windows PostgreSQL service-account password is a
separate random value held only in the protected installer option file and is
not retained by XACIONA. The option file is removed after the installer
returns. No password is placed in process arguments or console output. UAC
elevation under a different Windows account is rejected so the DPAPI secret
remains bound to the original user's profile.

The default paths and service identity are:

- Installation: `%ProgramFiles%\PostgreSQL\18`
- Data directory: `%ProgramFiles%\PostgreSQL\18\data`
- Service: `XacionaPostgreSQL18`
- Dedicated Windows service account: `xaciona_pgsvc18`
- PostgreSQL superuser: `postgres`
- TCP port: `5432`

The installation script automatically invokes PG-2.5 service hardening and
readiness checks before it reports a fresh installation as successful. It
does not enable PostgreSQL as the XACIONA application backend; SQLite remains
active until later migration phases are accepted.

## PG-2.5: PostgreSQL Windows service management

Ensure the XACIONA-managed service is configured and running (requires an
elevated PowerShell session):

```powershell
.\scripts\database\windows\ensure-postgresql-service.ps1 -Action EnsureRunning
```

Inspect its current state (read-only):

```powershell
.\scripts\database\windows\ensure-postgresql-service.ps1 -Action Status
```

Other supported actions are `Start`, `Stop`, and `Restart`. The script validates
the exact service name, `pg_ctl.exe` path, data-directory path, PostgreSQL
major/minor policy and dedicated service account before acting. It never selects
or stops a generic/unrelated PostgreSQL service.

For the XACIONA-owned cluster, the manager maintains a marked configuration
block setting `listen_addresses = '127.0.0.1'`,
`password_encryption = 'scram-sha-256'`, and the selected port. It prepends a
marked `pg_hba.conf` rule requiring SCRAM-SHA-256 from `127.0.0.1/32`. Original
configuration files are backed up once with the suffix
`.xaciona-pg25.bak`; subsequent runs update only XACIONA's marked block. A
conflicting `postgresql.auto.conf` override causes a fail-closed error rather
than silently overriding an `ALTER SYSTEM` setting.

After startup, the manager waits for the Windows service and `pg_isready`, then
uses `psql` with the DPAPI-protected bootstrap credential supplied only through
the child process environment to verify the effective server settings. It does
not put the credential in command-line arguments or output. Run the script
under the same Windows user profile that installed PostgreSQL so that the
DPAPI-protected bootstrap secret can be decrypted. PG-2.7 will formalize the
application credential provider and its runtime identity/access model.

PG-2.4 and PG-2.5 have not yet been accepted on a real Windows VM in this
execution environment. Run the Pester suite and perform clean-host, repeat-run,
port-conflict and existing-installation tests before treating the subphases as
platform-verified.

PowerShell tests (Windows PowerShell 5.1 or PowerShell 7 with Pester 5):

```powershell
Invoke-Pester .\tests\database_provisioning\powershell\Provisioning.Common.Tests.ps1
```

Python structural/manifest tests:

```bash
python -m pytest tests/database_provisioning -q
```


## PG-2.6: initialize the XACIONA database and roles

Run under the same Windows user profile that performed PG-2.4, using 64-bit
Windows PowerShell 5.1 or PowerShell 7:

```powershell
.\scripts\database\windows\initialize-xaciona-database.ps1 -AsJson
```

The initializer first invokes PG-2.5 in read-only `Status` mode and requires the
exact XACIONA service, binary/data paths, dedicated service account, loopback
listener and authenticated SCRAM readiness to pass. It then acquires a per-user
exclusive initialization lock and authenticates to the cluster as the bootstrap
`postgres` account using the DPAPI-protected bootstrap credential.

The initial database objects are:

| Object | Login | Responsibility |
|---|---:|---|
| `xaciona_owner` | No | Owns the `xaciona` database and `xaciona` schema. |
| `xaciona_migrator` | Yes | Future schema-migration identity; can explicitly `SET ROLE xaciona_owner`. |
| `xaciona_app` | Yes | Runtime identity; at this stage it receives database `CONNECT` only. |
| `xaciona` database | — | UTF-8 database owned by `xaciona_owner`. |
| `xaciona` schema | — | Application schema owned by `xaciona_owner`. |

The login roles are `NOINHERIT`, `NOSUPERUSER`, `NOCREATEDB`, `NOCREATEROLE`,
`NOREPLICATION` and `NOBYPASSRLS`. The migrator's owner-role membership is
`ADMIN FALSE, INHERIT FALSE, SET TRUE`: it has no owner privileges by default,
but can deliberately assume the owner role for a migration operation. The app
role is not granted schema usage/create privileges at the PG-2.6 baseline;
PG-3 will add only the schema/table/sequence privileges needed by the runtime.

The operation is retry-safe: it creates only missing roles/database/schema,
checks existing ownership and role attributes, never drops or reinitializes
objects, and never resets an existing PostgreSQL role password. If an expected
login role exists but its DPAPI credential is missing or undecryptable, it
fails closed and requires an explicit operator recovery procedure.

Passwords are supplied to `psql` through the child process environment for
authentication and through redirected standard input for role creation. They
are not passed as command-line arguments and are not written into a plaintext
SQL file. Diagnostics redact the generated/loaded password values. The
initializer tests both login credentials and the migrator's `SET ROLE` ability.

## PG-2.7: secure credential storage

Credential files are stored in:

```text
%LOCALAPPDATA%\XACIONA\Secrets\
```

| File | Role |
|---|---|
| `postgresql-superuser-bootstrap.dpapi` | Provisioning bootstrap superuser (`postgres`) |
| `postgresql-xaciona-migrator.dpapi` | Schema migration login |
| `postgresql-xaciona-app.dpapi` | Runtime application login |
| `postgresql-credential-index.json` | Non-secret index describing provider, scope and filenames |

Each password is an independent cryptographically random value, protected as a
PowerShell `SecureString` using Windows DPAPI **CurrentUser** scope. The secrets
directory and credential files receive explicit NTFS ACLs for the provisioning
Windows user and SYSTEM. The index contains no passwords. Existing credentials
are decrypted and reused; they are never automatically rotated or overwritten.

This is deliberately a per-user credential store. Until a later runtime
credential-provider/launcher integration is delivered, XACIONA's future
PostgreSQL application process must run under the same Windows user identity
that provisions the secrets, or PG-2.8/PG-4 must introduce a separately tested
service-identity handoff. Do not copy these DPAPI files to another Windows
account or machine; CurrentUser DPAPI data is bound to the creating user
profile. The application must never use the `postgres` bootstrap credential.

The credential module is imported through `Xaciona.PostgreSQLCredentials.psd1`; its root module is `Xaciona.PostgreSQLCredentials.psm1`, and it declares `Xaciona.PostgreSQLProvisioning.psm1` as a nested script-module dependency. Both the credential manifest and the standalone provisioning manifest declare `Microsoft.PowerShell.Security` in `RequiredModules`. The provisioning root invokes `Microsoft.PowerShell.Security\Get-AuthenticodeSignature` and `Microsoft.PowerShell.Security\Set-Acl` with explicit module qualification. This avoids relying on ambient command lookup or importing dependencies from inside a `.psm1` root module. The root module deliberately
provides no command that prints passwords to the console. PG-2.6's initializer
is currently the only consumer of the application/migrator secrets. PG-3.1
and PG-3.2 now provide the Psycopg 3 driver adapter and PostgreSQL connection
lifecycle, but that adapter currently reads its host/user/password from the
existing `XACIONA_DB_*` or `DATABASE_*` environment settings. It does not
attempt to decrypt these DPAPI files. The DPAPI-to-Python credential-provider
and launcher handoff remain a separate application-integration task; never
export these passwords in normal logs or plaintext configuration files.

## PG-2.6/PG-2.7 test commands

Python structural tests (not a substitute for PowerShell/runtime verification):

```bash
python -m pytest tests/database_provisioning tests/database -q
```

PowerShell syntax and helper tests (Windows PowerShell 5.1 or PowerShell 7 with
Pester 5):

```powershell
Invoke-Pester .\tests\database_provisioning\powershell\Provisioning.Common.Tests.ps1
```

A real PostgreSQL 18 Windows VM run is still required to validate first-run
creation, rerun preservation, partial-failure retry, DPAPI decryption under the
same user, and authenticated app/migrator connections. No PostgreSQL install or
database initialization was performed in this development environment.


## PG-2.9/PG-2.10: one-click application startup and Windows acceptance

Normal users double-click `start.bat`. On Windows x64, the launcher checks
for a compatible CPython 3.10–3.14 runtime, downloads/verifies the pinned
CPython 3.14.11 runtime when needed, creates/reuses the project `.venv`, and
installs dependencies only when required. It then runs
`scripts/database/windows/ensure-postgresql-stack.ps1`, which automatically
verifies/downloads the pinned EDB installer, installs/reuses the supported
PostgreSQL 18 cluster, configures localhost-only/SCRAM, initializes the
`xaciona` database and DPAPI roles, validates/deploys PG-3.3, applies/verifies
the PG-3.4 migration baseline, and runs the live PG-3.5 compatibility smoke
tests. It finally starts the XACIONA app on SQLite. Unknown or ambiguous
PostgreSQL installations fail closed. First-time service installation or
configuration can trigger one UAC prompt under the same Windows user whose
DPAPI secrets are used.

The PG-2.10 acceptance harness remains a separate Windows test tool:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\tests\windows\Invoke-PG2Acceptance.ps1
```

It runs the full Pester directory, focused Python tests and a normal
`start.bat --help` smoke check. To run actual PostgreSQL installation and repeat
provisioning tests, use only a disposable Windows VM and explicitly pass:

```powershell
.\tests\windows\Invoke-PG2Acceptance.ps1 -ProvisionPostgreSQL -Confirm
```

The latter can install a Windows PostgreSQL service on the acceptance host. It
requires confirmation, checks that SQLite data and DPAPI credentials are
preserved across repeat provisioning, and writes a JSON report under
`tests\windows\reports`. Use a disposable Windows VM for a fresh-install
acceptance run. Ordinary double-click startup does run the idempotent
PostgreSQL preparation workflow, but it never changes application traffic from
SQLite during PG-3 preparation.


## PG-3.1–PG-3.5: PostgreSQL preparation and compatibility

PG-3.1 adds Psycopg 3 as a lazy runtime driver. SQLite startup does not import
Psycopg unless a PostgreSQL connection is requested.

PG-3.2 registers `PostgreSQLBackend` with the database manager and implements
the shared connection, cursor, row, transaction, health-check and error
contracts. The backend is prepared but does not yet authorize production
application cutover.

PG-3.3 defines and validates the PostgreSQL application schema, including the
required application tables, indexes, keys and constraints. Its Windows
one-click validator checks the required table/column/index inventory.

PG-3.4 adds a versioned migration registry, checksums, migration status and a
migrator-only runner. The PG-3.3 schema baseline is registered as version
`0001` only after schema validation. Repeated migration checks are idempotent.

PG-3.5 adds reviewed compatibility for the inventoried SQLite SQL patterns.
Unsafe `INSERT OR REPLACE` semantics are rejected rather than silently mapped.
A live transactional smoke check exercises qmark parameters, generated IDs,
`executemany`, conflict-ignore, case-insensitive ordering, and transaction
cleanup against PostgreSQL without changing application rows.

The normal Windows `start.bat` flow automatically runs the PG-3.3 schema
validator/deployer, PG-3.4 migration runner, and PG-3.5 live smoke checks after
PostgreSQL service/database preparation. The smoke tests use the protected
`xaciona_migrator` credential and assume `xaciona_owner`; the application role
remains at the least-privilege preparation baseline and is not used for these
checks.

**Production cutover is not complete.** PostgreSQL infrastructure (PG-3.1–PG-3.8)
and PG-3.9 runtime/regression acceptance are complete for the isolated test
configuration. PG-4 through PG-8 staging migrations are accepted. PG-9.1,
PG-9.2 and PG-9.3 are accepted. Implementation for PG-9.4.1–PG-9.4.6 is
present: staging inventory, monitoring/alert policy checks, DPAPI evidence,
TLS/retention/integrity controls, capacity/runbook checks, drills and final
acceptance validation. Actual Windows staging evidence, policy/owner approvals,
alert delivery, integrity/retention evidence, worker confirmation, runbook
reviews, drills and sign-off remain. PG-9.5 HTTP/WebSocket load/soak testing
and PG-9.6 consolidated acceptance remain.
PG-11 backup/recovery management remains a separate follow-on phase. PG-9.3
verified a valid contiguous staging migration prefix and an exact source/restore
ledger match; staging does not need to be at the newest migration registered by
the application. Do not select `XACIONA_DB_BACKEND=postgresql` for production
until PG-10 is formally authorized and accepted.

Focused validation command:

```bash
python -m pytest tests/database tests/database_provisioning -q
```

The Python tests validate source behavior and contracts. They do not replace a
real Windows/UAC/DPAPI/EDB installer acceptance run or live PostgreSQL startup
checks.

## PG-4.1: read-only authentication/account preflight

PG-4.1 does not migrate data. It inventories the configured SQLite
`officechat.db` in read-only URI mode, enables SQLite `query_only`, and checks
the PG-4 account-table contract, database integrity, foreign keys, account and
registration states, sessions, login challenges, privacy relationships, the
one-way first-administrator bootstrap marker, and the original TOTP key when
encrypted TOTP data exists. It optionally checks the isolated PostgreSQL target
using the restricted `xaciona_app` role in a read-only transaction. It verifies that the runtime role cannot create database/schema objects, create temporary DB objects, bypass RLS, inherit elevated role privileges, assume other roles through role membership, or read the schema-migration ledger.

Run from the project root under the Windows profile that owns the existing
DPAPI PostgreSQL credential:

```powershell
.\scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1
```

By default, the PostgreSQL check targets `xaciona_pg39_test`. The wrapper never
starts/stops PostgreSQL and does not accept passwords on the command line. Use
`-SkipPostgreSQL` for SQLite-only inventory or `-SQLitePath` to select an
explicit SQLite source file. Reports are written under
`%LOCALAPPDATA%\XACIONA\PG41-Preflight` and should remain local.

The Python-only unit suite is:

```powershell
python -m pytest tests/database_migration/test_pg4_preflight.py -q
```

Read `docs/PG-4.1-PREFLIGHT.md` before running the tool. Do not proceed to
PG-4.2 while the preflight is blocked. PG-4.1 never writes to either database,
never generates/replaces `totp.key`, and never authorizes cutover.

## PG-4.2: user and authentication credential migration

PG-4.2 imports only `users` and the `security_state.bootstrap_completed`
bootstrap guard. It preserves user IDs, password hashes, encrypted TOTP data,
replay counters, profile fields, avatar blobs and timestamps. It does not import
join requests, settings/privacy, sessions/challenges, recovery codes or PG-7
security/audit records.

Provision a fresh isolated `xaciona_pg42_<suffix>` database with the established
PG-3 schema/migration baseline. Run PG-4.1 against the same database:

```powershell
.\scripts\database\windows\PG4-Run-AuthAccountPreflight.ps1 `
  -PostgreSQLDatabase 'xaciona_pg42_test'
```

PG-4.2 requires the PG-4.1 report to be no more than 24 hours old and have
`status=passed` (warnings are not accepted). Then run the dry-run:

```powershell
.\scripts\database\windows\PG4-Run-UserCredentialMigration.ps1 `
  -PreflightReport '<path-to-pg41-report.json>'
```

Only after reviewing `ready_for_apply` should the operator run with `-Apply`.
Use `-VerifyOnly` after a successful import. The wrapper uses the existing
DPAPI-protected `xaciona_migrator` credential, target database
`xaciona_pg42_test` by default, and writes sanitized reports to
`%LOCALAPPDATA%\XACIONA\PG42-Reports`. See
`docs/PG-4.2-USER-CREDENTIAL-MIGRATION.md` for complete safeguards and tests.

### Optional Redis runtime service

Redis is optional and disabled by default. PG-4.2 integrates Redis only as a
disposable secondary layer for login/TOTP request budgets, brute-force cooldowns,
temporary OTP attempt counters and challenge metadata. PostgreSQL remains the
source of truth and the actual PostgreSQL challenge record is required to
complete authentication. Redis outage falls back to durable database-backed
protections. A Redis operation failure opens a local fallback circuit; restart
XACIONA after Redis is restored to re-enable the optional service. Install
`requirements-redis.txt` only when enabling Redis.

All workers sharing the same deployment must use the same protected
`data/rate_limit.key`; do not rotate it while rate-limit records exist.
Use a dedicated Redis ACL user (not `default`), an `xaciona:*` key namespace,
loopback-only `redis://` or verified-TLS `rediss://` for remote connections.
Supply the URL through protected process-level secret injection; do not commit
credentials or place them in command-line arguments. User-profile/API-response
caching and general distributed coordination are deferred to PG-8. See the
PG-4.2 guide for the minimum ACL command/key permissions and operational policy.

## PG-4.3–PG-4.6: combined account-state migration and acceptance

PG-4.3 through PG-4.6 are delivered through one orchestrated pipeline rather than
four independent importer runs. PG-4.2 must already be applied and independently
verified; its `users` rows and `security_state.bootstrap_completed` marker are
rechecked before this stage. This phase imports only:

- PG-4.3: every `join_requests` row, preserving status, denial counters and
  `data_purged` semantics. It never restores fields that were already purged.
- PG-4.4: explicit `user_settings` and `privacy_exceptions` rows. User profile,
  biography and avatar fields were already copied with `users` in PG-4.2.
- PG-4.5: unexpired `sessions` and `login_challenges`; expired rows are counted
  as intentional exclusions and remain untouched in SQLite.
- PG-4.6: complete digest/FK/bootstrap/sequence reconciliation and an actual
  application-role session resolver probe through `app.auth_context`.

All five table sets are imported in one PostgreSQL transaction. A failed
constraint or reconciliation check rolls back the entire import. The wrapper
then tests a synthetic valid, expired and revoked session using the real
`xaciona_app` identity and removes all temporary probe rows. This runtime probe
is not a complete HTTP password/TOTP/browser login test. Redis is not used by
this data migration and remains non-authoritative.

Run from the project root with the same Windows profile that owns the DPAPI
credentials. The two prerequisite reports from this host must be less than 24
hours old and refer to the same SQLite source and `xaciona_pg42_test` database.
The PG-4.2 prerequisite must be its successful **verify-only** report.

```powershell
$PG41 = "$env:LOCALAPPDATA\XACIONA\PG41-Preflight\PG41-preflight-20261215-172809-711-82a5b672.json"
$PG42 = "$env:LOCALAPPDATA\XACIONA\PG42-Reports\PG42-users-20261215-173522-814-bff90422.json"

# 1. Dry-run: no migrated-row writes. Review all counts/exclusions.
.\scripts\database\windows\PG4-Run-AccountStateMigration.ps1 `
  -PreflightReport $PG41 `
  -UserMigrationReport $PG42

# 2. Apply once, only after the dry-run is reviewed.
.\scripts\database\windows\PG4-Run-AccountStateMigration.ps1 `
  -PreflightReport $PG41 `
  -UserMigrationReport $PG42 `
  -Apply

# 3. Verify the committed data against the original apply report.
$StateApplyReport = '<full-path-to-original-PG43-46-account-state-apply-report.json>'
.\scripts\database\windows\PG4-Run-AccountStateMigration.ps1 `
  -PreflightReport $PG41 `
  -UserMigrationReport $PG42 `
  -StateMigrationReport $StateApplyReport `
  -VerifyOnly
```

The default mode is dry-run. Apply is one-time; do not repeat it after a
successful/committed import. If the wrapper reports a PG-4.6 runtime failure
after data commit, keep the combined apply report and use `-VerifyOnly` after
resolving the runtime issue. The data report and runtime report are stored under
`%LOCALAPPDATA%\XACIONA\PG43-46-Reports`; keep them local and do not commit them.

Python unit tests:

```powershell
.\.venv\Scripts\python.exe -m pytest -q `
  tests\database_migration\test_pg4_account_state.py `
  tests\database_migration\test_pg4_accounts.py `
  tests\database_migration\test_pg4_preflight.py
```

Read `docs/PG-4.3-4.6-ACCOUNT-STATE-MIGRATION.md` for complete table ownership,
source-protection, report and acceptance details. Host acceptance is pending
until the combined command completes on the Windows/PostgreSQL staging host.


## PG-9.3 — accepted staging backup/restore and restart recovery

PG-9.3 passed on 28 December 2026 against the local staging database `xaciona_pg42_test`. The final recovery report is `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`; the restart attestation is `PG93-restart-drill-20261228-110915-809-ce094c86da33.json`. Both remain in `%LOCALAPPDATA%\XACIONA\PG9-Reports` and must not be committed.

The final run created a 762,905-byte PostgreSQL custom-format backup (SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`), restored 34 tables, matched source and restore migration ledgers at `0006`, verified the audit chain and cryptographic key markers, decrypted two TOTP ciphertexts, and matched the durable-data manifest. The five missing historical PG-6.3 payload identities matched `pg6_waived_file_payloads.json`; unknown missing identities, orphaned payloads and size mismatches were zero.

The restart drill verified an operator-performed PostgreSQL restart, changed postmaster start time, existing application pool reconnection, successful read-only query and unchanged row-count snapshot. The utility did not restart the service or write to the database. Ensure other staging writers are quiesced during a future drill. Restarting the PostgreSQL Windows service affects all databases hosted by that instance.

The source staging database and paired source keys/files were not modified. Production SQLite was not modified. The accepted source ledger remains `0001`–`0006`; `0007` and `0008` were applied to the PG-9.2 disposable runtime clone, not staging. Do not advance staging simply to make it match the newest application migration registry.

See `docs/PG-9.3-DISASTER-RECOVERY.md` for the full runbook, `docs/PG-9.3-ACCEPTANCE.md` for the accepted evidence, and `docs/POSTGRESQL-MIGRATION-ROADMAP.md` for subsequent PG-9.4–PG-9.6 work. PG-9.4.1–PG-9.4.6 implementation is delivered; host evidence and operator acceptance remain. PG-11 remains the broader ongoing backup-management phase; PG-10 production cutover remains unauthorized.

## PG-9.4.2 — monitoring policy evaluation

The standalone monitoring pipeline is:

```powershell
python .\scripts\database\pg94_monitoring.py `
  --inventory-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\<inventory>.json" `
  --policy "$env:LOCALAPPDATA\XACIONA\PG9-Operations\PG94-Monitoring-Policy.json" `
  --output-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\<monitoring>.json"

# Dry-run first. No network request is made without --dispatch.
python .\scripts\database\pg94_alert_dispatch.py `
  --monitoring-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\<monitoring>.json" `
  --policy "$env:LOCALAPPDATA\XACIONA\PG9-Operations\PG94-Monitoring-Policy.json" `
  --state-file "$env:LOCALAPPDATA\XACIONA\PG9-Operations\PG94-Alert-State.json" `
  --output-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\<dispatch>.json"

# Only after policy approval and endpoint review, run the same command with --dispatch.
# Acknowledge an active metric with --ack-metric <metric_name>.
python .\scripts\database\pg94_dashboard.py `
  --monitoring-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\<monitoring>.json" `
  --dispatch-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\<dispatch>.json" `
  --output-html "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG94-dashboard.html"
```

Set `delivery_mode=https_webhook` only after approval. Configure the URL values in the three named process environment variables (`XACIONA_PG94_WARNING_WEBHOOK_URL`, `XACIONA_PG94_CRITICAL_WEBHOOK_URL`, `XACIONA_PG94_ESCALATION_WEBHOOK_URL`) using the approved secret store. The policy stores environment variable names only. The dispatcher validates HTTPS endpoints, does not follow redirects, and never writes endpoint values to reports. Keep the state and reports in the restricted local operations directory.

`pg94_monitoring.py` evaluates sanitized PG-9.4.1 inventory reports against the standalone monitoring policy. `pg94_alert_dispatch.py` optionally dispatches approved warning/critical HTTPS webhooks and manages acknowledgement/escalation state; it requires an explicit `--dispatch` flag and uses webhook URLs only from process environment variables. `pg94_dashboard.py` produces a static HTML snapshot without scripts or external assets. The consolidated PG-9.4 acceptance path is `pg94_operations.py` with `PG94-Operations-Policy.template.json`; it validates all PG-9.4.2–PG-9.4.6 policy/evidence in one report and requires three Windows identity verifier reports: application runtime (`PG94-Test-CredentialStore.ps1`), migration (`PG94-Test-RoleCredentialStore.ps1 -RoleName xaciona_migrator`), and database administration (`PG94-Test-RoleCredentialStore.ps1 -RoleName postgres`). The consolidated evaluator remains offline and verifies the three identities are distinct.

```powershell
$policy = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports\pg94-monitoring-policy.json'
$inventory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports\PG94-operational-readiness-<timestamp>-<runid>.json'
$output = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports\PG942-monitoring-<timestamp>.json'
& ".\.venv\Scripts\python.exe" ".\scripts\database\pg94_monitoring.py" `
    --inventory-report $inventory --policy $policy --output-report $output
```

For consolidated acceptance, start from `scripts/database/PG94-Operations-Policy.template.json`; the PowerShell acceptance launcher copies it to `%LOCALAPPDATA%\XACIONA\PG9-Operations\PG94-Operations-Policy.json` on first use. The starter threshold numbers are examples only and require operator review/approval. The legacy standalone template remains documented for direct use of `pg94_monitoring.py`; do not confuse its exit codes/schema with the consolidated validator. The consolidated validator returns exit code 1 and writes a `review_required` report for incomplete/pending evidence, and exit code 0 only when all six subphases pass.

## PG-9.4.3 — credential-store verification

Run the application credential check on Windows under the exact application runtime Windows identity and loaded profile. The expected identity must come from the operator-approved identity register:

```powershell
& ".\scripts\database\windows\PG94-Test-CredentialStore.ps1" `
    -ExpectedWindowsIdentity "DOMAIN\approved-app-identity"
```

The verifier checks the `xaciona_app` credential's regular-file/reparse status, directory/file ACL restrictions and CurrentUser DPAPI decryption without reporting plaintext. It also confirms that `xaciona_migrator` and `postgres` credentials are absent from the application runtime profile; keep those elevated credentials under separately controlled migration/administrator identities. It does not access PostgreSQL, change role passwords, grant privileges, rotate or revoke credentials, or touch cryptographic keys. See `docs/PG-9.4-CREDENTIAL-OPERATIONS.md` and complete the ownership register in `docs/templates/PG-9.4.3-credential-ownership.template.json`.

Keep all generated `PG94*` reports in `%LOCALAPPDATA%\XACIONA\PG9-Reports`; reports may contain host metrics or the current Windows identity and must not be committed or broadly shared. These implementations and cross-platform unit tests do not substitute for Windows DPAPI/ACL execution and operator sign-off.


## PG-9.4.4–PG-9.4.6 — TLS, retention, capacity, runbooks and drills

The consolidated `pg94_operations.py` evaluator validates the TLS scope/remote certificate policy, retention and legal-hold evidence, audit-chain and durable-file review evidence, worker-aware pool connection budget plus timestamped topology evidence, five runbooks, eight non-destructive drills, live runtime telemetry source evidence, prerequisite subphase results and separate final approval. Start with `scripts/database/PG94-Operations-Policy.template.json`; keep the completed policy and machine evidence outside source control. See `docs/PG-9.4-OPERATIONS-AND-ACCEPTANCE.md`, `docs/PG-9.4-CREDENTIAL-TLS-RETENTION.md`, `docs/PG-9.4-ALERT-AND-INCIDENT-RUNBOOKS.md` and `docs/PG-9.4-DRILL-PLAN.md`.

## PG-9.4 consolidated acceptance runner

Use [`docs/PG-9.4-HOST-EXECUTION-CHECKLIST.md`](../../docs/PG-9.4-HOST-EXECUTION-CHECKLIST.md) for the full Windows host procedure and field-by-field evidence requirements.


On the Windows staging host, run `PG94-Run-OperationalReadiness.ps1` under the application identity; run `PG94-Test-CredentialStore.ps1` under that identity; then run `PG94-Test-RoleCredentialStore.ps1` separately under the migration and DBA identities. Transfer only the sanitized privileged verifier JSON files to a restricted evidence location. Complete the local operations policy and run `PG94-Run-OperationsAcceptance.ps1` with the three credential-report paths. The runner links all evidence and writes a sanitized consolidated result. All six subphases must pass; a passing local unit-test suite is not host acceptance. Notification delivery is handled separately by the explicit PG-9.4.2 dispatch command. No tool rotates credentials, changes TLS, controls services, or performs production cutover.
