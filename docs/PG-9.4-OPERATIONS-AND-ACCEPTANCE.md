# PG-9.4 – BLOCKED: Operational Controls and Acceptance

**Status** **BLOCKED** for operational acceptance. The controls are implemented.
The register below identifies the remaining approved host evidence and sign-off.

## Current owner-authorized execution

The latest partial host evidence is the read-only OA-1 follow-up described below.
Keep earlier WP-8 evidence unchanged until a complete authorized inventory is available.
Use the existing host checklist for OA-1 and credential verification under each
designated Windows identity. Do not repeat unsuccessful sandbox inventory attempts.

After the owner supplies the staging identity, actual health URL, CA, approved
test receiver, policy inputs, fresh OA-1 evidence and a protected report directory,
the authorized application identity can run the following. Supply the database
password and receiver token through the approved local credential mechanism.
Never put secrets in command history. The variables below are owner-provided inputs.

```powershell
$Python = (Resolve-Path .\.venv\Scripts\python.exe).Path
$env:PG94_DB_HOST = $ApprovedStagingHost
$env:PG94_DB_PORT = [string]$ApprovedStagingPort
$env:PG94_DB_NAME = $ApprovedStagingDatabase
$env:PG94_DB_USER = 'xaciona_app'
$env:PG94_DB_SYSTEM_IDENTIFIER = $OwnerVerifiedClusterIdentifier
$env:PG94_DB_SSLMODE = 'verify-full'
$env:PG94_TLS_ROOT_CERT = $ApprovedCaPath
$env:PG94_APP_HEALTH_URL = $ApprovedHealthUrl
$env:PG94_REPORT_ROOT = $ProtectedEvidenceDirectory
$env:PG94_EVIDENCE_MAX_AGE_SECONDS = [string]$OwnerApprovedMaxAgeSeconds
$env:PG94_TEST_RECEIVER_APPROVAL_SHA256 = $OwnerApprovedReceiverSha256
$env:PG94_TEST_RECEIVER_APPROVAL_REFERENCE = $OwnerApprovalReference
& $Python -m scripts.database.pg94_operational_acceptance --stage OA2
# OA2 sends warning and critical synthetic events to the approved test receiver.
& $Python -m scripts.database.pg94_operational_acceptance --stage OA3
& $Python -m scripts.database.pg94_operational_acceptance --stage OA4
& $Python -m scripts.database.pg94_operational_acceptance --stage OA5
& $Python -m scripts.database.pg94_operational_acceptance --stage OA6
```

Review each exit code and report before proceeding. OA-5 requires protected
operator drill attestations through `PG94_DRILL_ATTESTATIONS_FILE`. See the
[validator audit](PG-9.4-VALIDATOR-AUDIT.md) for the input binding and fields.
OA-6 remains incomplete until the authorized owner records the separate
approval after reviewing all evidence.

```powershell
& $Python -m scripts.database.pg94_operational_acceptance --stage OA6 --operator-signoff $OwnerIdentity --approve-final --reviewed-evidence-sha256 $OwnerReviewedEvidenceSha256 --approved-at-utc $OwnerApprovalTimestamp
```

The receiver digest and reference are owner-controlled attestations. Each
acknowledgement must identify the exact event. OA-5 distinguishes local synthetic
drills from staging evidence and requires a fresh staging query for DR-08.
The unsigned OA-6 report supplies `review_sha256` for the owner to review against
the exact evidence set. Supply that reviewed value to the final command. Any
changed evidence invalidates the approval binding.
The application-role connection must be permitted to read the cluster identifier
through `pg_control_system()`. If it cannot, the collector blocks. Do not grant
additional privileges without a separately approved security review.
Use only the owner-approved evidence age. Production cutover remains unauthorized.

**Implementation status:** Delivered in source; operator configuration, evidence, and approval remain required.  
**Scope:** Local PostgreSQL staging only (`xaciona_pg42_test`).  
**Production cutover:** Not authorized. SQLite remains the production source of truth.

## WP-9 owner handoff

**BLOCKED.** The [WP-8 host review](PG94-WORK-PACKAGE-8-HOST-REVIEW.md) is the latest fresh partial host evidence. Implementation and focused tests are complete for the scoped TLS safeguards. Historical passes remain historical. No new staging database, credential, alert or infrastructure operations were performed in WP-9.

The WP-9 read-only service metadata refresh was attempted in the current shell. Windows denied access to the CIM resource, including the listener query. No current service identity or listener result was established. An authorized staging operator must refresh the host inventory. No elevation was attempted.

### Owner decision register and blockers

| Gate | Evidence and status | Decision or evidence required |
|---|---|---|
| OA-1 service | STAGING VERIFIED for inventory only. Running `postgresql-x64-18`, NetworkService, standard installation under `C:\\Program Files\\PostgreSQL\\18\\data`. Expected `XacionaPostgreSQL18` / `xaciona_pgsvc18` is absent. Actual data DACL is protected. | Owner chooses A, a host-specific NetworkService exception after reviewing effective permissions, listener/authentication scope and shared identity risk, or B, a separately approved migration to a dedicated service identity. Neither is selected. Record approver, date, host, service, SID, directory, rationale and review date. |
| OA-1 application data | STAGING VERIFIED for ACL metadata. Data, files and uploads_tmp inherit CodexSandboxUsers ReadAndExecute/Synchronize; membership includes CodexSandboxOffline and CodexSandboxOnline. Read access can disclose SQLite and stored payloads. | Owner approves a precise read exception or a separately scoped ACL remediation. Review effective access and inheritance before deciding. No permission change is authorized here. |
| OA-1 database | HISTORICAL PASS for 16-check inventory and linked PG-9.3 evidence. Current SQL role, locks, deadlocks, WAL and capacity remain BLOCKED. | Confirm exact runtime identity, staging target and worker count; collect a fresh inventory under that identity. Keep app role least-privileged. |
| OA-2 | Local health refused connection; no approved receiver, escalation owners or deployed telemetry evidence. BLOCKED. | Confirm actual application launch mode, endpoint and isolated staging startup authorization. Approve warning/critical thresholds, separate test routes, acknowledgement contract, on-call and escalation owners. |
| OA-3 | TLS safeguards IMPLEMENTED and TESTED. Collector process reports prefer; deployed TLS unverified. Retention BLOCKED. | Approve CA/hostname and TLS deployment separately. Approve backup/log/audit/security/durable-file periods, legal holds, enforcement, scheduler owner and integrity cadence. |
| OA-4 | HISTORICAL PASS for bounded database smoke. Local pool settings and offline overcommit calculation are not worker evidence. | Confirm deployed process count, effective pool bounds, other consumers, reserves, minimum headroom and reviewed startup/shutdown/exhaustion/recovery runbooks. |
| OA-5 | Local peer EOF and offline budget simulation passed. Historical DR-01/02/03/07/08 passed, DR-04/05/06 blocked. | Collect fresh evidence and facilitator records for the eight drills below. |
| OA-6 | BLOCKED | Owner approves only after all evidence, approved exceptions and linked drill records pass. No sign-off recorded. |

### Security remediation planning

For service option A, review NetworkService sharing, protected data and key access, loopback listeners and `pg_hba.conf` authentication, then record the exact approved exception. For B, prepare a maintenance and rollback plan covering service logon rights, data and key access, backup verification and post-change health. A service change or restart requires separate authorization.

For application ACLs, first inventory effective access for the runtime, administrators, SYSTEM and required backup identities. Identify the inherited sandbox ACE and its parent. Plan the narrowest removal or inheritance adjustment for the application-data subtree, preserving required runtime access and source-workspace access. Obtain explicit approval for the exact paths and ACEs. Capture before/after ACLs and verify application access and absence of unintended grants. Do not change ACLs during this handoff.

### Gated staging execution

Run from the repository root on the approved Windows host. Angle-bracket values below are required owner-supplied inputs. Never enter passwords, DPAPI blobs or tokens in command history.

1. Collect read-only host metadata using `Invoke-PG94OA1FollowUp-ReadOnly.ps1`. Review service and ACL findings against the decision register. This collector does not access credentials.
2. Under the exact approved runtime identity with its profile loaded, run `PG94-Test-CredentialStore.ps1 -ExpectedWindowsIdentity <runtime-identity>`. Expect `credential_store_verified` and no privileged credentials in the runtime profile. Separately, under each approved privileged identity, run `PG94-Test-RoleCredentialStore.ps1 -RoleName xaciona_migrator -ExpectedWindowsIdentity <migration-identity>` or `-RoleName postgres -ExpectedWindowsIdentity <admin-identity>`. Expect `role_credential_store_verified`. Transfer sanitized reports only.
3. Under the approved runtime identity, run `PG94-Run-OperationalReadiness.ps1 -PostgreSQLDatabase xaciona_pg42_test -PostgreSQLHost 127.0.0.1 -PostgreSQLPort 5432 -ApplicationProcesses <verified-worker-count> -PostgreSQLServiceName postgresql-x64-18`. Expect `inventory_complete`, 16 true technical checks and matching PG-9.3 linkage. The process count must come from deployment evidence.
4. Confirm the deployed executable, launch arguments, HTTP/HTTPS listener and `/healthz` from the approved staging deployment configuration. Review `run.py` defaults and the actual service/process manager settings. Do not start an instance against an unverified backend. After separate startup authorization, use the isolated staging configuration and synthetic accounts, verify the configured loopback health endpoint returns `status=ok`, and stop only the instance authorized for the check.
5. For TLS, have the authorized operator configure the application with `XACIONA_DB_SSL_MODE=verify-full`, the approved CA via `XACIONA_DB_SSL_ROOT_CERT`, and a hostname matching the certificate SAN. The application and collector disable GSS negotiation for verify-full. Verify the actual deployed worker configuration and a live session with `pg_stat_ssl` reporting TLS. The strict collector probe uses `PG94_DB_SSLMODE=verify-full` and `PG94_TLS_ROOT_CERT`. Verify trust and hostname failure with a separately authorized isolated probe. Certificate installation and server restart require separate change approval.
6. Configure approved alert routes and escalation owners in the local policy. Review a dry-run plan using `pg94_alert_dispatch.py --monitoring-report <report> --policy <policy> --state-file <new-state> --output-report <new-report>`. Dry runs write state and report files. Only after explicit test-receiver approval add `--dispatch` with the approved route environment supplied securely. Record actual warning and critical acknowledgements and escalation evidence. The OA-2 bulk collector can send alerts; do not run it without receiver approval.
7. Run the existing OA-2–OA-6 collectors only after their prerequisites are approved. Complete the local policy and run `PG94-Run-OperationsAcceptance.ps1 -InventoryReport <inventory> -CredentialReport <runtime-report> -MigratorCredentialReport <migration-report> -AdminCredentialReport <admin-report>`. Expect `review_required` until all evidence and approvals are present.

### Operator command handoff

Run the following from the repository root on the designated staging host only after the indicated owner approvals. Each credential command must run separately under its approved identity with its profile loaded. Substitute identity names and the verified worker count locally. These commands have not been run in WP-9.

```powershell
# Read-only host inventory
.\scripts\database\windows\Invoke-PG94OA1FollowUp-ReadOnly.ps1

# In the approved application identity session
$RuntimeIdentity = Read-Host 'Approved application Windows identity'
.\scripts\database\windows\PG94-Test-CredentialStore.ps1 -ExpectedWindowsIdentity $RuntimeIdentity

# In the approved migration identity session
$MigrationIdentity = Read-Host 'Approved migration Windows identity'
.\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1 -RoleName xaciona_migrator -ExpectedWindowsIdentity $MigrationIdentity

# In the approved administration identity session
$AdminIdentity = Read-Host 'Approved administration Windows identity'
.\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1 -RoleName postgres -ExpectedWindowsIdentity $AdminIdentity
```

Expect successful identity and profile isolation checks and sanitized reports in each identity's local XACIONA report directory. Transfer only the reports through the approved evidence channel. The following runs under the approved application identity after confirming the staging target and topology.

```powershell
$Workers = [int](Read-Host 'Verified application worker count')
if ($Workers -lt 1 -or $Workers -gt 128) { throw 'Invalid worker count' }
.\scripts\database\windows\PG94-Run-OperationalReadiness.ps1 `
  -PostgreSQLDatabase xaciona_pg42_test -PostgreSQLHost 127.0.0.1 -PostgreSQLPort 5432 `
  -ApplicationProcesses $Workers -PostgreSQLServiceName postgresql-x64-18
```

Expect an inventory report linked to passed PG-9.3 recovery evidence. Review its checks and effective configuration. A successful inventory does not establish deployed worker telemetry. The consolidated validator can then be run with explicitly selected sanitized reports and an approved policy.

```powershell
$Inventory = Read-Host 'Inventory JSON path'
$Runtime = Read-Host 'Runtime verifier JSON path'
$Migration = Read-Host 'Migration verifier JSON path'
$Admin = Read-Host 'Administration verifier JSON path'
$Policy = Read-Host 'Approved policy JSON path'
foreach ($Path in @($Inventory, $Runtime, $Migration, $Admin, $Policy)) {
  if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw 'Required evidence file missing' }
}
.\scripts\database\windows\PG94-Run-OperationsAcceptance.ps1 `
  -InventoryReport $Inventory -CredentialReport $Runtime `
  -MigratorCredentialReport $Migration -AdminCredentialReport $Admin -PolicyPath $Policy
```

Expect `review_required` while evidence or approvals are missing. The validator cannot grant owner approval. The live OA-2–OA-5 bulk runner requires separate authorization for its alert delivery and bounded database checks.

### Health and TLS verification gates

`run.py` defaults to HTTP on port 8000 and binds to all interfaces. With `--https` its default is 8484 and it can generate certificate files in the data directory. The collector's default URL is therefore only a guess. Confirm the deployed executable, launch arguments, process manager and effective database configuration with the runtime owner before probing. The current deployed worker count and listener remain unknown.

For an explicitly approved isolated startup, first verify the process environment points only to the designated staging database and a separate application-data directory. Confirm synthetic accounts and safe startup side effects. Use loopback binding and an owner-approved unused port. Supply existing approved HTTPS certificate and key paths if HTTPS is required. Do not use the launcher's certificate-generation option. Stop only the process started for the check. After startup, use the configured URL and normal certificate validation.

```powershell
$HealthUri = [uri](Read-Host 'Approved staging health URI')
if (-not $HealthUri.IsLoopback -or $HealthUri.AbsolutePath -ne '/healthz') {
  throw 'Expected a loopback /healthz URI'
}
Invoke-RestMethod -Uri $HealthUri -Method Get -TimeoutSec 10
Get-NetTCPConnection -State Listen -LocalPort $HealthUri.Port |
  Select-Object LocalAddress, LocalPort, OwningProcess
```

Expect `status=ok` and the approved process ID. Health alone does not establish database TLS. Review the deployed worker's effective `verify-full` and CA configuration, then verify the application's live connection reports TLS and the server hostname matches the trusted certificate. A separate strict collector connection cannot prove the worker configuration.

### Eight owner drill records

The following policy drills require an approved facilitator, timestamp, evidence reference and non-destructive attestation. The OA-5 technical probes provide supporting evidence and do not replace these records.

| Drill | Procedure and expected evidence | Current status and cleanup |
|---|---|---|
| Alert route | Approved receiver receives both severities and acknowledges; record escalation owner. | BLOCKED; no delivery sent. |
| Connection overcommit | Run the offline budget calculator with excessive synthetic inputs; expect negative headroom. | Local simulation PASS; facilitator approval pending. No connections created. |
| Pool exhaustion | Tabletop waiting/timeout symptoms and escalation using the reviewed runbook. | BLOCKED; record reviewer and actions. No live exhaustion. |
| Startup/shutdown | Tabletop drain, health, identity and rollback gates. | BLOCKED; no service control. |
| Credential recovery | Tabletop DPAPI identity mismatch and approved recovery ownership. | BLOCKED; no credential access or rotation. |
| TLS expiry | Review certificate expiry, trust and hostname failure evidence in isolation. | BLOCKED; no certificate changes. |
| Backup/restore review | Review linked PG-9.3 restore/restart and cleanup evidence. | Historical linkage PASS; owner review pending. No new restore. |
| Audit/durable-file integrity | Review verification evidence, cadence, owner and mismatch escalation. | BLOCKED; record approved review. No file deletion. |

### OA-5 technical drill execution matrix

Use the existing OA-5 collector only after the staging identity, target and individual prerequisites are approved. The tabletop records above are separate policy evidence.

| Drill | Preconditions and expected result | Evidence and cleanup | Status |
|---|---|---|---|
| DR-01 | Approved app identity; read-only staging identity and liveness succeed. | OA-2 database check; close connection. | Historical pass |
| DR-02 | Local controlled peer closure is detected. | OA-5 peer probe; close both sockets. | Local pass |
| DR-03 | Approved worker budget and bounded concurrency; read-only requests finish within limits. | OA-4 timings and budget; release connections. | Historical pass |
| DR-04 | Approved test receiver; warning and critical deliveries acknowledged. | OA-2 sanitized acknowledgements; no further sends. | Blocked |
| DR-05 | Approved CA and hostname; live TLS and verification checks pass. | OA-3 negotiated transport and trust evidence; close connection. | Blocked |
| DR-06 | Approved current backup path; read-only artifact verification succeeds. | OA-3/5 artifact evidence; leave backups unchanged. | Blocked |
| DR-07 | Approved thresholds and volume identities; boundary detection works. | OA-5 volume and boundary evidence; no disk filling. | Historical pass |
| DR-08 | Approved staging identity; controlled failure followed by a fresh read-only database connection succeeds. | OA-5 recovery evidence; close probe and connection. | Historical pass; local EOF only is insufficient |

### OA-6 acceptance checklist

- [ ] Fresh OA-1 inventory, exact service/ACL decision and verified effective access.
- [ ] OA-2 deployed health, approved thresholds, real warning/critical acknowledgements and escalation.
- [ ] OA-3 actual TLS and retention, legal-hold, scheduler and integrity evidence.
- [ ] OA-4 verified worker budget and bounded staging results.
- [ ] OA-5 current reports linked by hash, all eight technical drills and owner drill records reviewed.
- [ ] Separate runtime, migration and administration credential verifier reports and approved ownership records.
- [ ] Consolidated validator passes; authorized owner records final approval. No production cutover is implied.

WP-7 remains blocked on the authorized offline snapshot, paired storage, original-key access, fresh disposable PostgreSQL 18 target, verified TLS and protected recovery destination. PG-9.5 and PG-9.6 remain gated.

## Purpose and boundaries

PG-9.4.1 collects a read-only technical snapshot. PG-9.4.2 through PG-9.4.6 turn that snapshot into an operator-owned operating model. The new `scripts/database/pg94_operations.py` program validates operator policy and evidence offline. It does not connect to PostgreSQL, send notifications, rotate credentials, decrypt DPAPI material, modify TLS settings, control Windows services, perform backups/restores, or change application data.

The validator deliberately returns `review_required` while owners, approvals, delivery tests, retention choices, service topology, runbook reviews, or drill evidence are missing. The policy template contains example threshold values, not approved organization policy. No owner, recipient, legal retention period, or incident escalation authority is fabricated.

## Delivered files

- `scripts/database/pg94_operations.py` — offline policy/evidence validator and consolidated report generator.
- `scripts/database/PG94-Operations-Policy.template.json` — editable policy template with safe starter thresholds and pending approval fields.
- `scripts/database/windows/PG94-Run-OperationsAcceptance.ps1` and `.cmd` — Windows launcher; creates a local policy copy on first use and validates a selected inventory plus all three role-identity reports.
- `scripts/database/windows/PG94-Test-RoleCredentialStore.ps1` — read-only verifier for the migration and PostgreSQL-administration CurrentUser DPAPI profiles.
- `scripts/database/pg94_alert_dispatch.py` — separate explicit HTTPS notification dispatcher with acknowledgement/escalation state.
- `scripts/database/pg94_dashboard.py` — self-contained static HTML snapshot/dashboard renderer.
- `tests/database/test_pg94_operations.py` — policy, threshold, three-identity credential isolation, TLS, retention, capacity, runbook, drill, CLI, report-sanitization and acceptance tests.
- `tests/database/test_pg94_alert_dispatch.py` and `tests/database/test_pg94_dashboard.py` — dispatch/state/HTTPS and static-dashboard security tests.
- `tests/database/test_pg94_operational_readiness.py` — includes a regression test for BOM-prefixed PG-9.3 recovery and restart reports.
- `docs/PG-9.4-ALERT-AND-INCIDENT-RUNBOOKS.md` — alerting model and incident runbooks.
- `docs/PG-9.4-CREDENTIAL-TLS-RETENTION.md` — credential, TLS, certificate and retention controls.
- `docs/PG-9.4-DRILL-PLAN.md` — non-destructive drill plan and evidence contract.

## PG-9.4.2 — Monitoring, thresholds and alert routing

The template proposes starting thresholds for free disk space, pool utilization/waiting, idle-in-transaction connections, long transactions and queries, lock waits, deadlocks since the last statistics reset, and connection headroom. For low-is-bad values, warning must be above critical; for high-is-bad values, warning must be below critical. The starter values are examples and are not approved operational thresholds.

Operators must approve or change these thresholds, identify the actual live application telemetry source, attach evidence that the deployed runtime is being observed, define at least one enabled warning route and one enabled critical route, specify two or more strictly ordered escalation levels, and record a real delivery test. The PG-9.4.1 inventory uses a separate read-only probe process: its pool/application metrics describe that probe's backend instance, not the deployed application's in-memory worker metrics. The report evaluates the PG-9.4.1 snapshot and validates a separate live-telemetry evidence reference; it does not ingest that external telemetry or deliver alerts. The separate `pg94_alert_dispatch.py` consumes the standalone monitoring report and can send explicitly approved HTTPS webhooks when invoked with `--dispatch`; without that flag it performs a dry-run plan and makes no network request. It uses process environment values for the webhook endpoints, does not follow redirects, and writes no endpoint/token values into reports or its state file. The `pg94_dashboard.py` tool produces a static HTML snapshot, not a continuously refreshing or authenticated web service. The consolidated `pg94_operations.py` command remains offline and requires the operator's real alert-delivery evidence in the policy. `deadlocks_since_stats_reset` and the probe's failure counters are cumulative since their respective process/statistics reset, not rates; production monitoring should collect deltas over a defined interval before using rate-based alerting.

## PG-9.4.3 — Credentials and service identities

The inventory confirmed that the Windows CurrentUser DPAPI credential could be decrypted by the inventory wrapper. This does not by itself prove that the deployed XACIONA application service runs under that same Windows identity. The operator must document the real application runtime identity and prove it can resolve the protected credential in its own runtime context.

The policy requires a credential owner, rotation interval and due date, recovery owner and steps, runtime identity match evidence, a no-secret runtime verification record, a recovery drill, and three linked verifier reports. Run `PG94-Test-CredentialStore.ps1` under the application runtime identity, then run `PG94-Test-RoleCredentialStore.ps1` once under the designated migration identity with `-RoleName xaciona_migrator` and once under the database-administration identity with `-RoleName postgres`. The consolidated validator checks each report's role, expected identity, restricted directory/file ACL, CurrentUser DPAPI decryption, absence of other role credential files in that profile, and no-change safety attestations. It also compares the three actual identities to `runtime_identity`, `migration_identity`, and `admin_identity` in the policy and rejects duplicates. The phase does not rotate credentials or write protected credential blobs. Credential files, DPAPI blobs, passwords, private keys and connection strings must never be placed in the policy or reports.

## PG-9.4.4 — TLS, certificates, retention and integrity

The policy requires a remote TLS minimum of TLS 1.2 or TLS 1.3, certificate-chain validation, hostname validation, expired-certificate rejection, an identified renewal owner and an expiry alert window. The current inventory observed no TLS on the loopback staging connection. This is recorded as a staging observation, not a remote deployment acceptance.

Where remote deployment is not enabled, the policy may record a justified `not_applicable` certificate check for loopback-only staging. That does not claim that a remote endpoint or certificate has been tested. When remote deployment is enabled, live evidence must include protocol, chain/hostname/expiry checks and remaining certificate lifetime.

Audit, security-event, durable-file and backup retention periods must be selected by the responsible business/security/legal owners. The template does not invent retention obligations. It also requires a legal-hold/deletion-exception process, an integrity review owner, and recurring audit-chain and durable-file manifest review intervals.

## PG-9.4.5 — Worker-aware capacity and service runbooks

The policy requires a timestamped evidence record for the actual deployed worker topology. The PG-9.4.1 `ApplicationProcesses` parameter is an operator input to the inventory calculation, not independent process discovery. The pool/application metrics in that inventory are also probe-local; they do not substitute for the live runtime telemetry evidence required by PG-9.4.2.

The connection budget is recalculated as:

`worker_process_count × pool_max_per_process + other_cluster_consumers_reserve + maintenance_connection_reserve`

That projection must remain below `max_connections` after PostgreSQL reserved slots and retain the operator-selected minimum headroom. The actual worker topology must be confirmed; the PG-9.4.1 `ApplicationProcesses=1` input is an assumption, not independent proof of deployed worker count. The configured per-process pool maximum must match the PG-9.4.1 inventory.

Reviewed runbooks are required for service startup, service shutdown, pool exhaustion, database unavailability and credential unavailability. Each runbook must have an owner, at least three actionable steps, a review attestation and an evidence reference. Runbook steps must distinguish read-only diagnosis from operator-authorized changes.

## PG-9.4.6 — Drills and consolidated acceptance

The policy requires evidence for eight non-destructive drills: alert-route test, connection-budget overcommit simulation, pool-exhaustion tabletop, service startup/shutdown tabletop, credential-recovery tabletop, TLS/certificate-expiry tabletop, backup/restore recovery review and audit/durable-file integrity review. Each drill needs a facilitator, timezone-aware completion time, evidence reference and `non_destructive=true` attestation.

PG-9.4.6 also requires all earlier PG-9.4 subphases to pass and a separate final acceptance owner/timestamp. A successful report means the evidence bundle is complete against the operator-approved policy. It does not authorize PG-10 or imply remote TLS, high availability, replication, point-in-time recovery or full PG-11 backup operations.

## Windows execution

Use [`PG-9.4-HOST-EXECUTION-CHECKLIST.md`](PG-9.4-HOST-EXECUTION-CHECKLIST.md) for the complete operator sequence, policy-field checklist, evidence requirements and safety boundaries. The commands below are a short entry point; the checklist is the authoritative host-side procedure.

The PG-9.4.1 inventory and application credential verifier reports are stored under the application identity's `%LOCALAPPDATA%\XACIONA\PG9-Reports`. The migration and DBA role verifiers write under their respective Windows profiles. Transfer only their sanitized JSON reports to a restricted evidence directory accessible to the acceptance runner. Run all three verifier commands under their actual designated identities and provide the approved expected identity to each command. With the project virtual environment active, run the inventory and verifiers first, then:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force

& ".\scripts\database\windows\PG94-Run-OperationsAcceptance.ps1" `
    -InventoryReport "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG94-operational-readiness-<run-id>.json" `
    -CredentialReport "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG943-credential-store-<run-id>.json" `
    -MigratorCredentialReport "<restricted-evidence-path>\PG943-xaciona_migrator-report.json" `
    -AdminCredentialReport "<restricted-evidence-path>\PG943-postgres-report.json"
```

On first execution, the runner copies the policy template to:

`%LOCALAPPDATA%\XACIONA\PG9-Operations\PG94-Operations-Policy.json`

Edit that local copy; do not place it or generated evidence reports in Git. On later runs, the validator writes `PG94-acceptance-*.json` to `%LOCALAPPDATA%\XACIONA\PG9-Reports`.

The Python entry point can also be run directly. It requires the application report and both privileged-role reports; the latter must contain only sanitized verifier metadata:

```powershell
python .\scripts\database\pg94_operations.py `
    --policy "$env:LOCALAPPDATA\XACIONA\PG9-Operations\PG94-Operations-Policy.json" `
    --inventory-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG94-operational-readiness-<run-id>.json" `
    --credential-report "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG943-credential-store-<run-id>.json" `
    --migrator-credential-report "<restricted-evidence-path>\PG943-xaciona_migrator-report.json" `
    --admin-credential-report "<restricted-evidence-path>\PG943-postgres-report.json" `
    --output "$env:LOCALAPPDATA\XACIONA\PG9-Reports\PG94-acceptance-manual.json"
```

Exit code `0` means all six subphases passed; exit code `1` means the evidence was read and a `review_required` report was written; exit code `2` means input or file validation failed.

## Current PG-9.4.1 baseline

The operator-provided inventory on 28 December 2026 completed with all 16 technical checks true and `status=inventory_complete`. The linked PG-9.3 recovery evidence passed. Observed facts include PostgreSQL 18.7, `xaciona_app`, service Running/Automatic under the `NetworkService` account class, 100 maximum connections, pool maximum 10, one process assumed, zero observed non-application connections, 87 reported connection headroom, no ungranted locks, and 54.78% free space on the measured volume. The three storage labels resolve to the same underlying volume in that snapshot.

The same inventory observed `ssl_configured=false` and `connection_uses_tls=false`; its scope is loopback staging. These facts must not be reinterpreted as remote TLS readiness. PG-9.4.1 is inventory-complete; PG-9.4 overall remains open until all policy and operator evidence is approved.

## WP-12 dedicated service decision

The owner selected option B for preparation only. The current `postgresql-x64-18` service is running automatically as NetworkService, uses the PostgreSQL 18 data directory, depends on RPCSS, and reports no dependent Windows services. `XacionaPostgreSQL18` and the local `xaciona_pgsvc18` account were absent during the read-only check. The data DACL is protected and grants NetworkService access. Application consumers may exist despite the absence of Windows service dependencies.

The proposed change requires a separately approved maintenance window and confirmation of every consumer of this cluster. Preserve the current service configuration, data and certificate ACLs, backup/recovery evidence and rollback credentials in the approved protected mechanism. Provision the dedicated account and service-logon right through the authorized operator, grant only required data/WAL, log and TLS-key access, and validate the account's access before stopping the existing service. Register the dedicated service against the same verified data directory and port only after the old instance is stopped. Never run two servers against the same data directory. Verify service identity, startup, hostname-verified application TLS, role separation and health before retiring the old registration. On failure, stop the new instance, restore the recorded ACLs and old service configuration, then verify the original service and clients. No service, account or ACL changes have been approved or made.

Fresh staging verification remains deferred until the owner supplies the approved runtime, migration and administration identities, target, worker topology and local policy references. Alert delivery, retention/legal-hold decisions, drill facilitation and OA-6 sign-off also require separate approvals. The current application data directory still inherits CodexSandboxUsers read access. Review the exact inherited ACEs and required runtime/backup identities before approving a narrowly scoped remediation.

## Latest read-only host review

The 31 December 2026 OA-1 follow-up on the designated Windows host confirmed that
`postgresql-x64-18` was running as NetworkService and that the proposed
dedicated service was absent. The application data directory, `files` and
`uploads_tmp` had inherited CodexSandboxUsers read/execute entries. These
entries alone do not establish effective access for a particular user.

The timestamped local OA-1 follow-up report has SHA-256
`36F2903CBDD8DC427BD170AC4422FDF05029AE4B9239F83D1DBEB75017641D0E`.
It is partial host metadata, not a complete OA-1 acceptance report. The local
policy remains unapproved and does not establish the application, migration
or administrator identities or the worker topology. No service, ACL,
credential or database changes were made.

The offline OA-6 validator returned INCOMPLETE with operator sign-off pending.
The new local report has SHA-256
`4D38EB51B4D457E6424BAD0FABA79B6EFBDC2E5CE2E463F99B113C5D3E992F09`.
The historical OA-5 report recorded passes for DR-01, DR-02, DR-03, DR-07 and
DR-08. DR-04 (alert delivery), DR-05 (TLS) and DR-06 (backup integrity) were
blocked. Its SHA-256 is
`D6624E50A54041F0512A65D79A2E4408A3C572FE9BE228D43F56079B0643E4A9`.
The complete, fresh OA-2 through OA-5 evidence chain remains unaccepted.
Actual alert delivery, approved policy values, identity verification and
operator sign-off are still required. Keep reports and approved policy
material in the restricted local evidence location.

## Missing evidence register

Authorization references are being verified by the authorized Admin/Developer.
No named approver, role authority or scoped approval has been verified.
The local policy is
`%LOCALAPPDATA%\XACIONA\PG9-Operations\PG94-Operations-Policy.json`.
It remains unapproved. The paths below identify existing tool inputs or
report locations. Suggested file names are destinations for owner-supplied
records, not evidence that those records exist.

| Blocked work | Required evidence or decision | Expected local location |
|---|---|---|
| All privileged staging checks | Named approver, verified authority, scope, target and approval timestamp | Owner-controlled approval record referenced by the local operations policy. Suggested protected location `%LOCALAPPDATA%\XACIONA\PG9-Operations\PG94-Approval-Authority.json`. |
| OA-1 / service and ACL decisions | Approved service identity or documented exception, consumer impact, runtime/backup identities and ACL remediation approval if needed | Local policy and, for approved exceptions, the file identified by `PG94_OA1_EXCEPTION_FILE`. No exception file is assumed approved. |
| OA-1 / target binding | Approved staging target, cluster system identifier and evidence age | Owner-controlled policy plus `PG94_DB_SYSTEM_IDENTIFIER` and `PG94_EVIDENCE_MAX_AGE_SECONDS` in the authorized operator session. |
| OA-2 / monitoring | Approved warning and critical thresholds, receivers, escalation ownership, telemetry and delivery acknowledgement | Local policy `pg94_2`; approved webhook environment references in `docs/templates/PG-9.4.2-monitoring-policy.template.json`. Sanitized evidence under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA2`. |
| OA-3 / credentials | Separate runtime, migrator and administrator identities, credential owner and recovery approval; verifier results from each intended profile | Local policy `pg94_3`; sanitized verifier reports under each identity's `%LOCALAPPDATA%\XACIONA\PG9-Reports` and the restricted acceptance evidence directory. |
| OA-3 / TLS, retention and integrity | Approved TLS scope and renewal owner, retention values, legal-hold procedure and integrity review intervals/results | Local policy `pg94_4`; approved retention file identified by `PG94_RETENTION_POLICY_FILE`; sanitized results under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA3`. |
| OA-4 / topology and runbooks | Confirmed deployed worker count, pool budget, reviewed runbook owners and evidence | Local policy `pg94_5` and referenced topology/runbook evidence; sanitized report under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA4`. |
| OA-5 / drills | Fresh approved staging drill evidence, including delivery, TLS and backup integrity, with recovery results | `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA5` linked to current OA-2 through OA-4 hashes. |
| OA-6 / acceptance | Named operator sign-off on the reviewed evidence digest | `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA6` after all prerequisite reports pass. |

Keep credentials, webhook values and private keys out of the register and Git.
The approved operator supplies the health URL and CA path through
`PG94_APP_HEALTH_URL` and `PG94_TLS_ROOT_CERT`. The alert receiver and token
use `PG94_ALERT_WEBHOOK_URL` and `PG94_ALERT_WEBHOOK_TOKEN` through the approved
secret mechanism, with the receiver approval reference and digest supplied
separately. These values are not present in this register. The app and
privileged-role verifier entry points are
`scripts/database/windows/PG94-Test-CredentialStore.ps1` and
`scripts/database/windows/PG94-Test-RoleCredentialStore.ps1`.

| Additional gate | Required evidence | Expected local location |
|---|---|---|
| PG-9.5 | Owner-approved workload scope, minimum duration, target/application identity binding and operational acceptance of the historical results | Owner-controlled acceptance record. Suggested `%LOCALAPPDATA%\XACIONA\PG9-Operations\PG95-Operational-Acceptance.json`; reference it in the PG-9.6 manifest. |
| PG-9.6 | Actual manifest with accepted PG-9.1 through PG-9.5 and OA-6 evidence, hashes, scope, target and approval references | Owner-supplied path passed to `pg96_acceptance.py --manifest`. Suggested `%LOCALAPPDATA%\XACIONA\PG9-Operations\PG96-Evidence.json`; the repository example is unapproved. |
| PG-12 | Supported installation inventory, approved cutover and recovery/rollback evidence, and separate retirement approval | Owner-controlled release and recovery records. Suggested `%LOCALAPPDATA%\XACIONA\PG9-Operations\PG12-Retirement-Approval.json`. No retirement is authorized. |

## Update: 2 January 2027 - data folder access

Removed `CodexSandboxUsers` read access from the project `data` folder and
disabled inheritance on it. Verified with `icacls`. The environment is a
sandbox with sample data only. This does not approve or close PG-9.4.
