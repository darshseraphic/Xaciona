# XACIONA PG-7.3–PG-7.8 Bulk Implementation and Acceptance Runbook

> **Scope:** This package implements the remaining PG-7 phases: persistent rate-limit state, TOTP recovery state, tamper-evident audit history, PostgreSQL security hardening, real application runtime acceptance, concurrency testing, and backup/restore verification.
>
> **Current staging assumptions:** PostgreSQL 18; database `xaciona_pg42_test`; migration login `xaciona_migrator`; owner `xaciona_owner`; runtime login `xaciona_app`; protected staging data directory `%LOCALAPPDATA%\XACIONA\PG6-Staging-Storage`.

## Table of contents

- [1. Goals and operating model](#1-goals-and-operating-model)
- [2. Prerequisites and evidence required](#2-prerequisites-and-evidence-required)
- [3. Phase map](#3-phase-map)
- [4. Repository implementation](#4-repository-implementation)
- [5. Bulk offline regression tests](#5-bulk-offline-regression-tests)
- [6. PG-7.3 rate-limit and telemetry](#6-pg-73-rate-limit-and-telemetry)
- [7. PG-7.4 TOTP recovery and verification](#7-pg-74-totp-recovery-and-verification)
- [8. PG-7.5 audit-history import and startup release](#8-pg-75-audit-history-import-and-startup-release)
- [9. PG-7.6 PostgreSQL hardening](#9-pg-76-postgresql-hardening)
- [10. PG-7.7 real application runtime acceptance](#10-pg-77-real-application-runtime-acceptance)
- [11. PG-7.8 concurrency acceptance](#11-pg-78-concurrency-acceptance)
- [12. PG-7.8 backup and restore acceptance](#12-pg-78-backup-and-restore-acceptance)
- [13. Security invariants](#13-security-invariants)
- [14. Failure and recovery rules](#14-failure-and-recovery-rules)
- [15. Reports and completion criteria](#15-reports-and-completion-criteria)

## 1. Goals and operating model

PG-7 moves XACIONA's durable security state from SQLite to PostgreSQL without changing the security meaning of existing records. It must preserve existing key identity, rate-limit fingerprints, recovery-code hashes, historical audit event hashes, checkpoints, and chain state.

The database remains the authority for durable rate-limit state, recovery-code state, verification capabilities, audit history, and security alerts. Redis is not required for these records and is never their authority. The original cryptographic keys remain outside PostgreSQL in protected filesystem storage.

The implementation is delivered as a coordinated code package so all PG-7.3–PG-7.8 code and regression tests can be reviewed and bulk-tested together. **Database phases still execute in order with separate dry-run, Apply, and VerifyOnly gates.** They are not combined into one giant transaction: PG-7.5 has a specific signed startup-release boundary, PG-7.6 adds a forward-only schema migration, and PG-7.7/PG-7.8 must run only against the fully verified result.

SQLite remains the production source throughout. No PG-7 command authorizes production cutover.

## 2. Prerequisites and evidence required

The repository documentation references the following host-generated prerequisite reports. The JSON report files, SQLite database, original key files, and protected staging directory are not included in this source package, so their current contents and acceptance status have not been independently rechecked here. Before PG-7.3 DryRun, confirm that the exact reports exist under `%LOCALAPPDATA%\XACIONA\PG7-Reports`, then inspect and pass them to the runners:

| Prerequisite | Report name referenced by the existing runbook | Required status |
|---|---|---|
| PG-7.1 read-only security preflight | `PG71-security-preflight-20261218-210749-763-e1cbd56e.json` | `ready_for_pg7_2_with_warnings` or `ready_for_pg7_2` |
| PG-7.2 marker bootstrap | `PG72-key-continuity-apply-20261218-213243-751-06e4b90f.json` | `passed` |
| PG-7.2 staging key provisioning | `PG72-key-provision-apply-20261218-223302-632-7d38e375.json` | `passed` |
| PG-7.2 staging key VerifyOnly | `PG72-key-provision-verify-only-20261218-224841-790-074afddd.json` | `passed` |

The existing PG-7.1 documentation records a baseline of 11 rate-limit buckets, 0 security telemetry events, 12 TOTP recovery-code rows, 0 verification grants, 33 audit events (23 chained events plus the legacy baseline), 1 checkpoint, 1 chain-state row, and 0 audit alerts. Treat these as historical documented values only; the accepted PG-7.1 JSON report is the authority for the current source snapshot. Likewise, recheck the staging key-copy and quarantine reports on the host rather than assuming their current state from this package.

The PostgreSQL application startup guard must remain active until PG-7.5 VerifyOnly writes the authenticated release marker. Do not bypass it if a prerequisite report or key is missing.

## 3. Phase map

| Phase | Responsibility | Apply effect | Acceptance gate |
|---|---|---|---|
| PG-7.3 | Rate-limit buckets, security telemetry, cleanup timestamp | One transactional import | Apply report + VerifyOnly report |
| PG-7.4 | TOTP recovery codes and verification grants | One transactional import; active grants block | Apply report + VerifyOnly report |
| PG-7.5 | Audit events, checkpoints, chain state, alerts | One transactional exact-history import | VerifyOnly cryptographic chain check; optional signed startup release |
| PG-7.6 | PostgreSQL migration `0003`, controlled SECURITY DEFINER functions, least-privilege grants | One forward-only schema/permissions migration | VerifyOnly policy inspection |
| PG-7.7 | Real FastAPI security workflows | Creates synthetic test user and temporary security rows; append-only audit evidence is retained | Runtime report with all checks and fixture cleanup passed |
| PG-7.8 | Concurrent audit/rate-limit writers and backup/restore | Creates synthetic append-only audit evidence; temporary rate-limit rows are cleaned | Concurrency report and isolated restore report |

## 4. Repository implementation

The PG-7.3–PG-7.8 implementation is already included in this repository; there is no patch installer. The migration entry points are under `scripts/database/`, the Windows orchestration scripts are under `scripts/database/windows/`, and the implementation modules are under `tools/database_migration/`. Run the regression suite from the repository root before invoking any staging runner.

The ZIP contains source code and runbooks, not the host's live PostgreSQL credentials, SQLite database, original key files, protected staging directory, or `%LOCALAPPDATA%\XACIONA\PG7-Reports` acceptance JSON. Confirm those host-only prerequisites exist and match the intended staging instance before applying any phase. Do not put `.env` files, database files, reports, local keys, DPAPI material, staging blobs, or quarantined key material into source control.

Open PowerShell in the repository root and enable script execution only for that process:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
```

## 5. Bulk offline regression tests

Run the bulk test runner before any PG-7.3–PG-7.8 staging Apply:

```powershell
.\scripts\database\windows\PG7-Run-AllRegressionTests.ps1 -IncludeApplicationSecurityRegression
```

This compiles the application/migration/test modules and runs the PG migration tests, PG-7 startup-guard tests, and selected rate-limit, admin 2FA, audit, and PostgreSQL schema regression suites. It does not connect to PostgreSQL, mutate SQLite, copy keys, or apply migrations.

Equivalent direct command:

```powershell
& .\.venv\Scripts\python.exe -m pytest -q `
    .\tests\database_migration `
    .\tests\app\test_pg7_startup_guard.py `
    .\tests\test_05_rate_limits.py `
    .\tests\test_06_admin_2fa.py `
    .\tests\test_14_security_audit.py `
    .\tests\test_postgresql_schema.py
```

The bulk test runner is safe to repeat. A test failure is a code blocker; fix the code and rerun the suite before starting database Apply operations.

## 6. PG-7.3 rate-limit and telemetry

Migrates `rate_limit_buckets`, `security_events`, and only `server_settings.rate_limit_last_cleanup_at`. It preserves all source buckets, including the three buckets marked expired by PG-7.1; retention cleanup is not part of migration. It preserves the original HMAC fingerprint values and verifies compatibility with the provisioned original `rate_limit.key`.

Dry-run:

```powershell
$PG71 = Join-Path "$env:LOCALAPPDATA\XACIONA\PG7-Reports" "PG71-security-preflight-20261218-210749-763-e1cbd56e.json"
$PG72Marker = Join-Path "$env:LOCALAPPDATA\XACIONA\PG7-Reports" "PG72-key-continuity-apply-20261218-213243-751-06e4b90f.json"
$PG72KeyApply = Join-Path "$env:LOCALAPPDATA\XACIONA\PG7-Reports" "PG72-key-provision-apply-20261218-223302-632-7d38e375.json"
$PG72KeyVerify = Join-Path "$env:LOCALAPPDATA\XACIONA\PG7-Reports" "PG72-key-provision-verify-only-20261218-224841-790-074afddd.json"

.\scripts\database\windows\PG7-Run-RateLimitMigration.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG71Report $PG71 `
    -PG72MarkerApplyReport $PG72Marker `
    -PG72KeyApplyReport $PG72KeyApply `
    -PG72KeyVerifyReport $PG72KeyVerify
```

Inspect the report for `ready_for_apply`, source inventory of 11 buckets and 0 security events, exact key compatibility, and zero writes.

Apply exactly once:

```powershell
$PG73Dry = '<full PG-7.3 dry-run report path>'
.\scripts\database\windows\PG7-Run-RateLimitMigration.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG71Report $PG71 -PG72MarkerApplyReport $PG72Marker `
    -PG72KeyApplyReport $PG72KeyApply -PG72KeyVerifyReport $PG72KeyVerify `
    -DryRunReport $PG73Dry -Apply
```

Verify against the original Apply report:

```powershell
$PG73Apply = '<full PG-7.3 Apply report path>'
.\scripts\database\windows\PG7-Run-RateLimitMigration.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG71Report $PG71 -PG72MarkerApplyReport $PG72Marker `
    -PG72KeyApplyReport $PG72KeyApply -PG72KeyVerifyReport $PG72KeyVerify `
    -StateMigrationReport $PG73Apply -VerifyOnly
```

Required: source/target row counts and SHA-256 digests match; the original key marker and fingerprint checks pass; no rows are deleted; SQLite is unchanged.

### 6.1 Controlled reconciliation when source retention has removed old buckets

The normal PG-7.3 importer intentionally refuses to overwrite a non-empty PostgreSQL snapshot that differs from SQLite. If the application retention job runs after PG-7.3 VerifyOnly, the source may contain fewer rate-limit buckets than the accepted PostgreSQL snapshot. Do not rerun normal PG-7.3 Apply and do not bypass PG-7.5 source-drift checks.

The repository includes `PG7-Run-RateLimitReconciliation.ps1` for one narrowly bounded case: PostgreSQL still matches the previous accepted PG-7.3 target report; SQLite has no bucket missing from PostgreSQL; no shared bucket has changed values; security telemetry remains identical; and every PostgreSQL-only bucket is past the seven-day retention cutoff, has no cooldown active now, and is at or before the current source cleanup marker. The operation is capped at 50 deletions, updates only `rate_limit_last_cleanup_at` to the current source value, and preserves the existing key marker, security telemetry, audit chain, and startup guard. Any broader drift is rejected. This is an operator reconciliation path for the specific safe-retention case, not a general overwrite or snapshot-refresh mechanism.

Stop XACIONA and its background maintenance before refreshing PG-7.1. Keep PostgreSQL available. Run the read-only preflight to create a baseline for the now-quiescent SQLite source:

```powershell
.\scripts\database\windows\PG7-Run-SecurityPreflight.ps1 -PostgreSQLDatabase xaciona_pg42_test
```

Run reconciliation DryRun. The runner automatically selects the newest PG-7.1 report and the existing PG-7.2 reports; it selects the prior accepted PG-7.3 VerifyOnly report as the target baseline:

```powershell
.\scripts\database\windows\PG7-Run-RateLimitReconciliation.ps1 -PostgreSQLDatabase xaciona_pg42_test
```

Review the report. Apply is permitted only when `status=ready_for_apply`, the target still matches the previous accepted PG-7.3 snapshot, the planned deletion count equals the number of expired target-only buckets, `source_only_records=0`, and `changed_existing_records=0`:

```powershell
$Dry = Get-ChildItem "$env:LOCALAPPDATA\XACIONA\PG7-Reports" -Filter 'PG73-rate-limit-reconcile-dry_run-*.json' |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
.\scripts\database\windows\PG7-Run-RateLimitReconciliation.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test -DryRunReport $Dry.FullName -Apply
```

The reconciliation Apply is transactional. It deletes only the individually revalidated PostgreSQL-only expired buckets and advances the existing cleanup marker; it does not insert or rewrite any rate-limit bucket, touch `security_events`, change key files, or modify audit history. If the report says `blocked_after_commit`, do not repeat Apply; investigate and use standard VerifyOnly only after confirming the committed state.

After a successful reconciliation Apply, run the standard PG-7.3 VerifyOnly against that Apply report. Then re-run PG-7.4 VerifyOnly against its existing successful Apply report, and pass the new PG-7.3 VerifyOnly report plus the PG-7.4 VerifyOnly report into PG-7.5 DryRun. The fresh PG-7.1 report is a baseline refresh only; PG-7.2 keys and marker bootstrap must not be rerun or regenerated.

## 7. PG-7.4 TOTP recovery and verification

Migrates `totp_recovery_codes` and `security_verification_grants`. Recovery-code hashes and `used_at` state are preserved. Active, unexpired, unconsumed session-bound verification grants cause a deliberate block: these are capabilities and must not be revived across the security transition. The PG-7.1 source inventory had 12 recovery-code rows and zero grants.

Dry-run:

```powershell
$PG73Verify = '<full PG-7.3 VerifyOnly report path>'
.\scripts\database\windows\PG7-Run-RecoveryMigration.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG71Report $PG71 -PG72MarkerApplyReport $PG72Marker `
    -PG72KeyApplyReport $PG72KeyApply -PG72KeyVerifyReport $PG72KeyVerify `
    -PG73VerifyReport $PG73Verify
```

Apply and VerifyOnly follow the same gated pattern, adding `-DryRunReport <PG74 dry-run> -Apply`, then `-StateMigrationReport <original PG74 Apply> -VerifyOnly`.

Required: exactly 12 recovery-code rows reconciled, zero active grants, relationships to users/sessions valid, and the recovery-code identity sequence safe. Do not grant runtime permissions here; PG-7.6 owns the permission boundary.

## 8. PG-7.5 audit-history import and startup release

PG-7.5 imports the original `security_audit_events`, `security_audit_checkpoints`, `security_audit_chain_state`, and `security_audit_alerts` records exactly. It preserves the original `security_state` rows introduced/confirmed by PG-7.2. It does not rehash historical events, recompute the legacy baseline, or initialize a new chain.

Dry-run requires successful PG-7.3 and PG-7.4 VerifyOnly reports:

```powershell
$PG73Verify = '<full PG-7.3 VerifyOnly report path>'
$PG74Verify = '<full PG-7.4 VerifyOnly report path>'
.\scripts\database\windows\PG7-Run-AuditMigration.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG71Report $PG71 -PG72MarkerApplyReport $PG72Marker `
    -PG72KeyApplyReport $PG72KeyApply -PG72KeyVerifyReport $PG72KeyVerify `
    -PG73VerifyReport $PG73Verify -PG74VerifyReport $PG74Verify
```

Apply and then VerifyOnly using the original Apply report. **Only after Apply has committed and VerifyOnly reports `audit_chain.status=verified`**, run VerifyOnly one more time with `-ReleaseStartup`. That final VerifyOnly writes an HMAC-authenticated `.xaciona-pg7-audit-chain-ready` marker under the staging data directory. It is the only allowed release path.

Do not use `-ReleaseStartup` on dry-run or Apply. Do not manually create the ready marker. The pending marker remains for forensic traceability.

## 9. PG-7.6 PostgreSQL hardening

PG-7.6 requires the PG-7.5 signed startup release plus the Apply and VerifyOnly reports from PG-7.3, PG-7.4, and PG-7.5. It applies forward-only schema migration `0003`; migrations `0001` and `0002` must remain unchanged.

Migration `0003` creates controlled `SECURITY DEFINER` functions for audit append/lock/checkpoint/retention/alert operations and controlled settings changes. It pins `search_path`, assigns ownership to `xaciona_owner`, revokes `PUBLIC` execution, and grants explicit function execution to `xaciona_app`.

The runtime role receives only the direct privileges required for rate-limit telemetry and TOTP recovery/verification tables. Historical audit tables remain read-only to the application role. The migration ledger remains inaccessible; the app cannot create schema objects. `server_settings` remains limited to the `key` and `value` read columns, with writes routed through controlled functions.

Run `PG7-Run-Hardening.ps1` for dry-run; then Apply using `-DryRunReport`, followed by VerifyOnly using the original Apply report. PG-7.6 VerifyOnly must prove migration `0003`, function owner/security-definer/search-path/EXECUTE policy, sequence grants, and the unchanged audit-chain verification.

## 10. PG-7.7 real application runtime acceptance

PG-7.7 starts the actual FastAPI application under `xaciona_app` using the staging data directory and the already-released PG-7.5 guard. The wrapper obtains separate DPAPI-protected `xaciona_app` and `xaciona_migrator` credentials, uses process-scoped environment variables, disables background maintenance for the test run, and restores all environment values on exit.

Run:

```powershell
$PG75Verify = '<PG-7.5 VerifyOnly report with signed startup release>'
$PG76Verify = '<PG-7.6 VerifyOnly report>'
.\scripts\database\windows\PG7-Run-RuntimeAcceptance.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG75VerifyReport $PG75Verify `
    -PG76VerifyReport $PG76Verify
```

The runtime test creates a synthetic TOTP-enabled administrator and tests password login requiring TOTP, TOTP completion, administrator audit list/integrity/alerts/export, personal security activity, persistent rate limiting and telemetry, one-time recovery-code consumption/replay rejection, critical alert creation and acknowledgement, and final audit-chain integrity.

Temporary users, sessions, login challenges, recovery codes, verification grants, alert rows, rate-limit buckets and telemetry rows must be cleaned up. Synthetic append-only audit events remain as durable test evidence; they are not deleted because that would break the audit history. The report records this behavior and never reports raw credentials, TOTP secrets, recovery codes or tokens.

## 11. PG-7.8 concurrency acceptance

PG-7.8 runs the actual application backend as `xaciona_app`. Default load is eight workers with ten append events each, plus concurrent consumes against one ten-token hot rate-limit bucket.

```powershell
$PG76Verify = '<PG-7.6 VerifyOnly report>'
$PG77Runtime = '<PG-7.7 runtime acceptance report>'
.\scripts\database\windows\PG7-Run-IntegrityAcceptance.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test `
    -PG76VerifyReport $PG76Verify `
    -PG77RuntimeReport $PG77Runtime `
    -Workers 8 -EventsPerWorker 10
```

The acceptance verifies unique audit event IDs, the total number of retained append-only events for this run, chain validity before/during/after concurrent operations, exactly ten allowed consumes, throttled remainder, telemetry creation, and cleanup of the one synthetic rate-limit bucket and its telemetry. Each run uses a unique audit action scope so evidence from an earlier run cannot inflate the current run's retained-event count. If the run fails after append events have committed, those audit events are retained; do not delete or rewrite them. The synthetic telemetry and bucket cleanup runs in a `finally` path and its remaining-row check is part of acceptance.

## 12. PG-7.8 backup and restore acceptance

The Windows runner uses PostgreSQL 18 `pg_dump`, `createdb`, `pg_restore`, and `dropdb`. It obtains the `postgres` and `xaciona_migrator` credentials from CurrentUser DPAPI; passes credentials through process environment only; writes a temporary custom-format dump in a restricted ACL directory; creates a separate restricted key bundle containing exact copies of the three staged key files; restores the `xaciona` schema into an isolated random temporary database; then connects as `xaciona_migrator`/`SET ROLE xaciona_owner` to verify the audit key marker, rate-limit key marker, HMAC audit chain, TOTP decryption, row counts, and migration `0003`. The report records only dump size/hash and key filenames—not key contents or key hashes. On success, the transient dump and key bundle are deleted. If the temporary restore database cannot be dropped, the protected working directory is retained for controlled recovery and the phase is blocked.

```powershell
.\scripts\database\windows\PG7-Run-BackupRestoreAcceptance.ps1 `
    -PostgreSQLDatabase xaciona_pg42_test
```

The temporary restored database is dropped after validation. If `dropdb` fails, the protected dump and temporary key bundle are retained under the report directory, cleanup is marked failed, and acceptance is blocked; inspect the database and retained artifact before manual cleanup. The test is not a substitute for a scheduled production backup policy; it is a controlled restore drill.

## 13. Security invariants

1. SQLite production remains read-only throughout PG-7.
2. Original `audit.key`, `rate_limit.key`, and `totp.key` remain unchanged; staging copies are verified exact copies.
3. Key files never enter PostgreSQL, migration reports, command-line arguments, or Git.
4. No audit event hash, checkpoint signature, legacy baseline digest, or chain head is recomputed during import.
5. No new audit chain is initialized over an empty staging target. The signed PG-7.5 release marker is mandatory before PG-7.6–PG-7.8 app runtime.
6. Migration work connects as `xaciona_migrator` and assumes `xaciona_owner` only inside controlled transactions.
7. `xaciona_app` cannot access the migration ledger or create schema objects.
8. Application writes to the central audit chain use explicit controlled `SECURITY DEFINER` functions; direct INSERT/UPDATE/DELETE on audit tables is denied.
9. Redis is not required for correctness or durable security state.
10. Production cutover remains unauthorized; PG-10 owns cutover approval.

## 14. Failure and recovery rules

- Never rerun `-Apply` after a report says the data transaction committed. Fix the defect and run `-VerifyOnly` against the original Apply report.
- If Apply fails before commit, inspect the report and verify target state; transaction rollback is expected. Do not manually delete partially imported security records.
- If VerifyOnly fails, preserve all reports and key/quarantine artifacts. Do not replace keys, edit markers, rehash audit events, or manually create the startup-ready marker.
- If the audit chain fails verification, stop PG-7.6–PG-7.8 and preserve source and target for investigation.
- If a phase reports source drift since PG-7.1, take a fresh read-only PG-7.1 preflight; do not bypass the snapshot check.
- If runtime cleanup fails, identify the exact synthetic fixtures from the report before cleanup. Never remove append-only audit events to make a test pass.

## 15. Reports and completion criteria

All reports are written under `%LOCALAPPDATA%\XACIONA\PG7-Reports`. Preserve dry-run, Apply, VerifyOnly, runtime, concurrency and restore reports together. Reports must not contain key contents, passwords, hashes of key bytes, raw recovery codes, TOTP values, session tokens, or audit metadata payloads.

PG-7 is considered accepted only when all of the following have passed on the actual Windows/PostgreSQL staging host:

- PG-7.3 Apply and VerifyOnly data/hash reconciliation.
- PG-7.4 Apply and VerifyOnly recovery-code/grant reconciliation and sequence safety.
- PG-7.5 Apply and VerifyOnly exact audit-table reconciliation plus cryptographic chain verification; signed staging startup release.
- PG-7.6 Apply and VerifyOnly schema version `0003`, SECURITY DEFINER function controls, exact privileges and audit integrity.
- PG-7.7 real FastAPI runtime acceptance with successful cleanup checks.
- PG-7.8 concurrency acceptance and isolated backup/restore cryptographic verification.

### Local validation performed for this source package

The package was compiled with `python -m compileall -q app tools scripts tests`. The focused migration/application-security regression command documented in section 5 completed with **235 tests passed** in the build environment. This is local offline test evidence only. The build environment did not have PostgreSQL 18, `psql`/`pg_restore`, or Windows PowerShell, and the uploaded archive did not include the host's prerequisite JSON reports, live SQLite database, or original key material. Consequently, this package does not claim that PG-7.3–PG-7.8 Apply/VerifyOnly operations, real PostgreSQL runtime acceptance, concurrency acceptance, or backup/restore acceptance have been executed. Complete those host-side acceptance gates before marking PG-7 operationally complete.

A local unit-test pass or successful dry-run does not mean PG-7 is host-accepted. The final report must continue to state that SQLite remains the production source and production cutover is not authorized.
