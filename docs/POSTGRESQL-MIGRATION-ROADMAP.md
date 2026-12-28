# XACIONA PostgreSQL Migration Roadmap — PG-3 to PG-12

**Last updated:** 2026-12-28 (Asia/Kolkata)  
**Current phase:** PG-9 — SQLite-to-PostgreSQL migration utility and operational readiness  
**Production cutover:** Not authorized. SQLite remains the production source of truth.

## Roadmap overview

| Phase | Scope | Priority | Status |
|---|---|---:|---|
| PG-3 | PostgreSQL schema and migration infrastructure | Critical | **Complete — staging accepted** |
| PG-4 | Authentication and account-management migration | Critical | **Complete — staging accepted** |
| PG-5 | Messaging, groups and conversation migration | Critical | **Complete — staging accepted** |
| PG-6 | File management, polls and attachment migration | High | **Complete with a documented exclusion:** five unavailable historical file payloads were not transferred; metadata and message/file relationships were preserved. |
| PG-7 | Security Layers 2–6 database migration | Critical | **Complete — staging accepted** |
| PG-8 | Connection pooling and database optimization | High | **Complete — staging accepted; retain operational/performance follow-ups** |
| PG-9 | SQLite-to-PostgreSQL migration utility and operational readiness | Critical | **In progress — PG-9.1 and PG-9.2 accepted; PG-9.3 through PG-9.6 remain** |
| PG-10 | Full regression testing and production cutover | Critical | **Not started; cutover not authorized** |
| PG-11 | PostgreSQL backup and recovery management | High | **Not started as a separate roadmap phase** |
| PG-12 | SQLite legacy-mode retirement (optional) | Medium | **Deferred / optional** |

## PG-9 detail

| Subphase | Scope | Status |
|---|---|---|
| PG-9.1 | Cross-system evidence, migration ledger, schema, integrity, drift inventory and scoped administrator-operation remediation | **Accepted**. Historical report: `PG91-cross-system-20261225-193939-661-c8d93baf8f.json`; that report recorded ledger current version `0005`. |
| PG-9.2 | Full application runtime acceptance on a generated disposable PostgreSQL clone, using `xaciona_app` | **Accepted**. Latest live run: 22 passed, 0 failed/errors/skips; migrations `0001`–`0008` verified; zero known runtime gaps; disposable DB and temporary files removed. |
| PG-9.3 | PostgreSQL backup/restore, durable file/key continuity and controlled pool recovery drill | **Tooling present; Windows/host execution pending**. Review the historical PG-9.1 report precondition against the current staging ledger before running. |
| PG-9.4 | Operational readiness: roles, TLS, credentials, backup, monitoring and runbooks | Planned |
| PG-9.5 | HTTP/WebSocket application load and soak testing | Planned |
| PG-9.6 | Consolidated PG-9 acceptance and migration closure | Planned |

### PG-9.2 accepted runtime evidence

The accepted live run used `xaciona_pg42_test` as a read-only source baseline at migrations `0001`–`0006`. It created the disposable clone `xaciona_pg92_runtime_c0ea858d9c84_test`, applied migrations `0007` and `0008` transactionally as `xaciona_migrator`, and ran the FastAPI runtime tests as `xaciona_app`. The final disposable ledger contained `0001`–`0008` with no pending migrations.

The runtime suite passed **22 tests with zero failures, zero errors and zero skips**. The report's `known_runtime_gaps` list was empty. It verified application startup/login, scoped administrator create/update/password-reset/delete operations, registration-request cleanup, app-role privilege restrictions, member password change, TOTP enrollment/disable, and member self-deletion with dependent-row cleanup. The test verified that `xaciona_app` had no direct DELETE privilege on protected `user_settings`, and that scoped functions were callable.

The final report is:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG92-runtime-20261228-095331-209-c0ea858d9c84.json`

The report records `source_staging_database_modified=false`, `sqlite_source_modified=false`, `disposable_database_only_writes=true`, `production_cutover_authorized=false`, and successful disposable database/temporary-file cleanup. Migrations `0007` and `0008` were applied to the generated disposable clone only; the source staging database and production SQLite were not changed.

### Migration ledger facts

- The source staging baseline used by the accepted PG-9.2 run was verified as `0001`–`0006`.
- `0007` (`pg92_scoped_member_security_operations`) and `0008` (`pg92_scoped_member_account_cleanup`) were applied transactionally to the generated disposable clone as `xaciona_migrator`.
- The final disposable clone ledger was `0001`–`0008`, exact and up to date, with no pending versions.
- `0006` provides the scoped administrator deletion function `xaciona.pg9_admin_delete_account(...)`.
- `0008` provides `xaciona.pg9_member_delete_account(...)`, which delegates tombstone handling to the immutable `0007` function and removes dependent account rows in the same privileged transaction.
- Applied migrations remain immutable; future changes must be forward-only.

### Next execution steps

1. Preserve the accepted PG-9.2 runtime report and current implementation. Do not apply `0007` or `0008` to staging as part of PG-9.2 acceptance.
2. Review the PG-9.3 recovery runner's preconditions. Keep the historical PG-9.1 report immutable and independently verify the current staging schema/ledger rather than treating the old `0005` report as the current state.
3. Run PG-9.3 backup/restore acceptance and the operator-controlled PostgreSQL restart/pool-recovery drill, verifying key/file continuity, integrity, cleanup and read-only source behavior.
4. Complete PG-9.4 operational readiness, PG-9.5 HTTP/WebSocket load/soak tests and PG-9.6 consolidated PG-9 acceptance before considering PG-10.

## Non-negotiable migration boundaries

- Production SQLite is untouched and remains selected for production traffic.
- `xaciona_pg42_test` is isolated staging, not production.
- PG-9.2 application writes go only to generated disposable databases.
- Do not apply migrations `0007` or `0008` directly to staging as part of PG-9.2 runtime acceptance; the runner applies them only to the generated disposable clone.
- Applied migration SQL and checksums are immutable; add forward-only migrations.
- Keep `xaciona_owner`, `xaciona_migrator`, and `xaciona_app` separated. The app role must not own schema objects or perform DDL/migrations.
- Do not grant broad table or privileged-column DML to fix runtime authorization failures. Use narrowly scoped `SECURITY DEFINER` functions with fixed search paths, `row_security=off`, explicit checks, and least-privilege EXECUTE grants.
- Keep the five PG-6 unavailable historical payloads documented as excluded; do not fabricate them or overstate identity verification.
- PG-10 requires a separate explicit production-cutover authorization. PG-9 acceptance alone does not switch production traffic.

## Related handoff and phase documents

- `codex.md` — live AI-agent handoff, commands, roles and immediate next tasks.
- `docs/PG-9-ARCHITECTURE.md` — PG-9 subphase architecture and gates.
- `docs/PG-9.1-CROSS-SYSTEM-ACCEPTANCE.md` — historical PG-9.1 accepted evidence.
- `docs/PG-9.2-APPLICATION-RUNTIME.md` — exact PG-9.2 runtime results and remediation notes.
- `docs/PG-9.3-DISASTER-RECOVERY.md` — backup/restore and restart-drill procedure.
