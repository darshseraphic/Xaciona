# PG-9.4 – BLOCKED: Windows Host Execution Checklist

**Status** **BLOCKED** for final acceptance. Use this checklist only with
approved identities and policies. The [acceptance register](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md)
records the remaining evidence requirements.

**Purpose:** Complete the host-side evidence and operator approvals for PG-9.4.1–PG-9.4.6 on the isolated local PostgreSQL staging target.

**Safety boundary:** This checklist does not authorize PG-10 or production cutover. Keep SQLite as the production source of truth. Do not run these staging procedures against a production database. The inventory and acceptance tools are designed to be read-only; the drills listed here are tabletop or simulation exercises and must not intentionally exhaust live pools, stop services, rotate credentials, change TLS, or write application data.

## 1. Preflight

- [ ] Use the intended Windows staging host and the actual Windows identity/profile used by the XACIONA application runtime.
- [ ] Confirm the application is still configured for its current production SQLite source; do not change production configuration for this phase.
- [ ] Confirm the dedicated staging database is `xaciona_pg42_test` and the PostgreSQL endpoint is loopback (`127.0.0.1`, `localhost`, or `::1`).
- [ ] Confirm the PostgreSQL Windows service is already running. The inventory runner accepts the XACIONA-managed `XacionaPostgreSQLNN` naming convention and the standard Windows installer `postgresql-x64-NN` naming convention. Pass the exact service name reported by `Get-CimInstance Win32_Service`; the runner additionally verifies that the service command line identifies `pg_ctl.exe` or `postgres.exe`.
- [ ] Confirm a successful PG-9.3 recovery report for `xaciona_pg42_test` is available under `%LOCALAPPDATA%\XACIONA\PG9-Reports`.
- [ ] Confirm the project virtual environment exists at `.venv\Scripts\python.exe` and the PG-9.4 scripts/tests are present.
- [ ] Identify the actual application worker/process count from deployment or service-manager configuration. Do not assume the default value of one unless verified.

Run the following from the project root in an elevated or otherwise appropriately authorized PowerShell session only where required by local policy. Do not change service state:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
& ".\.venv\Scripts\python.exe" -m pytest -q `
  tests\database\test_pg94_operational_readiness.py `
  tests\database\test_pg94_monitoring.py `
  tests\database\test_pg94_operations.py `
  tests\database\test_pg943_credential_verifier_contract.py
```

Record the actual output. A passing unit suite is supporting evidence, not host acceptance.

## 2. PG-9.4.1 — read-only PostgreSQL operational inventory

Run under the intended application runtime Windows identity, with its user profile loaded. The account must be able to resolve its `xaciona_app` CurrentUser DPAPI credential.

```powershell
& ".\scripts\database\windows\PG94-Run-OperationalReadiness.ps1" `
  -PostgreSQLDatabase "xaciona_pg42_test" `
  -PostgreSQLHost "127.0.0.1" `
  -PostgreSQLPort 5432 `
  -ApplicationProcesses <verified-worker-process-count> `
  -PostgreSQLServiceName "postgresql-x64-18"
```

Replace the worker count with the verified application process count. The script reads the latest PG-9.3 report, checks that the PostgreSQL service is already running, and writes a timestamped `PG94-operational-readiness-*.json` report under `%LOCALAPPDATA%\XACIONA\PG9-Reports`.

- [ ] Confirm `status=inventory_complete`.
- [ ] Confirm all 16 required technical checks are `true`.
- [ ] Confirm the target is `xaciona_pg42_test`, `host_class=loopback`, and role `xaciona_app`.
- [ ] Resolve any warning/critical metrics and rerun the inventory after corrective action; do not raise thresholds merely to make a finding disappear.
- [ ] Record the exact inventory report path for the consolidated runner.

## 3. PG-9.4.3 — application identity and DPAPI credential verification

Run this under the exact same Windows identity and loaded profile used by the application runtime. Use the approved runtime identity string from the deployment identity register.

```powershell
& ".\scripts\database\windows\PG94-Test-CredentialStore.ps1" `
  -ExpectedWindowsIdentity "DOMAIN\approved-app-identity"
```

The expected successful status is `credential_store_verified`. The runtime profile must contain the `xaciona_app` credential only. `xaciona_migrator` and `postgres` credential files must not be present in the application runtime profile; those credentials belong to separately controlled migration/administrator identities.

- [ ] Verify `expected_windows_identity_matches=true`.
- [ ] Verify the secrets directory and credential-file ACL checks pass.
- [ ] Verify DPAPI decryption of the `xaciona_app` credential passes.
- [ ] Verify privileged credentials are absent from this runtime profile.
- [ ] Verify the report safety fields state that no credentials were created, rotated, revoked, changed, or disclosed.
- [ ] Record the exact `PG943-credential-store-*.json` report path.

### Verify migration and database-administration identities separately

Run the new read-only role verifier under the exact identity which owns each role-specific DPAPI credential. Do not run these commands under the application identity:

```powershell
# Run as the approved migration identity.
& ".\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1" `
  -RoleName "xaciona_migrator" `
  -ExpectedWindowsIdentity "DOMAIN\approved-migration-identity"

# Run separately as the approved DBA identity.
& ".\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1" `
  -RoleName "postgres" `
  -ExpectedWindowsIdentity "DOMAIN\approved-dba-identity"
```

- [ ] Confirm each run returns `role_credential_store_verified`.
- [ ] Confirm the target credential exists, is a regular file, has the restricted ACL, and decrypts under CurrentUser DPAPI.
- [ ] Confirm the other two PostgreSQL role credential files are absent from that identity's Secrets profile.
- [ ] Transfer only the two sanitized JSON reports into the restricted evidence directory used by the acceptance runner. Do not copy DPAPI credential files.
- [ ] Confirm the three observed Windows identities are distinct and match the approved register.

Do not paste secrets, DPAPI blobs, database connection strings, or private keys into the policy, evidence files, reports, tickets, or source control.

## 4. Create the local operator policy

The consolidated runner requires the PG-9.4.1 inventory, the application credential verifier report, and separate migration and DBA credential verifier reports. The privileged reports must be created under their respective Windows identities, then transferred as sanitized JSON evidence. If the local policy file does not yet exist, the first run copies the template and exits without acceptance:

```powershell
& ".\scripts\database\windows\PG94-Run-OperationsAcceptance.ps1" `
  -InventoryReport "<full-path-to-PG94-operational-readiness-report>" `
  -CredentialReport "<full-path-to-PG943-application-credential-report>" `
  -MigratorCredentialReport "<restricted-evidence-path-to-migrator-report>" `
  -AdminCredentialReport "<restricted-evidence-path-to-postgres-report>"
```

The local policy is created at:

`%LOCALAPPDATA%\XACIONA\PG9-Operations\PG94-Operations-Policy.json`

Edit that local copy only. Do not edit the committed template to insert machine-specific owners, identities, alert routes, dates, or evidence. Keep the completed policy and evidence out of Git.

## 5. Complete PG-9.4.2 — thresholds, telemetry and alerting

- [ ] Assign an accountable owner and record an explicit approval timestamp in timezone-aware ISO-8601 format.
- [ ] Review every threshold against the service's actual SLOs, capacity and observed workload. The committed values are examples, not approved defaults.
- [ ] For metrics where higher is worse, set warning below critical. For metrics where lower is worse, set warning above critical.
- [ ] Identify the actual deployed application's live telemetry source. The pool and query metrics in the PG-9.4.1 inventory belong to the one-off read-only probe process; they are not the live application workers' in-memory metrics.
- [ ] Attach a timestamped evidence record proving the deployed runtime telemetry source is active and covers the required workers/instances.
- [ ] Configure at least one enabled warning route and one enabled critical route. Use an approved recipient/group reference and a supported channel (`email`, `pager`, `teams`, `ticket`, or `log`); do not put webhook URLs or tokens in the policy.
- [ ] Set at least two escalation levels with strictly increasing `after_minutes` values and approved owner references.
- [ ] Perform and record an actual alert-delivery test. The consolidated validator does not dispatch messages. The separate `pg94_alert_dispatch.py` command supports HTTPS webhooks only when `--dispatch` is explicitly supplied; first review the dry-run report and verify the approved endpoint/secret configuration.
- [ ] Generate a static HTML dashboard snapshot with `pg94_dashboard.py` if required; it is not a live or authenticated dashboard service.
- [ ] Rerun PG-9.4.1 after any capacity/health correction and confirm no observed metric crosses its approved warning/critical threshold.

Evidence records use `status: "passed"`, a timezone-aware `performed_at_utc`, and an `evidence_ref` pointing to a retained local evidence artifact.

## 6. Complete PG-9.4.3 — credential operations ownership

- [ ] Assign credential owner, recovery owner and all three approved Windows identities: runtime, migration and DBA.
- [ ] Record the approved rotation interval, last-rotation timestamp and next-due timestamp. The next due date must match the interval and must not already be overdue.
- [ ] Confirm `dpapi_identity_matches_runtime=true` and attach the application credential verifier evidence.
- [ ] Attach successful migration and DBA verifier reports and confirm all three actual Windows identities are distinct and match the policy identity register.
- [ ] Document at least three recovery steps and record a tabletop/recovery drill.
- [ ] Keep migration and PostgreSQL administrator credentials outside the application runtime profile.
- [ ] Do not rotate a password as part of this acceptance phase; the verifier is read-only and the repository does not provide an atomic rotation workflow.

## 7. Complete PG-9.4.4 — TLS, retention and integrity

- [ ] Assign an owner and approve the subphase.
- [ ] Confirm the actual staging scope. For the existing loopback-only staging target, keep remote deployment disabled and retain the template's exact `not_applicable` justification for certificate evidence. This does not claim remote TLS has been tested.
- [ ] If the deployment is actually remote, set `remote_deployment_enabled=true` and attach real negotiated-protocol, certificate-chain, hostname, expiry and remaining-lifetime evidence. Do not infer these values from loopback staging.
- [ ] Obtain business/security/legal-owner decisions for audit-event, security-event, durable-file and backup retention periods. Do not copy example periods without approval.
- [ ] Document legal-hold/deletion-exception procedure and attach review evidence.
- [ ] Assign an integrity-review owner and audit-chain/durable-file-manifest review intervals.
- [ ] Perform and attach a review of the audit-chain integrity procedure and durable-file manifest integrity procedure.

## 8. Complete PG-9.4.5 — worker-aware capacity and runbooks

- [ ] Confirm the actual worker/process topology from deployment/service-manager evidence and record a timestamped evidence reference.
- [ ] Set `worker_process_count` to the real count and `worker_topology_confirmed=true` only after review.
- [ ] Set `pool_max_per_process` equal to the maximum pool size observed in the PG-9.4.1 inventory.
- [ ] Set `other_cluster_consumers_reserve` at or above the observed non-application connection count.
- [ ] Set a justified maintenance reserve and minimum connection headroom.
- [ ] Review the projected connection budget: `workers × pool_max_per_process + other_cluster_consumers_reserve + maintenance_connection_reserve`. It must fit below server `max_connections` after reserved slots and retain the approved minimum headroom.
- [ ] Review and assign owners for all five runbooks: service startup, service shutdown, pool exhaustion, database unavailable and credential unavailable.
- [ ] Ensure each runbook has at least three actionable steps, a review attestation and an evidence reference. Separate read-only diagnosis from separately authorized changes.

## 9. Complete PG-9.4.6 — non-destructive drills and final approval

Complete all eight required tabletop/simulation drills. Do not intentionally create an outage or exhaust a live connection pool:

1. [ ] Alert-route delivery test.
2. [ ] Connection-budget overcommit simulation using arithmetic/synthetic values only.
3. [ ] Pool-exhaustion tabletop.
4. [ ] Service startup/shutdown tabletop; do not stop or restart the service.
5. [ ] Credential-recovery tabletop; do not rotate or reset credentials.
6. [ ] TLS/certificate-expiry tabletop; do not modify live certificates.
7. [ ] Backup/restore recovery review using the accepted PG-9.3 evidence; do not overwrite the source database.
8. [ ] Audit-chain and durable-file integrity review.

For each drill, record `status: "passed"`, a timezone-aware completion timestamp, facilitator, evidence reference, and `non_destructive: true`. Then obtain the separate PG-9.4.6 owner approval and final consolidated acceptance owner/timestamp. Do not self-approve unless the operator is the formally designated approver.

## 10. Run consolidated PG-9.4 acceptance

After all operator fields and evidence references are complete, run:

```powershell
& ".\scripts\database\windows\PG94-Run-OperationsAcceptance.ps1" `
  -InventoryReport "<full-path-to-PG94-operational-readiness-report>" `
  -CredentialReport "<full-path-to-PG943-application-credential-report>" `
  -MigratorCredentialReport "<restricted-evidence-path-to-migrator-report>" `
  -AdminCredentialReport "<restricted-evidence-path-to-postgres-report>"
```

A missing policy file is initialized from the committed template on first use. Once it exists, the runner writes a timestamped `PG94-acceptance-*.json` report under `%LOCALAPPDATA%\XACIONA\PG9-Reports`.

- [ ] Confirm `status=accepted`, `subphases_passed=6`, and `open_issues=0`.
- [ ] Review every subphase result and report issue list; do not treat a generated report alone as approval.
- [ ] Retain the policy, linked reports and referenced evidence in the approved restricted operations evidence store.
- [ ] Update the migration roadmap only after the designated owner has reviewed and signed the final acceptance report.

**A successful PG-9.4 report closes operational readiness only. PG-9.5 load/soak testing, PG-9.6 consolidated PG-9 acceptance and PG-10 production cutover are separate gates. No step in this checklist authorizes production cutover.**
