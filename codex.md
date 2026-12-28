# XACIONA — Current Project Handoff for AI Coding Agents

> **Last updated:** 2026-12-28 (Asia/Kolkata)  
> **Current workstream:** PG-9 — SQLite-to-PostgreSQL migration utility and operational acceptance.  
> **Current subphase:** PG-9.3 backup/restore and restart-recovery acceptance; PG-9.2 is **ACCEPTED**.  
> **PG-9.2 runtime evidence:** **22 passed, 0 failed/errors/skips; migrations 0001–0008 verified on a disposable clone; zero known runtime gaps.**  
> **Production cutover:** **NOT AUTHORIZED**. SQLite remains the production source of truth.

Read this file before changing code. Inspect the live working tree, `git status`, latest report, and relevant phase documents. This handoff records the operator-confirmed PG-9.2 live acceptance result. It is not a substitute for inspecting the live working tree, `git status`, and local report files before making further changes or committing.

## 1. Current position and authoritative roadmap

PG-3 through PG-8 are considered accepted on staging, subject to the explicit PG-6 historical-payload exclusion and PG-8 operational follow-ups. PG-9 is not complete. PG-10 has not been authorized.

| Phase | Scope | Priority | Current status |
|---|---|---:|---|
| PG-3 | PostgreSQL schema and migration infrastructure | Critical | **Complete / staging accepted** |
| PG-4 | Authentication and account-management migration | Critical | **Complete / staging accepted** |
| PG-5 | Messaging, groups and conversation migration | Critical | **Complete / staging accepted** |
| PG-6 | File management, polls and attachment migration | High | **Complete with documented scope exclusion:** five unavailable historical file payloads were not transferred; metadata and relationships were preserved |
| PG-7 | Security Layers 2–6 database migration | Critical | **Complete / staging accepted** |
| PG-8 | Connection pooling and database optimization | High | **Complete / staging accepted; retain operational/performance follow-ups** |
| PG-9 | SQLite-to-PostgreSQL migration utility and operational readiness | Critical | **In progress — PG-9.1 and PG-9.2 accepted; PG-9.3 through PG-9.6 remain** |
| PG-10 | Full regression testing and production cutover | Critical | **Not started / cutover not authorized** |
| PG-11 | PostgreSQL backup and recovery management | High | **Not started as a separate phase**; PG-9.3 has related acceptance tooling |
| PG-12 | SQLite legacy-mode retirement (optional) | Medium | **Deferred / optional** |

Detailed roadmap: `docs/POSTGRESQL-MIGRATION-ROADMAP.md`.

### 1.1 PG-9 subphase status

| PG-9 stage | Status | Evidence / note |
|---|---|---|
| PG-9.1 — Cross-system evidence and integrity | **Accepted** | Historical report `PG91-cross-system-20261225-193939-661-c8d93baf8f.json`; it recorded staging migration `0005` at that time. |
| PG-9.2 — PostgreSQL application runtime | **Accepted** | Live disposable-clone report: 22 passed, 0 failed/errors/skips; migrations `0001`–`0008` verified; zero known runtime gaps; cleanup and safety flags passed. |
| PG-9.3 — Backup, restore and recovery | **Tooling present; host execution pending** | Review the recovery runner's historical PG-9.1 report precondition against the current live staging ledger before running. Do not edit the historical PG-9.1 report. |
| PG-9.4 — Operational readiness | Planned | Roles, TLS, credentials, backup, monitoring and runbooks. |
| PG-9.5 — HTTP/WebSocket load and soak | Planned | Must be end-to-end application testing, not inferred from PG-8 database-only load tests. |
| PG-9.6 — Consolidated PG-9 closure | Planned | Requires accepted subphase evidence and documented exclusions. |

### 1.2 Exact PostgreSQL state and accepted PG-9.2 run

- Local PostgreSQL: version 18; loopback host `127.0.0.1`, port `5432`; Windows service name `postgresql-x64-18`.
- Staging source database used by PG-9.2: `xaciona_pg42_test`.
- The accepted PG-9.2 runner used the read-only staging baseline `0001`–`0006`, cloned it to a generated disposable database, applied `0007` and `0008` as `xaciona_migrator`, then executed the FastAPI tests as `xaciona_app`.
- **Never apply `0007` or `0008` to `xaciona_pg42_test` as part of PG-9.2 runtime acceptance.** They were applied only to the disposable runtime clone for the accepted run.

Accepted live report:

`%LOCALAPPDATA%\XACIONA\PG9-Reports\PG92-runtime-20261228-095331-209-c0ea858d9c84.json`

- Source staging: `xaciona_pg42_test`.
- Disposable clone: `xaciona_pg92_runtime_c0ea858d9c84_test`.
- Migration preparation: **passed**; final disposable ledger `0001`–`0008`; `0007` and `0008` applied transactionally as `xaciona_migrator`.
- Runtime role: `xaciona_app`; the test verified both `current_user` and `session_user` were `xaciona_app`.
- Runtime tests: **22 passed, 0 failed, 0 errors, 0 skipped**.
- `known_runtime_gaps`: empty.
- Cleanup: disposable database removed and temporary files removed.
- Safety: `source_staging_database_modified=false`, `sqlite_source_modified=false`, `disposable_database_only_writes=true`, `production_cutover_authorized=false`.

### 1.3 PG-9.2 runtime coverage and interpretation

**Administrator deletion is verified.** The live test exercised `xaciona.pg9_admin_delete_account(...)` under `xaciona_app`, verified target-user deletion and matching `join_requests` cleanup, and confirmed the app role has no direct `join_requests` DELETE privilege. Scoped administrator creation/update/password-reset operations also passed.

**Member self-deletion is verified.** Migration `0008` adds `xaciona.pg9_member_delete_account(BIGINT,TEXT,TEXT)`, a narrowly scoped `SECURITY DEFINER` function with a fixed search path, row security disabled for the function, and EXECUTE granted to `xaciona_app`. It composes the existing `0007` tombstone operation with cleanup of `security_verification_grants`, `totp_recovery_codes`, `sessions`, `login_challenges`, `user_settings`, `privacy_exceptions`, `blocked_users`, and `uploads`. The live test verified the tombstone fields and absence of those dependent rows. No direct DELETE privilege on `user_settings` was granted to `xaciona_app`.

The runtime suite also verified application startup/login, member password change, TOTP enrollment/disable, exact migration-ledger preparation and application-role privilege restrictions. The earlier 21-pass/1-failure run is historical and is superseded by the accepted 22-pass report.

### 1.4 Migration and source-state boundaries

- `0006` contains the administrator account-deletion function and registration-request cleanup.
- `0007` contains scoped member password/TOTP/tombstone operations.
- `0008` contains the scoped member account cleanup wrapper.
- The accepted PG-9.2 clone reached exact ledger `0001`–`0008`; the source staging database remained unchanged during the run.
- Migrations are forward-only and immutable after application. Do not edit migration SQL or checksums; future changes require a new migration.
- Keep SQLite compatibility: the PostgreSQL routes use scoped functions while the existing SQLite paths remain available.

## 2. Immediate next tasks

1. Preserve the accepted PG-9.2 report and implementation. Do not re-run or re-apply `0007`/`0008` without a concrete regression or new acceptance requirement.
2. Review `docs/PG-9.3-DISASTER-RECOVERY.md` and the PG-9.3 Windows runner before execution. Its historical PG-9.1 report records ledger `0005`, while the PG-9.2 read-only staging baseline was `0001`–`0006`; keep historical reports immutable and verify current staging state independently.
3. Execute PG-9.3 backup/restore acceptance on its generated disposable target, then complete the operator-controlled PostgreSQL restart/pool-recovery drill. Confirm source read-only behavior, key/file continuity, checksums, and disposable cleanup.
4. Complete PG-9.4 operational readiness, PG-9.5 HTTP/WebSocket load/soak testing, and PG-9.6 consolidated PG-9 acceptance.
5. Keep PG-10 production cutover blocked until separate explicit authorization and a formal go/no-go review. SQLite remains production source of truth.

## 3. Repository and host environment

### 3.1 Windows working tree

Project root reported by the operator:

`C:\Users\Darshvici\StudioProjects\Xaciona`

Shell: Windows PowerShell. Python virtual environment: `.venv\Scripts\python.exe`. Python version: `3.14.11`. PostgreSQL utilities are installed under:

`C:\Program Files\PostgreSQL\18\bin`

The operator's PG-9.2 setup uses `PYTHONPATH` containing the repository root and `src` (commonly `$env:PYTHONPATH = "$PWD;$PWD\src"`). The virtual environment contains pytest 9.2.0.

### 3.2 Database roles and credentials

- `xaciona_owner`: owns schema objects; used transaction-locally by migration tooling.
- `xaciona_migrator`: applies forward-only migrations and seeds controlled synthetic fixtures on disposable tests.
- `xaciona_app`: application runtime role; must not own schema objects or perform migrations/DDL.
- `postgres`: local database administration used by guarded Windows runners.

Credentials are locally protected using CurrentUser DPAPI through:

- `scripts/database/windows/Xaciona.PostgreSQLCredentials.psd1`
- `scripts/database/windows/Xaciona.PostgreSQLCredentials.psm1`

Never ask the operator to paste passwords, DPAPI plaintext, tokens, TOTP seeds or recovery codes. Do not print or commit them.

### 3.3 Source package and live tree

Use the operator's live working tree as authoritative and inspect `git status` before applying any archive. Prior uploaded project ZIPs and phase-specific patch bundles are snapshots from different points in the work; do not assume they contain the latest `app/`, migration registry, tests or PowerShell runner. The operator's accepted PG-9.2 run confirms the live tree used migrations `0001`–`0008` and the updated disposable runtime runner. Do not overwrite the accepted working tree with an older archive.

## 4. Current function-to-route integration map

| Route operation | PostgreSQL function / migration |
|---|---|
| Admin creates an account from a join request | `xaciona.pg9_create_member_for_admin(...)` (`0005`, routed through `chat_services.create_user`) |
| Administrator updates another account | `xaciona.pg9_admin_update_account(...)` (`0005`) |
| Administrator resets another account's password | `xaciona.pg9_admin_reset_account_password(...)` (`0005`) |
| Administrator deletes another account | `xaciona.pg9_admin_delete_account(...)` (`0006`); live runtime test passed, including `join_requests` cleanup |
| Member changes own password | `xaciona.pg9_member_change_password(...)` (`0007`) |
| Start TOTP enrollment | `xaciona.pg9_member_begin_totp_enrollment(...)` (`0007`) |
| Complete TOTP enrollment | `xaciona.pg9_member_complete_totp_enrollment(...)` (`0007`) |
| Disable TOTP | `xaciona.pg9_member_disable_totp(...)` (`0007`) |
| Member self-deletion | `xaciona.pg9_member_delete_account(...)` (`0008`) wraps the `0007` tombstone and performs scoped dependent-row cleanup; verified in accepted disposable PostgreSQL runtime |

`chat_services.create_user` uses the scoped PostgreSQL member-creation function and rejects browser first-admin bootstrap/member creation without an administrator actor. SQLite retains its supported INSERT fallback.

## 5. Database and security invariants

1. **Never modify the production SQLite database during PG-9 work.** Do not change backend selection for normal production traffic.
2. **Never apply migrations `0007` or `0008` to `xaciona_pg42_test` as part of PG-9.2 runtime acceptance.** Clone the read-only `0001`–`0006` staging baseline and migrate only the generated disposable target.
3. No PG-10 production cutover has been authorized. Do not switch normal application traffic to PostgreSQL, introduce dual writers, or retire SQLite.
4. Applied migrations are immutable. Add forward-only migrations; never edit SQL/checksums of applied migrations `0001`–`0008`.
5. Do not solve `InsufficientPrivilege` by granting broad table or column `INSERT`, `UPDATE`, `DELETE`, sequence, schema-owner or DDL privileges to `xaciona_app`.
6. Keep role separation: owner, migrator and app. The app role must remain least-privileged and must not own schema objects.
7. Preserve audit history, TOTP encryption/key continuity, rate-limit key continuity, session revocation, CSRF and step-up checks, authorization, last-active-admin protection and deletion transaction atomicity.
8. SQLite compatibility must remain intact for shared routes and SQL. Keep SQLite fallbacks where the code currently supports them.
9. Preserve the five PG-6 unavailable historical file payloads as an explicit accepted scope exclusion. Do not fabricate payloads or claim identity-level reconciliation from a count-only match.
10. Acceptance writes must be confined to generated disposable databases; inspect reports to confirm the generated database and temporary artifacts were removed.

## 6. Useful commands (Windows PowerShell)

Run from the project root with `.venv` activated. The PG-9.2 commands below are retained for reproduction/regression investigation; PG-9.2 is already accepted and does not need to be rerun for the next phase.

Check PostgreSQL readiness:

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432
```

Check/start the PostgreSQL Windows service (service start may require an elevated PowerShell):

```powershell
Get-Service -Name 'postgresql-x64-18'
Start-Service -Name 'postgresql-x64-18'
```

Compile application and scripts:

```powershell
python -m compileall -q app scripts/database/pg92_prepare_runtime_clone.py
```

To reproduce the focused PG-9.2 offline regression suite:

```powershell
$env:PYTHONPATH = "$PWD;$PWD\src"
python -m pytest tests/database/test_pg91_admin_migration.py tests/database/test_pg92_prepare_runtime_clone.py tests/database/test_pg92_member_security_migration.py tests/database/test_pg92_scoped_delete_migration.py tests/database/test_pg92_windows_runtime_runner.py tests/database/test_postgresql_migrations.py tests/test_12_account_controls.py -v
```

To repeat PG-9.2 acceptance in a newly generated disposable clone (only when needed):

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
& ".\scripts\database\windows\PG9-Run-RuntimeAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test"
```

Display the newest report:

```powershell
$reportDir = Join-Path $env:LOCALAPPDATA "XACIONA\PG9-Reports"
$latest = Get-ChildItem $reportDir -Filter "PG92-runtime-*.json" |
    Sort-Object LastWriteTime -Descending | Select-Object -First 1
if ($latest) { Get-Content $latest.FullName -Raw }
```

Do not run the runtime suite against production SQLite or directly against the staging database. Do not rerun accepted PG-9.2 merely to refresh its status; repeat it only for a concrete regression, changed implementation, or explicitly requested evidence refresh.

## 7. Migration history relevant to PG-9

- `0001`–`0004`: accepted PostgreSQL schema, application runtime and security migrations.
- `0005`: `pg91_scoped_administrator_account_operations`; scoped member creation, administrator update/reset/delete functions and private actor validator.
- `0006`: `pg92_scoped_account_deletion_cleanup`; scoped administrator deletion including registration-request removal inside `pg9_admin_delete_account`.
- `0007`: `pg92_scoped_member_security_operations`; member password, TOTP enrollment/disable and account-tombstone functions.
- `0008`: `pg92_scoped_member_account_cleanup`; its scoped member-delete function wraps the immutable `0007` tombstone and removes dependent account rows. It was applied transactionally only to the generated PG-9.2 disposable clone and passed live runtime acceptance. It was not applied to staging by that acceptance run.

Never copy checksums or migration state from a stale archive over the live registry. The accepted PG-9.2 run used source baseline `0001`–`0006` and verified final disposable ledger `0001`–`0008`.

## 8. Documentation map

- `docs/POSTGRESQL-MIGRATION-ROADMAP.md` — PG-3 through PG-12 roadmap and current status.
- `docs/PG-9-ARCHITECTURE.md` — PG-9 phases, safety boundaries and gates.
- `docs/PG-9.1-CROSS-SYSTEM-ACCEPTANCE.md` — accepted historical cross-system evidence and original ledger snapshot.
- `docs/PG-9.1-REMEDIATION-ADMINISTRATOR-OPERATIONS.md` — historical migration `0005` scope and current follow-up.
- `docs/PG-9.2-APPLICATION-RUNTIME.md` — accepted PG-9.2 runtime evidence, tested scope, migration ledger and safety controls.
- `docs/PG-9.2-3-IMPLEMENTATION-NOTES.md` — PG-9.2 accepted implementation and PG-9.3 execution boundaries.
- `docs/PG-9.3-DISASTER-RECOVERY.md` — backup/restore and operator-controlled restart drill; review stale preconditions before running.
- `scripts/database/README.md` — database script inventory and operating guidance.
- `docs/architecture/database-backend-contracts.md` and `docs/architecture/database-configuration.md` — backend adapter contracts and configuration.

## 9. Rules for future AI agents

- Read this handoff and the relevant phase document first; inspect live source before editing.
- Do not ask the operator to repeat information already recorded here. Ask only when a genuinely required fact is missing and cannot be read from the repository or a report.
- Make narrow, reviewable changes. Preserve timestamped backups where the operator's workflow requires them.
- Never represent compile success or offline tests as live PostgreSQL acceptance.
- PG-9.2 is accepted on the evidence recorded in its runtime report. Preserve that report; only reopen the phase for a concrete regression, changed implementation, or explicitly requested new acceptance scope.
- Never mark PG-9 complete until PG-9.1 through PG-9.6 required gates are resolved or explicitly waived by the operator with evidence.
- PG-10 production cutover requires a separate explicit authorization and formal go/no-go review. It is not implied by PG-9 acceptance.
- Keep frontend files unchanged for this database workstream unless the operator explicitly asks for frontend changes.
- No secret values, personal data or raw production SQLite content belong in this file, logs, reports committed to source control or AI prompts.

## 10. GitHub Actions and public CI boundary

The public workflow is `.github/workflows/ci.yml`. It is a non-deploying CI/build-validation workflow with these checks:

- Python 3.13 and 3.14 full pytest suite on Ubuntu and Windows, with `XACIONA_DB_BACKEND=sqlite` and ephemeral test data.
- Python bytecode compilation (`compileall`).
- Browser JavaScript syntax validation on Ubuntu with Node.js 22.
- Docker Compose configuration validation and a SQLite-first Docker image build.
- JUnit XML and application coverage XML artifacts uploaded per Python matrix job.

Do not add the PG-9 Windows runtime/recovery runners to public CI. Those tools depend on an operator-managed PostgreSQL service, DPAPI-resolved credentials, verified staging metadata and disposable-database lifecycle controls. Public CI must not read or write staging/production databases, access secrets needed for migration, publish images, deploy servers, or perform PG-10 cutover. The PostgreSQL live-runtime tests are expected to skip in the public SQLite-only CI environment; their acceptance evidence remains in the operator-local PG-9 reports.

The workflow deliberately does not claim PostgreSQL runtime, backup/restore, physical-device/LAN, HTTP/WebSocket production load, or production-deployment acceptance. Visitors can inspect current runs and download JUnit/coverage artifacts from the repository Actions tab. A branch ruleset must be configured in GitHub settings separately; a workflow file does not enable branch protection.
