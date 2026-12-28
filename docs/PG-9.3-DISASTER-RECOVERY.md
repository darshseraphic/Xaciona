# PG-9.3 — Backup, Restore and Disaster-Recovery Acceptance

**Status:** Restore/recovery tooling implemented; Windows execution and controlled restart drill pending  
**Prerequisite:** PG-9.1 accepted; PG-9.2 runtime acceptance should be resolved before full PG-9 closure  
**Source:** local staging `xaciona_pg42_test` only  
**Current known staging ledger:** `0001`–`0006` (read-only diagnostic, 2026-12-27)  
**Production cutover:** Not authorized

## Purpose

PG-9.3 verifies that the PostgreSQL database, durable file payloads and cryptographic keys can be restored together. It creates a custom-format `pg_dump` of schema `xaciona`, restores it into a generated disposable database under `xaciona_owner`, and validates the restored data using read-only verification transactions.

The paired data bundle includes `audit.key`, `rate_limit.key`, `totp.key`, and the durable `files/` tree. The transient `uploads_tmp/` directory is intentionally excluded. Source key and file contents are copied; they are never moved or modified. The disposable restore database and private temporary backup/key bundle are removed after verification.

## Current preflight warning — do not run the packaged runner unchanged

The archived `scripts/database/windows/PG9-Run-RecoveryAcceptance.ps1` validates the latest PG-9.1 report by requiring `checks.postgresql_staging.migration_ledger.current_version -eq '0005'`. That was correct for the historical PG-9.1 report, but the live staging database was subsequently advanced and independently verified read-only at migration `0006`.

The historical report remains valid as point-in-time PG-9.1 evidence and must not be edited. Before running PG-9.3:

1. Inspect the actual live recovery runner and its Python verifier in the operator's working tree.
2. Preserve validation that a passed PG-9.1 report exists for the same staging database.
3. Independently read and validate the current staging migration ledger against the live migration registry; expect the current staging version `0006` unless a later explicitly authorized staging migration has occurred.
4. Update runner/verifier preconditions as a forward code change, not by modifying the archived PG-9.1 report.
5. Confirm that the current staging database and its matching PostgreSQL key/file bundle are used. Never point at the production SQLite data directory.

The uploaded documentation ZIP snapshot may not contain the newest live runner changes. Inspect the live working tree before execution; do not unpack the ZIP over it.

## Run backup/restore acceptance

After the preflight mismatch is corrected and PG-9.2 runtime blockers have been addressed, the intended command is:

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG9-Run-RecoveryAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

The default data directory is `%LOCALAPPDATA%\XACIONA\PG6-Staging-Storage`. The runner deliberately does not inherit `XACIONACHAT_DATA` or `XACIONA_DATA`, because those variables may point to the live SQLite production directory. Pass `-StagingDataDirectory` when your actual PostgreSQL staging key/file bundle is stored elsewhere. Do not point this at the production SQLite data directory; use only the matching PostgreSQL staging keys and durable file store. The runner requires the three paired keys and rejects reparse points in the source data root, key files and durable-file tree.

After the runner preconditions are updated, the recovery acceptance must verify:

- Matching audit-key and rate-limit-key database markers.
- Append-only audit-chain signatures and state.
- Decryptability of restored TOTP ciphertexts.
- The complete restored migration ledger and checksums, matched to the current staging registry (currently expected through `0006`, unless a later authorized staging migration has been applied).
- Source/restore table row-count equality.
- SHA-256 and byte equality for all three keys and the durable file tree.
- Database file references, missing payloads, size mismatches and orphaned payloads.
- Successful cleanup of the generated restore database and temporary bundle.

The five PG-6 unavailable historical payloads remain accepted scope exclusions. The report preserves this limitation and does not claim to independently verify the exact excluded identities. The restore can pass for the currently referenced PostgreSQL file set only when every current database reference resolves to a size-matching restored payload; the five historical exclusions remain separately documented rather than fabricated or reconciled.

## Controlled PostgreSQL restart drill

The restore runner does **not** restart PostgreSQL. The restart exercise is a separate operator-controlled step and must only target the local staging service. Quiesce other staging clients so table-count changes are not confused with restart recovery.

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG9-Run-RestartRecoveryDrill.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

The script starts the application-facing `xaciona_app` Psycopg pool, captures the PostgreSQL postmaster start time and a read-only table-count snapshot, then waits for the operator. When prompted:

1. Open Windows Services and identify the local PostgreSQL 18 service. Confirm it is the staging instance, not production.
2. Restart that service manually. The script never sends a service stop/restart command.
3. Wait until PostgreSQL accepts connections again.
4. Return to the same PowerShell window and press Enter.

The same Python process then checks pooled connections, confirms that `pg_postmaster_start_time()` changed, performs a read-only query and compares table counts. It reports `passed` only when restart is confirmed, the pool reconnects and the row-count snapshot remains unchanged.

Do not run this drill while a XACIONA application instance or another test process may be writing to staging. A restart that is not confirmed or a pool that does not recover results in `blocked`.

## Combine the restart evidence with restore acceptance

After the restart drill passes, rerun the restore acceptance with the resulting report:

```powershell
powershell.exe -NoLogo -NoProfile -ExecutionPolicy Bypass `
    -File ".\scripts\database\windows\PG9-Run-RecoveryAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" `
    -RestartDrillReport "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG93-restart-drill-<timestamp>-<runid>.json"
```

A final `passed` status additionally requires complete file references and the controlled restart attestation. The five historical PG-6 payload exclusions are not silently fabricated or reconciled; unresolved identity evidence remains visible as `review_required`.

Reports are written to `%LOCALAPPDATA%\XACIONA\PG9-Reports\PG93-*.json`.

## Safety boundary

- No writes are issued to the source staging database.
- Restore writes are confined to the generated restore database.
- Restore verification queries explicitly use `SET TRANSACTION READ ONLY`.
- SQLite is not opened or modified.
- Source key files and source files are copied, not modified.
- No automated PostgreSQL service restart occurs.
- The generated restore database and temporary backup/key bundle must be removed.
- Production cutover remains unauthorized.
