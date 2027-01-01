# PG-9.4 – BLOCKED: PostgreSQL Operational Readiness

**Status** **BLOCKED** for operational acceptance. Tooling is implemented;
partial host evidence exists. Approved identities and policies, live verification,
alert delivery, all eight drills and operator sign-off remain required. See the
[acceptance register](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md). No cutover is authorized.

## Purpose

PG-9.4 turns the accepted PG-9.2 application runtime and PG-9.3 recovery evidence into an operator-owned, evidence-backed operating model. It covers service and role posture, connection capacity, pool diagnostics, TLS observation, storage capacity, protected credentials, incident ownership, retention, and operational procedures.

The first deliverable is `scripts/database/pg94_operational_readiness.py`, invoked on Windows through `scripts/database/windows/PG94-Run-OperationalReadiness.ps1` or its `.cmd` launcher.

## PG-9.4.1 read-only inventory

The inventory is intentionally restricted to a loopback PostgreSQL endpoint, a database named `xaciona_pg*_test`, and the `xaciona_app` runtime role. It requires a passed PG-9.3 recovery report for the same staging database.

It records:

- PostgreSQL version, server identity, recovery/standby state, connection limits, and reserved slots.
- Actual TLS use, negotiated protocol and cipher, plus configured server SSL state. This is an observation of local staging, not proof of a remote TLS policy.
- Cluster, database, and current-role client connection counts; active/idle/idle-in-transaction counts; oldest open transaction age; ungranted locks; deadlock and temporary-file counters.
- Database size and WAL/replication-related settings as informational observations only.
- `xaciona_app`, `xaciona_owner`, and `xaciona_migrator` login, privilege, membership, and schema/object ownership posture.
- Sanitized pool configuration, pool state, allowlisted pool counters, and aggregate application metrics. SQL text, DSNs, passwords, and raw credential material are never placed in the report.
- A projected connection budget: configured maximum pool size multiplied by the assumed application worker/process count, combined with observed non-application connections and PostgreSQL reserved slots.
- Available capacity on the PostgreSQL data volume, XACIONA data/durable-file volume, and backup workspace. Exact paths are not emitted.

All three capacity measurements must be available for the inventory's `storage_capacity_measured` check to pass. A missing or rejected volume path leaves the report at `review_required`.
- Windows PostgreSQL service status, startup mode, and a coarse service-account class.
- Whether the CurrentUser DPAPI credential was successfully resolved by the Windows wrapper.
- Whether the supplied PG-9.3 recovery report is accepted, matches the selected staging database, and records successful cleanup/restart evidence.

Database inspection uses a transaction explicitly set to `READ ONLY` and verifies `transaction_read_only` before the inventory queries. The tool does not execute DML, DDL, migrations, configuration changes, credential rotation, service control, backups, restore, or SQLite access. It does not restart PostgreSQL.

## What the first inventory does not decide

A successful `inventory_complete` status means the technical snapshot was collected and the hard technical gates passed. It is not full PG-9.4 acceptance. Operators must still review and approve:

1. Warning/critical disk-space thresholds and alert thresholds for connections, pool waits, lock waits, long transactions, deadlocks, and slow queries.
2. Alert recipients, on-call ownership, escalation windows, incident authority, and operator access.
3. Credential rotation owner, rotation schedule, revocation procedure, and recovery process.
4. Remote deployment TLS minimum protocol/cipher policy, certificate validation, expiry monitoring, and renewal owner.
5. Audit/data retention periods and recurring audit-chain/file-store integrity review cadence.
6. Application worker count assumptions and connection budget for all workers plus migration, maintenance, monitoring, and other services.
7. Whether WAL archiving, replication, or point-in-time recovery objectives are required. This inventory does not claim HA or PITR readiness.
8. Startup/shutdown and pool-exhaustion incident runbooks, escalation and recovery decision points.

Every control must eventually have an owner, executable check or runbook, evidence, and an approved outcome. Unresolved critical operational or security gaps block PG-9.4 acceptance.

## Windows execution

From the XACIONA project root, with `.venv` available and the local PG-9.3 report retained:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
$env:PYTHONPATH = "$PWD;$PWD\src"

& ".\scripts\database\windows\PG94-Run-OperationalReadiness.ps1" `
    -PostgreSQLDatabase "xaciona_pg42_test" `
    -ApplicationProcesses 1
```

The wrapper resolves the `xaciona_app` credential using the existing Windows CurrentUser DPAPI store, reads the explicitly selected PostgreSQL Windows service metadata (supporting `XacionaPostgreSQLNN` and standard `postgresql-x64-NN` service names), verifies the service command line identifies `pg_ctl.exe` or `postgres.exe`, and selects the latest passed PG-9.3 recovery report for the same database. It restores the prior process environment and clears the in-memory password value in `finally`.

Reports are written to `%LOCALAPPDATA%\XACIONA\PG9-Reports` using the `PG94-operational-readiness-*.json` name. Reports contain operational metrics and coarse classifications only; they must be reviewed before being shared. They are local operator evidence and must not be committed to Git.

## PG-9.4 work plan

- **PG-9.4.1:** Read-only operational inventory and evidence — initial implementation.
- **PG-9.4.2:** Approve thresholds, alert ownership, escalation, and dashboards/diagnostic procedures.
- **PG-9.4.3:** Document credentials, DPAPI, service-account and key-continuity ownership/rotation runbooks.
- **PG-9.4.4:** Document TLS, certificate validation/renewal, retention, audit and file integrity operations.
- **PG-9.4.5:** Validate connection budget and pool/startup/shutdown/exhaustion runbooks across actual worker topology.
- **PG-9.4.6:** Execute operational drills, collect sanitized evidence, close critical gaps, and issue consolidated acceptance.

## Safety boundary

The tool targets only local `xaciona_pg*_test` staging and uses `xaciona_app`. Staging inspection is read-only. Production SQLite is not opened or modified. No service is stopped, started, or restarted. No role, grant, TLS setting, key, password, or schema is changed. PG-10 production cutover remains a separate authorization gate.

## PG-9.4.2 monitoring policy and alert evaluation

The offline evaluator is `scripts/database/pg94_monitoring.py`. It consumes a sanitized `inventory_complete` PG-9.4.1 report and an operator-approved policy JSON file. It does not open PostgreSQL connections, deliver notifications, change configuration, or control services.

The source-controlled policy template is `docs/templates/PG-9.4.2-monitoring-policy.template.json`. It intentionally has `approval.status: draft` and null warning/critical values. Do not replace these with generic values or treat example thresholds as approved. The operator must approve:

- warning and critical levels for connection and pool utilization, pool waiting requests, lock waits, long transactions, long active queries, deadlocks, application query duration, checkout failures, reconnect failures, and free capacity on each of the three monitored volumes;
- policy owner, approver, UTC approval time, on-call group and incident authority;
- alert recipients, acknowledgement windows and escalation destination/timing.

The evaluator enforces threshold direction and ordering: for higher-is-worse metrics the critical value must exceed warning; for free-space metrics the critical value must be below warning. Percentages must be within 0–100. Missing measurements are `data_incomplete`, never healthy. A draft or incomplete policy is `policy_incomplete`; no unapproved thresholds are used.

Run after a successful PG-9.4.1 inventory:

```powershell
$policy = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports\pg94-monitoring-policy.json'
$inventory = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports\PG94-operational-readiness-<timestamp>-<runid>.json'
$output = Join-Path $env:LOCALAPPDATA 'XACIONA\PG9-Reports\PG942-monitoring-<timestamp>.json'
& ".\.venv\Scripts\python.exe" ".\scripts\database\pg94_monitoring.py" `
    --inventory-report $inventory --policy $policy --output-report $output
```

Copy the template to the local policy path and complete it only after operator approval. The output is a local finding report; its `alerts` are not sent by this evaluator and alert recipients are not copied into result reports. The separate `pg94_alert_dispatch.py` component can prepare a manual-operator delivery plan or send a sanitized HTTPS webhook notification only when explicitly invoked with `--dispatch`, using an operator-configured environment variable for the endpoint. Endpoint values and response bodies are not copied into reports. The `pg94_dashboard.py` component produces a static HTML snapshot, not a live monitoring service. Operators must approve routes, recipients, escalation ownership and delivery tests before relying on notifications.

Metrics are point-in-time observations. `deadlocks_since_stats_reset` is a cumulative PostgreSQL statistics counter, so operators must interpret it alongside the statistics reset/restart timeline. The local pool/application counters are process-lifetime aggregates from the PG-9.4.1 runtime snapshot, not fleet-wide telemetry or a persistent time series.

## PG-9.4.3 credential, DPAPI and key operations

See `docs/PG-9.4-CREDENTIAL-OPERATIONS.md` and the ownership template `docs/templates/PG-9.4.3-credential-ownership.template.json`.

The read-only Windows verifier is `scripts/database/windows/PG94-Test-CredentialStore.ps1`. Run it under the intended application Windows identity and loaded user profile, supplying the exact expected identity from the approved operator register:

```powershell
& ".\scripts\database\windows\PG94-Test-CredentialStore.ps1" `
    -ExpectedWindowsIdentity "DOMAIN\approved-app-identity"
```

It checks the DPAPI protected files, CurrentUser decryptability, reparse-point avoidance, directory/file ACL restriction to the current identity and `SYSTEM`, and the expected execution identity. It does not connect to PostgreSQL and does not create, rotate, revoke, reset, or print credential material. Its report contains the current Windows identity and must remain local.

The ownership template remains deliberately unapproved. Credential owners, application/service identities, rotation intervals, revocation authority, recovery owners and the three cryptographic-key owners must be supplied by the operator. No password-rotation schedule or named owner is inferred by this project update.


## Consolidated PG-9.4 acceptance

PG-9.4.1 is the technical inventory producer. The canonical operator acceptance flow for PG-9.4.2–PG-9.4.6 is `scripts/database/pg94_operations.py` using `scripts/database/PG94-Operations-Policy.template.json`, the inventory report, and three linked PG-9.4.3 credential verifier reports (application, migration and DBA identities). `scripts/database/pg94_monitoring.py` and `docs/templates/PG-9.4.2-monitoring-policy.template.json` remain a standalone evaluator/schema and are not the consolidated acceptance path. The separate `pg94_alert_dispatch.py` and `pg94_dashboard.py` tools provide optional notification dispatch and a static dashboard snapshot. See `docs/PG-9.4-OPERATIONS-AND-ACCEPTANCE.md` for the full completion sequence.
