# PG-9.4 implementation notes

## Initial implementation: PG-9.4.1

Added a read-only operational inventory and guarded Windows launcher.

### New files

- `scripts/database/pg94_operational_readiness.py`
- `scripts/database/windows/PG94-Run-OperationalReadiness.ps1`
- `scripts/database/windows/PG94-Run-OperationalReadiness.cmd`
- `tests/database/test_pg94_operational_readiness.py`
- `docs/PG-9.4-OPERATIONAL-READINESS.md`

### Inventory areas

- Loopback/test-database/runtime-role target validation.
- Explicit PostgreSQL read-only transaction confirmation.
- Server/TLS/activity/locks/deadlock/WAL/database-size observations.
- Application/owner/migrator role and object ownership review.
- Sanitized existing pool configuration, counters, and application metrics.
- Worker-aware theoretical pool connection budget.
- Disk capacity for DB data, application durable data, and backup workspace; all three measurements are required for the storage-capacity check to pass.
- Windows service status/start mode/account class and DPAPI credential resolution evidence.
- Passed PG-9.3 report linkage.

### Current result semantics

- `inventory_complete`: collection succeeded and technical hard gates passed.
- `review_required`: inventory ran, but one or more hard gates need operator attention.
- `blocked`: preflight, database inspection, or pool shutdown failed.

`inventory_complete` is not PG-9.4 overall acceptance. Policy thresholds, alert routing, credential rotation ownership, remote TLS policy, retention, and runbook ownership remain operator decisions.

### Safety

No DML, DDL, migration, configuration changes, credential rotation, service control, backup, restore, or SQLite access is performed. The Windows wrapper does not start, stop, or restart PostgreSQL. Local reports are written outside the repository under `%LOCALAPPDATA%\XACIONA\PG9-Reports`.

### Verification

The automated tests exercise target guards, connection-budget arithmetic, role-security rejection paths, read-only enforcement, disk reporting (including failure when any required volume is unavailable), PG-9.3 evidence validation, report sanitization, and Windows runner safety contracts. Actual PG-9.4 runtime inventory still needs to be executed by the operator against local staging.

## PG-9.4.2 implementation

Added:

- `scripts/database/pg94_monitoring.py` — offline evaluation of sanitized PG-9.4.1 inventory metrics against an approved policy.
- `docs/templates/PG-9.4.2-monitoring-policy.template.json` — intentionally draft policy with null thresholds and unassigned owners/recipients.
- `tests/database/test_pg94_monitoring.py` — policy gating, threshold direction/order, alert classification, missing metric and report-safety tests.

The evaluator covers PostgreSQL connection utilization, pool utilization/waiting, lock waits, oldest transaction/query, deadlocks, free capacity on all three required volumes, aggregate query max duration, checkout failures and reconnect failure events. It refuses non-accepted/non-read-only/non-loopback input. It writes findings only; it has no PostgreSQL connection path and sends no notifications. Host-specific thresholds, owners, escalation policy and actual alert transport remain operator decisions.

## PG-9.4.3 implementation

Added:

- `scripts/database/windows/PG94-Test-CredentialStore.ps1` — Windows CurrentUser DPAPI credential-store verification with ACL and reparse-point checks; secret values are not emitted.
- `docs/PG-9.4-CREDENTIAL-OPERATIONS.md` — role separation, DPAPI identity constraints, controlled rotation/revocation/compromise/recovery procedures, and database/key continuity.
- `docs/templates/PG-9.4.3-credential-ownership.template.json` — draft owner/identity/rotation/recovery register with no invented owners or intervals.

The verifier does not connect to PostgreSQL or change credentials, roles, grants or keys. It verifies the `xaciona_app` credential under the application CurrentUser DPAPI identity and flags any `xaciona_migrator` or `postgres` credential exposed in that application profile. Those elevated credentials must remain in separately controlled administrative profiles. Actual Windows execution under the deployed application identity, confirmation of service/profile behavior, and operator approval of the ownership register remain pending. No automated credential rotation was added: the existing credential module intentionally reuses existing credentials, and any future rotation must coordinate the PostgreSQL role change with the protected DPAPI replacement under a separately approved change.

## Combined verification boundary

Automated tests run in this development environment do not constitute Windows DPAPI, Windows ACL, PostgreSQL staging, alert delivery or service-account acceptance. PG-9.4.1 host inventory and PG-9.4.3 credential verification must still be run on the actual Windows staging host. PG-9.4.2 policy approval must be completed by the operator before its evaluator can report `normal`, `warning` or `critical`.


## PG-9.4.4–PG-9.4.6 implementation

Added the consolidated offline validator `scripts/database/pg94_operations.py`, canonical policy template `scripts/database/PG94-Operations-Policy.template.json`, Windows acceptance runner `scripts/database/windows/PG94-Run-OperationsAcceptance.ps1` / `.cmd`, and tests in `tests/database/test_pg94_operations.py`.

The acceptance validator now enforces: all 16 named PG-9.4.1 technical checks; all required monitoring metrics and approved warning/critical threshold ordering; absence of unresolved warning/critical findings in the inventory snapshot; identification/evidence of the live application telemetry source; warning and critical routes plus escalation and a real delivery-test evidence record; linked PG-9.4.3 DPAPI verifier evidence with expected Windows identity and role checks; remote TLS requirements or an explicit loopback-only not-applicable record; positive operator-approved retention periods, legal-hold procedure evidence, recurring audit-chain and durable-file manifest review evidence; confirmed worker topology and a calculated connection budget; five owner-reviewed operational runbooks; eight timestamped non-destructive drills; prerequisite subphase pass results; and separate final PG-9.4 approval. The report emits sanitized filenames and results only.

The PG-9.4.1 PowerShell launcher now defaults to the repository-documented PostgreSQL service name `XacionaPostgreSQL18` and restricts service-name input to the XACIONA-managed versioned service naming pattern. It remains read-only and will not start/restart PostgreSQL.

The canonical acceptance runner requires three actual credential-store verifier reports: one for the `xaciona_app` runtime identity, one for `xaciona_migrator`, and one for the `postgres` DBA identity. It links all three with the host inventory and local policy, verifies that the Windows identities are distinct and match the policy register, and rejects privileged role credentials present in the application profile. The standalone `pg94_monitoring.py` remains available for its separate legacy policy schema; it is not the consolidated acceptance command.

Automated validation in a non-Windows development environment can test policy rules, report sanitization, CLI behavior and source contracts only. It cannot prove Windows DPAPI/ACL behavior, the actual XACIONA runtime identity, live staging PostgreSQL inventory, real alert transport, host storage/retention policy or drill completion. Therefore source implementation is delivered, but PG-9.4 must remain open until operator evidence is collected and the consolidated report returns `accepted`.


## PG-9.4 implementation completion update — operational tooling batch

Added the separate PG-9.4.2 notification and dashboard components:

- `scripts/database/pg94_alert_dispatch.py` — policy-gated HTTPS webhook dispatcher, dry-run planning, sanitized delivery state, retries, acknowledgements and once-per-incident escalation. No network call occurs unless `--dispatch` is supplied.
- `scripts/database/pg94_dashboard.py` — escaped, self-contained static HTML snapshot with a restrictive Content Security Policy; it is not a live endpoint.
- `tests/database/test_pg94_alert_dispatch.py` and `tests/database/test_pg94_dashboard.py` — tests for dispatch modes, retry/escalation state, endpoint sanitization, report validation and static HTML safety.

Strengthened PG-9.4.3 identity separation:

- `scripts/database/windows/PG94-Test-RoleCredentialStore.ps1` — read-only CurrentUser DPAPI/ACL verifier for `xaciona_migrator` and `postgres` under their own Windows identities.
- `pg94_operations.py` now requires the app, migration and DBA verifier reports, compares their actual identities to the policy register, rejects duplicate identities, and checks each privileged role's file/ACL/DPAPI evidence.
- `PG94-Run-OperationsAcceptance.ps1` and the Python CLI accept both privileged verifier report paths.

The implementation and cross-platform tests are complete for the components exercised here. PowerShell execution on the actual Windows staging host, notification endpoint testing with approved routes, host-specific policy decisions, the eight operator drills, and final operator acceptance remain outstanding. The PG-9.4 phase must remain open until those checks are completed.
