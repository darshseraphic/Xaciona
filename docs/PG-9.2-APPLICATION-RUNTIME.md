# PG-9.2 — PostgreSQL Application Runtime Acceptance

**Status:** **ACCEPTED** — 22 passed, 0 failed, 0 errors, 0 skipped; zero known runtime gaps  
**Acceptance date:** 28 December 2026 (Asia/Kolkata)  
**Source baseline:** `xaciona_pg42_test`, read-only snapshot with migrations `0001`–`0006`  
**Disposable clone:** `xaciona_pg92_runtime_c0ea858d9c84_test`  
**Runtime role:** `xaciona_app`  
**Production cutover:** Not authorized

## Purpose and boundaries

PG-9.2 exercises the FastAPI application against a generated disposable PostgreSQL clone while application requests run as the least-privileged `xaciona_app` role. The runner exports the `xaciona` schema and migration ledger from the staging database `xaciona_pg42_test`, restores them into a generated disposable database, applies pending migrations `0007` and `0008` as `xaciona_migrator`, and executes the runtime tests as `xaciona_app`.

The runtime fixtures seed synthetic accounts and controlled test records only in the disposable database and its private temporary data directory. The runner removes the generated database and temporary work directory after testing and writes a JSON report under `%LOCALAPPDATA%\XACIONA\PG9-Reports`. Production SQLite is not opened or modified by this acceptance.

## Accepted live run — 28 December 2026

Report:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG92-runtime-20261228-095331-209-c0ea858d9c84.json`

| Evidence | Result |
|---|---|
| Report status | `passed` |
| Source staging database | `xaciona_pg42_test` |
| Source staging mutation | `false` |
| Disposable clone | `xaciona_pg92_runtime_c0ea858d9c84_test` |
| Disposable migration ledger | `0001`–`0008` |
| Migration `0007` | Applied transactionally as `xaciona_migrator` |
| Migration `0008` | Applied transactionally as `xaciona_migrator` |
| Application runtime role | `xaciona_app` (`current_user` and `session_user`) |
| Runtime tests | **22 passed, 0 failed, 0 errors, 0 skipped** |
| `known_runtime_gaps` | Empty |
| Disposable database removed | `true` |
| Temporary files removed | `true` |
| Production SQLite modified | `false` |
| Disposable database only writes | `true` |
| Production cutover authorized | `false` |

The report's migration-preparation result was `passed`, the final ledger was current at `0008`, and there were no pending migrations. The report was generated at `2026-12-28T04:23:51Z` (UTC). Its database/schema and ledger evidence hashes are recorded in the local JSON report; the report itself is host-local evidence and should not be committed if it contains environment-specific paths or operational metadata.

## Runtime coverage verified

The 22-test runtime suite and its preparation tests verified:

- Application startup and login against the disposable database, with `xaciona_app` confirmed as both `current_user` and `session_user`.
- Scoped administrator account operations, including create, update, promote/demote, password reset and deletion.
- Administrator deletion through `xaciona.pg9_admin_delete_account(...)`, including final target-user removal and matching registration-request cleanup.
- Least-privilege enforcement: the app role does not receive direct `INSERT`/`DELETE` on protected user/registration tables, privileged-column updates, or direct `DELETE` on `user_settings`; required scoped functions are executable by the app role.
- Member password change through the scoped PostgreSQL function.
- TOTP enrollment and disable through scoped PostgreSQL functions.
- Member self-deletion through `xaciona.pg9_member_delete_account(...)`, including tombstoning and cleanup of `user_settings`, sessions, login challenges, security verification grants, TOTP recovery codes, uploads, privacy exceptions and blocked-user relationships.
- Exact disposable-target and migration-registry validation, including the required `0001`–`0006` starting baseline and final `0001`–`0008` ledger.

The earlier `21 passed, 1 failed` run identified the direct `user_settings` deletion in the member route. Migration `0008` resolved that restricted-operation failure by using a narrow `SECURITY DEFINER` boundary rather than granting broad table permissions. The final 22-pass report above supersedes the earlier blocked report.

## Migration and implementation record

- `0006` (`pg92_scoped_account_deletion_cleanup`) provides the administrator deletion function `xaciona.pg9_admin_delete_account(BIGINT,BIGINT)` and registration-request cleanup.
- `0007` (`pg92_scoped_member_security_operations`) provides member password/TOTP and tombstone operations.
- `0008` (`pg92_scoped_member_account_cleanup`) provides `xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT)`. It reuses the `0007` tombstone function and removes dependent account rows in the same privileged transaction.
- Migrations `0001`–`0008` are forward-only and immutable after application. This acceptance applied `0007` and `0008` to the generated disposable clone only; it did not migrate the staging database.
- The PostgreSQL route uses scoped functions. The SQLite branch retains its supported SQLite cleanup behavior.
- No broad direct table DML privileges were granted to `xaciona_app` to make the tests pass.

The operator also reported **58 focused offline regression tests passed** after the `0008` changes. This is supplemental source-level evidence; the live 22-test disposable PostgreSQL run is the PG-9.2 runtime acceptance evidence.

## Reproduction command (disposable target only)

Run from the repository root in Windows PowerShell, with the project `.venv` active and the local PostgreSQL service available:

```powershell
$env:PYTHONPATH = "$PWD;$PWD\src"
& ".\scripts\database\windows\PG9-Run-RuntimeAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

The runner must create a new generated disposable database, clone the `0001`–`0006` source baseline, apply `0007` and `0008` as `xaciona_migrator`, run as `xaciona_app`, and remove the disposable database. Do not manually apply `0007` or `0008` to `xaciona_pg42_test` to reproduce the test.

To display the newest report:

```powershell
$reportDir = Join-Path $env:LOCALAPPDATA "XACIONA\PG9-Reports"
$latest = Get-ChildItem $reportDir -Filter "PG92-runtime-*.json" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latest) { Get-Content $latest.FullName -Raw }
```

## Safety and remaining gates

- The accepted report confirms `source_staging_database_modified=false` and `sqlite_source_modified=false`.
- The generated disposable database and temporary files were removed successfully.
- `xaciona_app` remains least-privileged; do not add broad table DML grants as a workaround.
- Staging `xaciona_pg42_test` remains a migration/validation target, not production authority. This run did not apply `0007` or `0008` to staging.
- PG-9.2 acceptance does not complete all of PG-9. PG-9.3 backup/restore and restart recovery, PG-9.4 operational readiness, PG-9.5 HTTP/WebSocket load/soak testing, and PG-9.6 consolidated acceptance remain outstanding.
- PG-10 production cutover remains a separate, unauthorized gate. SQLite remains the production application database.

A Starlette/httpx deprecation warning was emitted during tests; it did not affect the passing result and is not a PG-9.2 runtime failure.
