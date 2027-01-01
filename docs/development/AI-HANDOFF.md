# XACIONA — Project Handoff for AI Coding Agents

## 2027-01-01 — Enhancement gate-readiness work

Changes through `917ced0` add Windows runtime search-path coverage and require
bound drill attestations and a timezone-aware OA-6 approval timestamp.
Synthetic PG-9.5/9.6 and offline PG-10 guard tests passed. Focused gate tests
passed 204. Windows Python 3.14.11 SQLite baseline was 1,303 passed, 17 skipped,
1 failed. Final regression was 1,326 passed, 17 skipped, 1 failed on the same
Windows password-pipe test. CI not yet run for these commits.

The PG-11 disposable rehearsal remains blocked by the plan's prohibition on
creating credentials and keys. No staging or production database was accessed,
and no operational approvals were recorded. PG-9.4 remains blocked, PG-9.5
operational acceptance and PG-9.6 consolidation remain pending, PG-10 cutover
is unauthorized and PG-11 policies remain unapproved. Use the
[decision sheet](../PG-OWNER-DECISIONS.md) and [host runbook](../PG-HOST-RUNBOOK.md).

See the [final completion review](../FINAL-COMPLETION-REVIEW.md) for the latest
read-only host findings, local regression results and remaining release gates.

## Release defaults

New installations use private PostgreSQL 18 through `start.bat` or Docker Compose. SQLite is explicit legacy mode. LAN access is opt-in with `start.bat --lan`; normal startup binds loopback. The historical staging acceptance notes below do not describe every new installation.

> **Release backend:** PostgreSQL 18 for new installations, with explicit SQLite legacy mode.
> **Historical migration gates:** Original production cutover remains separately authorized. Historical staging reports below retain their original scope.

Read this handoff before changing code. Inspect the live working tree, `git status`, the latest relevant acceptance report, and the phase document. Historical reports are point-in-time evidence and must not be edited to satisfy newer preconditions.

The latest read-only OA-1 follow-up refreshed service and inherited ACL metadata.
The offline OA-6 validator remains incomplete. The local policy has no approved
runtime identities or worker topology. Obtain scoped authorization before live
credential checks, alert delivery or host remediation. The
[SQLite inventory](../SQLITE-RETIREMENT-INVENTORY.md) retains migration and
recovery support.

## 1. Current position

PG-3 through PG-8 have passed their reported staging acceptance. PG-9.1, PG-9.2 and PG-9.3 are accepted on the isolated staging/disposable validation environment. PG-9.4 remains operationally open pending actual Windows staging inventory and DPAPI verification, approved monitoring/credential/TLS/retention policy, a real alert-route delivery test, current audit/durable-file evidence, confirmed worker topology, reviewed runbooks, eight non-destructive drills and formal consolidated sign-off. PG-9.5 disposable technical load and soak testing passed, with operational acceptance pending. PG-9.6 remains pending accepted prerequisites. WP-7 was accepted within the limited source scope described in the [closure review](../PG10-REPRESENTATIVE-DATA-REHEARSAL.md#wp-12-closure-review). PG-10 production cutover is a separate authorization gate and has not been approved.

| Phase | Scope | Priority | Status |
|---|---|---:|---|
| PG-3 | PostgreSQL schema and migration infrastructure | Critical | Complete / staging accepted |
| PG-4 | Authentication and account-management migration | Critical | Complete / staging accepted |
| PG-5 | Messaging, groups and conversation migration | Critical | Complete / staging accepted |
| PG-6 | File management, polls and attachment migration | High | Complete with explicit PG-6.3 waiver for five unavailable historical payloads; metadata/message references preserved; identities reconciled in PG-9.3 |
| PG-7 | Security Layers 2–6 database migration | Critical | Complete / staging accepted |
| PG-8 | Connection pooling and database optimization | High | Complete / staging accepted; HTTP/WebSocket E2E load remains PG-9.5 |
| PG-9 | Migration utility and operational readiness | Critical | PG-9.1–9.3 accepted; PG-9.4 host approval pending; PG-9.5 technical tests passed, operational acceptance pending; PG-9.6 pending |
| PG-10 | Full regression testing and production cutover | Critical | Disposable engineering tested; WP-7 accepted within documented scope; production cutover unauthorized |
| PG-11 | PostgreSQL backup and recovery management | High | Implemented and disposable recovery tested; owner policies and operational deployment pending |
| PG-12 | SQLite legacy-mode retirement (optional) | Medium | Blocked pending cutover and recovery acceptance; retain legacy support |

## 2. PG-9 accepted evidence

### 2.1 PG-9.1

Historical report: `PG91-cross-system-20261225-193939-661-c8d93baf8f.json` under `%LOCALAPPDATA%\XACIONA\PG9-Reports`. It recorded migration ledger version `0005` at its generation time. It remains historical evidence; it is not the current source-ledger snapshot.

### 2.2 PG-9.2

Accepted runtime report: `PG92-runtime-20261228-095331-209-c0ea858d9c84.json`.

- Staging source: `xaciona_pg42_test`, baseline `0001`–`0006`.
- Disposable clone: `xaciona_pg92_runtime_c0ea858d9c84_test`.
- Migrations `0007` and `0008` applied transactionally to that disposable clone only.
- Runtime role: `xaciona_app`.
- Result: **22 passed, 0 failed, 0 errors, 0 skipped; zero known runtime gaps.**
- The report records source staging and production SQLite unchanged, disposable DB/temp files removed and production cutover unauthorized.

Migrations relevant to PG-9:

- `0005`: scoped administrator account operations.
- `0006`: scoped administrator deletion cleanup (`pg9_admin_delete_account`).
- `0007`: scoped member password/TOTP/security/tombstone operations.
- `0008`: scoped member account cleanup (`pg9_member_delete_account`).

`0007` and `0008` were used in disposable acceptance. Do not apply them to `xaciona_pg42_test` merely to repeat PG-9.2.

### 2.3 PG-9.3

Final recovery report: `PG93-recovery-20261228-112903-965-f1949fd1bc2d.json`. Result: **passed**.

- Source staging: `xaciona_pg42_test`; disposable restore target: `xaciona_pg93_restore_f1949fd1bc2d_test`.
- Custom-format backup: 762,905 bytes; SHA-256 `b16734ce494dfa0d026874f2218ce9047f2e04bb1de695a0ca150be72eac6aff`.
- Restored tables: 34; no table-count differences.
- Source and restore migration ledgers matched exactly at `0006` (six contiguous, checksum-valid applied migrations; zero mismatch). The application registry includes `0007` and `0008`, pending on staging. This is expected and accepted; do not migrate staging as part of PG-9.3.
- Audit chain and cryptographic markers verified; two TOTP ciphertexts decrypted.
- Durable-data manifest: three entries / 108 bytes; exact match.
- All five current missing file IDs matched the historical PG-6.3 waiver manifest. Unclassified missing IDs, orphaned payloads and size mismatches: zero. The five payload bytes remain unavailable; do not claim they were recovered.
- Latest restart report: `PG93-restart-drill-20261228-110915-809-ce094c86da33.json`, status `passed`. It confirms service restart by operator, changed postmaster start time, app-pool reconnection, read-only query success and unchanged row counts.
- Source database/files/keys and production SQLite remained unchanged; cutover remained unauthorized.

Detailed evidence and procedures: `docs/PG-9.3-DISASTER-RECOVERY.md` and `docs/PG-9.3-ACCEPTANCE.md`.

## 3. Immediate next work: PG-9.4 host execution and acceptance

The repository implementation for all six PG-9.4 subphases is delivered. Do not spend time rebuilding these controls unless a concrete defect is found. The remaining work is operator-specific and must be performed on the actual Windows staging deployment:

1. Run `scripts/database/windows/PG94-Run-OperationalReadiness.ps1` against `xaciona_pg42_test` under the intended XACIONA application identity, passing the actual worker/process count. Review all 16 required technical checks and preserve the sanitized report locally.
2. Run `scripts/database/windows/PG94-Test-CredentialStore.ps1` under that same intended identity with the approved expected identity. Resolve the role credential results and ACL/DPAPI findings; do not auto-create or rotate credentials to clear a warning.
3. Run `scripts/database/windows/PG94-Run-OperationsAcceptance.ps1` once to create the local policy copy at `%LOCALAPPDATA%\XACIONA\PG9-Operations\PG94-Operations-Policy.json` if it does not exist.
4. Complete the local policy: approve the threshold values and warning/critical routes, name primary/secondary escalation owners, fill credential/runtime/recovery ownership, set remote TLS scope, approve retention/legal-hold and audit/file integrity cadence/evidence, confirm workers and connection reserves, and assign/review all five operational runbooks.
5. Perform and evidence a real alert delivery test; complete the eight non-destructive drills defined in `docs/PG-9.4-DRILL-PLAN.md`.
6. Rerun the acceptance runner with the selected inventory and credential reports. Resolve every issue and obtain final PG-9.4 approval. Keep all reports and the completed local policy out of Git.

Do not invent thresholds, owners, rotation schedules, TLS policy, retention periods or recovery objectives. The development container cannot prove Windows DPAPI/ACL behavior, the deployed service identity, alert delivery or operator drills. PG-9.4 acceptance does not authorize PG-10 production cutover; SQLite remains production source of truth until separate explicit PG-10 authorization.

## 4. Repository and host environment

- Windows working tree: `<repository-root>`.
- Shell: PowerShell.
- Python environment: `.venv\Scripts\python.exe` (operator reports Python 3.14.11).
- PostgreSQL utilities: `C:\Program Files\PostgreSQL\18\bin`.
- Local staging database: `xaciona_pg42_test` on `127.0.0.1:5432`.
- Runtime role: `xaciona_app`; migrator: `xaciona_migrator`; owner: `xaciona_owner`.
- Machine-specific reports: `%LOCALAPPDATA%\XACIONA\PG9-Reports`.

The project uses protected Windows DPAPI credentials through `scripts/database/windows/Xaciona.PostgreSQLCredentials.psd1` and `.psm1`. Never request or print passwords, DPAPI plaintext, tokens, TOTP seeds or recovery codes.

## 5. Database and security invariants

1. **Never modify production SQLite during PG-9 work.** Do not change production backend selection.
2. Treat `xaciona_pg42_test` as isolated staging, never as production.
3. Keep `xaciona_owner`, `xaciona_migrator` and `xaciona_app` separated. The app role must not own schema objects or perform migrations/DDL.
4. Do not grant broad table/column DML to work around permission failures. Use narrowly scoped privileged operations with fixed search paths and least-privilege EXECUTE grants.
5. Applied migrations and checksums are immutable; future schema changes are forward-only.
6. Source staging checks are read-only unless a separately documented phase explicitly authorizes a specific staging change. PG-9.3 restore writes belong only to generated disposable targets.
7. Restore the database together with its matching `audit.key`, `rate_limit.key`, `totp.key` and durable file store. Never regenerate a key to bypass a verification failure.
8. Keep the five PG-6.3 unavailable payloads as a documented exclusion. The identity manifest verifies file IDs only; it does not restore payload bytes. Unknown missing identities must block acceptance.
9. Keep uploads_tmp/ excluded from durable backup as documented transient incomplete-upload state.
10. Do not commit `.env`, DPAPI files, keys, certificates, database files/dumps, backup bundles, private user data, or machine-specific acceptance reports.
11. A PostgreSQL restart drill must remain operator-controlled. The utility does not start/stop/restart services and must not issue writes.
12. PG-10 production cutover requires a separate explicit authorization and formal go/no-go review.

## 6. Useful commands (Windows PowerShell)

Activate the project virtual environment (session policy may need a temporary process-scoped bypass):

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\.venv\Scripts\Activate.ps1
```

Set Python import path for database scripts:

```powershell
$env:PYTHONPATH = "$PWD;$PWD\src"
```

Check PostgreSQL readiness:

```powershell
& 'C:\Program Files\PostgreSQL\18\bin\pg_isready.exe' -h 127.0.0.1 -p 5432
```

Run PG-9.3 offline regression tests:

```powershell
python -m pytest tests/database/test_pg92_pg93_acceptance_tools.py tests/database/test_postgresql_migrations.py tests/test_repository_hygiene.py tests/test_github_ci_contract.py -v
```

Run backup/restore acceptance only against the confirmed local staging target, after a passed restart-drill report exists:

```powershell
$restartReport = Join-Path $env:LOCALAPPDATA "XACIONA\PG9-Reports\PG93-restart-drill-<timestamp>-<runid>.json"
& ".\scripts\database\windows\PG9-Run-RecoveryAcceptance.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" `
    -RestartDrillReport $restartReport
```

Run the operator-controlled restart drill only when other staging writers are quiesced and restarting the local PostgreSQL instance is safe for all databases on that instance:

```powershell
& ".\scripts\database\windows\PG9-Run-RestartRecoveryDrill.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" -TimeoutSeconds 180
```

Do not repeat accepted destructive/operational drills without a concrete need and review of the target/safety controls.

## 7. Migration history relevant to PG-9

- `0001`–`0004`: accepted PostgreSQL schema, application runtime and security migrations.
- `0005`: scoped administrator account operations.
- `0006`: scoped administrator account-deletion cleanup.
- `0007`: scoped member security operations.
- `0008`: scoped member account cleanup.

The accepted PG-9.3 source staging ledger is `0001`–`0006`; `0007` and `0008` remain pending on staging. The PG-9.2 disposable clone reached `0008`. Never conflate these two environments.

## 8. Documentation map

- `README.md` — project overview and current migration state.
- `docs/POSTGRESQL-MIGRATION-ROADMAP.md` — PG-3 through PG-12 roadmap.
- `docs/PG-9-ARCHITECTURE.md` — PG-9 stage architecture and gates.
- `docs/PG-9.1-CROSS-SYSTEM-ACCEPTANCE.md` — historical PG-9.1 evidence.
- `docs/PG-9.2-APPLICATION-RUNTIME.md` — PG-9.2 runtime result.
- `docs/PG-9.2-3-IMPLEMENTATION-NOTES.md` — PG-9.2 and PG-9.3 implementation summary.
- `docs/PG-9.3-DISASTER-RECOVERY.md` — recovery runbook.
- `docs/PG-9.3-ACCEPTANCE.md` — concise final PG-9.3 evidence.
- `docs/PG-9.4-OPERATIONAL-READINESS.md` — PG-9.4.1 inventory and PG-9.4 execution/approval gates.
- `docs/PG-9.4-OPERATIONS-AND-ACCEPTANCE.md` — consolidated PG-9.4.2–PG-9.4.6 policy, runbooks, drills and acceptance instructions.
- `docs/PG-9.4-CREDENTIAL-OPERATIONS.md` — DPAPI credentials, role operations, rotation/revocation and key continuity.
- `docs/templates/PG-9.4.2-monitoring-policy.template.json` — draft-only monitoring thresholds and alert ownership template.
- `docs/templates/PG-9.4.3-credential-ownership.template.json` — draft-only credential/key ownership register.
- `docs/PG-9.4-IMPLEMENTATION-NOTES.md` — implementation and verification boundaries for PG-9.4.1–9.4.6.
- `docs/PG-9.4-ROADMAP-ADDENDUM.md` — PG-9.4 subphase status breakdown.
- `scripts/database/README.md` — database tools and operator procedures.

## 9. Rules for future AI agents

- Read this handoff and relevant phase documents first; inspect the live source and `git status` before editing.
- Do not overwrite the user's working tree with an archive snapshot without checking versions and uncommitted changes.
- Make narrow, reviewable changes and add tests for success, failure, permissions, rollback and cleanup.
- Never represent offline tests as live PostgreSQL acceptance.
- Preserve accepted PG-9.1/9.2/9.3 evidence. Do not modify historical reports.
- Do not declare PG-9 complete until PG-9.4–PG-9.6 are accepted or explicitly waived with evidence.
- Do not imply PG-9 acceptance authorizes PG-10. Cutover requires explicit authorization.
- Do not commit secrets, user data, database exports, backup artifacts or per-run reports.
