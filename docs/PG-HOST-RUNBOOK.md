# PostgreSQL gate host runbook

**Status — BLOCKED pending owner decisions.** This is an ordered checklist for
authorized operators on the designated Windows staging host. No command below
authorizes a production operation. Use the [decision worksheet](PG-OWNER-DECISIONS.md)
and [PG-9.4 checklist](PG-9.4-HOST-EXECUTION-CHECKLIST.md) first.
Keep reports in protected local storage and out of Git. Do not put credentials
in commands or transcripts. Never target production.

## 1. Inventory and identities

Confirm the host, staging target, approved runtime identity, service and worker
count before running the following. Use the approved identity with its profile
loaded. Variables in commands are owner-supplied non-secret values.

| Step | Command | Expected result and evidence | On failure |
|---|---|---|---|
| Read-only host metadata | `& .\scripts\database\windows\Invoke-PG94OA1FollowUp-ReadOnly.ps1` | Host/ACL report under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA1` | Record missing access; obtain scoped review |
| Runtime inventory | `& .\scripts\database\windows\PG94-Run-OperationalReadiness.ps1 -PostgreSQLDatabase $ApprovedStagingDatabase -PostgreSQLHost 127.0.0.1 -PostgreSQLPort $ApprovedPort -ApplicationProcesses $VerifiedWorkerCount -PostgreSQLServiceName $ApprovedService` | `inventory_complete` and all 16 checks true, under `%LOCALAPPDATA%\XACIONA\PG9-Reports` | Resolve findings without changing services or permissions without approval |
| Runtime credential verification | `& .\scripts\database\windows\PG94-Test-CredentialStore.ps1 -ExpectedWindowsIdentity $RuntimeIdentity` | `credential_store_verified` in the runtime profile's PG9-Reports | Stop and refer to identity owner |
| Migration verification | `& .\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1 -RoleName xaciona_migrator -ExpectedWindowsIdentity $MigrationIdentity` | `role_credential_store_verified` under migration profile | Stop and refer to migration owner |
| DBA verification | `& .\scripts\database\windows\PG94-Test-RoleCredentialStore.ps1 -RoleName postgres -ExpectedWindowsIdentity $AdminIdentity` | Same status under DBA profile | Stop and refer to DBA |

The last two commands require separate approved identities. Transfer only
sanitized verifier reports to the restricted evidence location. Review service
and ACL exceptions with the owner. Remediation or service restart requires a
separate scoped change approval and recovery plan.

## 2. Operational evidence

Follow the [operations acceptance procedure](PG-9.4-OPERATIONS-AND-ACCEPTANCE.md).
The owner must approve thresholds, routes, identities, TLS scope, retention,
worker budget and runbooks before live checks. Configure the protected inputs
described there in the authorized operator session.

| Step | Command | Expected result and evidence | On failure |
|---|---|---|---|
| OA-2 monitoring | `python -m scripts.database.pg94_operational_acceptance --stage OA2` | PASSED under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA2` | Block; investigate health or receiver |
| OA-3 TLS and retention | `python -m scripts.database.pg94_operational_acceptance --stage OA3` | PASSED under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA3` | Block; obtain approved policy and verification |
| OA-4 capacity | `python -m scripts.database.pg94_operational_acceptance --stage OA4` | PASSED under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA4` | Block; review actual pool and topology |
| OA-5 drills | `python -m scripts.database.pg94_operational_acceptance --stage OA5` | Eight passed and attested drills under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA5` | Record missing evidence and repeat only approved exercises |
| OA-6 review | `python -m scripts.database.pg94_operational_acceptance --stage OA6` | Unsigned review digest under `%LOCALAPPDATA%\XACIONA\PG94-Reports\OA6` | Keep blocked until owner reviews exact evidence |

**OA-2 sends alerts.** Run only after explicit receiver and delivery approval.
OA-4 performs bounded read-only connection checks. OA-5 uses the
[eight-drill plan](PG-9.4-DRILL-PLAN.md) and protected attestations described in
the [validator audit](PG-9.4-VALIDATOR-AUDIT.md). The authorized owner records
the final OA-6 decision and timestamp separately using the documented procedure.
No service restart is part of these commands.

## 3. Consolidation

Review historical PG-9.5 results and obtain approved duration, target, version
and operational acceptance. Do not rerun the historical soak. Assemble the
protected manifest using the [example](templates/pg96-evidence.example.json)
as a blank reference. Use the actual accepted report hashes and identities.

```powershell
python -m scripts.database.pg96_acceptance preflight --manifest $ProtectedManifest
```

Expect `ready_for_consolidation` only when all prerequisites are accepted.
Store the result in `%LOCALAPPDATA%\XACIONA\PG9-Operations` under the approved
evidence procedure. On failure, resolve the named blockers with the owners.
After review, the authorized operator may run
`python -m scripts.database.pg96_acceptance consolidate --manifest $ProtectedManifest`.
Expect `go` for consolidation and `production_cutover_authorized=false`.

## 4. PG-11 operational review

Obtain approval for backup identity, storage, schedule, retention, legal holds,
WAL, monitoring and recovery objectives. See [PG-11 operations](PG11-BACKUP-OPERATIONS.md).
With approved protected configuration, the operator may inspect
`python -m scripts.database.pg11_backup --config $ProtectedBackupConfig inventory`,
`python -m scripts.database.pg11_backup --config $ProtectedBackupConfig monitor`
and `python -m scripts.database.pg11_backup --config $ProtectedBackupConfig validate-wal`.
Record sanitized results in the approved protected PG-11 evidence location under
`%LOCALAPPDATA%\XACIONA`. Stop on errors and refer to the recovery owner.
Scheduling, alert dispatch, WAL configuration and restore exercises require
separate approvals. A restore changes a disposable database and must never
target production.

## 5. PG-10 go/no-go review

Run `python -m scripts.database.pg10_cutover plan` and
`python -m scripts.database.pg10_cutover rollback --traffic-state unknown`.
These offline commands return the checklist and a conservative recovery
decision. Record the review under the protected PG-10 owner evidence location
in `%LOCALAPPDATA%\XACIONA\PG9-Operations`. If write state is unknown,
quiesce and reconcile before recovery. The [cutover guide](PG10-CUTOVER-AND-ROLLBACK.md)
defines the separate approval and rollback boundaries. Stop at review.
Production cutover remains unauthorized until a separately scoped owner decision.
