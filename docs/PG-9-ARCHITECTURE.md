# XACIONA PG-9 — Cross-System Acceptance and Operational Readiness

**Last updated:** 2026-12-28 (Asia/Kolkata)  
**Overall status:** In progress — PG-9.1 and PG-9.2 accepted; PG-9.3 through PG-9.6 remain  
**PG-9.1:** Accepted (historical report recorded staging ledger current through `0005`)  
**PG-9.2:** **Accepted** — 22 disposable PostgreSQL runtime tests passed; migrations `0001`–`0008` verified; zero known runtime gaps; cleanup and safety checks passed.  
**PG-9.3:** Restore/recovery tooling present; Windows/host execution pending; review historical-report preconditions before use  
**PG-10 production cutover:** Not authorized

## Objective

PG-9 establishes operational readiness across the full application and PostgreSQL data platform before the separate PG-10 cutover decision. It follows accepted PG-4 through PG-8 staging work and does not repeat completed data migrations.

## Stages

| Stage | Scope | Status |
|---|---|---|
| PG-9.1 | Cross-system evidence, migration ledger, schema, integrity, drift inventory and scoped administrator-operation remediation | **Accepted**; original PG-9.1 report is a point-in-time result at ledger `0005`. |
| PG-9.2 | Full application runtime acceptance on disposable PostgreSQL | **Accepted** — 22 passed, no failures/errors/skips, no known runtime gaps, disposable cleanup and safety checks passed. |
| PG-9.3 | PostgreSQL backup/restore, durable file/key continuity and controlled pool recovery drill | Tooling present; Windows execution pending. Reconcile old `0005` report precondition with the live staging ledger at `0006` before running. |
| PG-9.4 | Operational readiness, roles, TLS, credentials, backup, monitoring and runbooks | Planned |
| PG-9.5 | HTTP/WebSocket application load and soak testing | Planned |
| PG-9.6 | Consolidated PG-9 acceptance and migration closure | Planned |
| PG-10 | Separately authorized production cutover | Not authorized |

## PG-9.1 result

The original cross-system report identified missing operations on `xaciona.users` for the PostgreSQL runtime role. Forward-only migration `0005` (`pg91_scoped_administrator_account_operations`) added narrowly scoped `SECURITY DEFINER` account-management functions without granting broad `INSERT`, `DELETE`, privileged-column `UPDATE` or users-sequence rights to `xaciona_app`. The follow-up PG-9.1 cross-system acceptance passed. Its report is:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG91-cross-system-20261225-193939-661-c8d93baf8f.json`

That report recorded ledger current version `0005`. A later read-only diagnostic found the live staging database `xaciona_pg42_test` at `0006`; the older report is historical evidence and must not be treated as a current ledger snapshot. Historical migrations `0001`–`0004` remain immutable.

## Current migration state and PG-9.2 acceptance

The PG-9.2 runtime runner used the read-only staging baseline `xaciona_pg42_test` with migrations `0001`–`0006`. It restored that schema and ledger into a generated disposable database, applied migrations `0007` and `0008` transactionally as `xaciona_migrator`, and ran the FastAPI runtime tests as `xaciona_app`. The final disposable ledger contained `0001`–`0008` and had no pending migrations.

- `0005` — scoped administrator account operations.
- `0006` — scoped administrator account-deletion cleanup, including registration-request removal inside `xaciona.pg9_admin_delete_account`.
- `0007` — scoped member password/TOTP/tombstone operations.
- `0008` — `pg92_scoped_member_account_cleanup`; adds `xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT)`, a narrow `SECURITY DEFINER` wrapper around the `0007` tombstone function and dependent account-row cleanup.

Migrations `0007` and `0008` were applied only to the disposable runtime clone during this acceptance. The report records `source_staging_database_modified=false` and `sqlite_source_modified=false`. Do not apply either migration to `xaciona_pg42_test` merely to repeat this runtime test.

## PG-9.2 runtime acceptance result

Latest completed live report:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG92-runtime-20261228-095331-209-c0ea858d9c84.json`

Run facts:

- Source staging: `xaciona_pg42_test` (read-only source for the run).
- Disposable database: `xaciona_pg92_runtime_c0ea858d9c84_test`.
- Migration preparation: **passed**; disposable ledger `0001`–`0008`, with `0007` and `0008` applied transactionally as `xaciona_migrator`.
- Application runtime role: `xaciona_app` (`current_user` and `session_user` were verified by the runtime test).
- Runtime tests: **22 passed, 0 failed, 0 errors, 0 skipped**.
- `known_runtime_gaps`: empty.
- Cleanup: disposable database removed; temporary files removed.
- Safety: `source_staging_database_modified=false`, `sqlite_source_modified=false`, `disposable_database_only_writes=true`, `production_cutover_authorized=false`.

The live runtime suite verified application startup/login, scoped administrator create/update/password-reset/delete operations, registration-request cleanup, least-privilege restrictions on direct user/registration/settings writes, member password change, TOTP enrollment/disable, and member self-deletion. Member deletion verified tombstoning and cleanup of settings, sessions, login challenges, verification grants, recovery codes, uploads, privacy exceptions and blocked-user relationships. No broad table DML privileges were added to `xaciona_app`.

An earlier run (21 passed, 1 failed) exposed the direct `user_settings` DELETE in member self-deletion. Migration `0008` and the scoped route integration remedied that issue; the successful report above supersedes the earlier blocked run. Earlier connectivity and migration-baseline runner blocks are historical troubleshooting events and do not alter the final accepted result.

## PG-9.3 recovery scope

PG-9.3 backs up the staging PostgreSQL schema and data, copies the paired audit/rate-limit/TOTP keys and durable file payloads to a protected temporary bundle, restores the database in an isolated disposable database, and verifies checksums, audit continuity, TOTP decryptability, table counts, file references and cleanup. It excludes transient incomplete uploads.

A controlled restart drill keeps the application-facing pool alive while an operator manually restarts the local staging PostgreSQL service. No runner automatically restarts the service. The drill must verify the new postmaster start time, successful pool reconnection, read-only query success and unchanged row-count snapshot.

**Do not run the currently packaged PG-9.3 recovery runner unchanged.** The archived script requires a passed PG-9.1 report whose migration ledger current version is `0005`, but live staging has since advanced to `0006`. First inspect and update the runner/report validation so the historic PG-9.1 report remains immutable while the actual current staging ledger is verified independently. Do not make the check pass by editing the old report.

The five unavailable historical PG-6 payloads remain accepted scope exclusions. Count-only matching is not proof of the exact missing object identities, so this limitation remains explicit until migration-time identity evidence is available.

## Guardrails

- SQLite remains the production source of truth during PG-9.
- PostgreSQL is a local/isolated migration and validation target until PG-10 is separately authorized.
- No dual-writer architecture is introduced.
- Applied migration checksums are immutable. Required schema changes must be forward-only migrations.
- Security audit history and cryptographic continuity must remain intact.
- The five unavailable historical PG-6 payloads remain documented scope exclusions; their metadata and message relationships were preserved.
- Controlled PostgreSQL restart is operator-controlled; no acceptance runner restarts a service automatically.
- PG-8's database-layer synthetic load test is not represented as HTTP/WebSocket end-to-end load acceptance.
- Application acceptance writes only to generated disposable databases; source staging verification remains read-only.

## Next gates

1. Preserve the PG-9.2 accepted report and source changes; do not rerun or reapply accepted migrations without a concrete regression or new test requirement.
2. Review and, if needed, update PG-9.3 runner preconditions so the immutable historical PG-9.1 report at ledger `0005` is treated as historical evidence while the current staging ledger is independently checked.
3. Run PG-9.3 backup/restore acceptance and the operator-controlled PostgreSQL restart/pool-recovery drill; inspect the generated evidence and cleanup.
4. Complete PG-9.4 operational readiness, PG-9.5 HTTP/WebSocket load and soak testing, and PG-9.6 consolidated PG-9 acceptance before considering PG-10.
