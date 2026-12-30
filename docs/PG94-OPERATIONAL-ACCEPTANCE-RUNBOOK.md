# XACIONA PG-9.4 Operational Acceptance — OA-1 through OA-6

**Purpose:** implement and run the PG-9.4 operational readiness checks before PG-9.5/PG-9.6 and the separate PG-10 production cutover decision.

**Status of this package:** implementation prepared; host acceptance is pending. A report marked `PASSED` is possible only after the required live evidence and explicit operator sign-off exist. This package does not authorize production cutover.

## Included implementation

| Stage | Collector | Evidence |
|---|---|---|
| OA-1 | Existing read-only Windows identity/DPAPI collector plus the follow-up service/data-directory/ACL collector | Service, CurrentUser DPAPI, secret ACL, real service data path, application data path and local group membership |
| OA-2 | `pg94_operational_acceptance.py --stage OA2` | Loopback `/healthz`, read-only `xaciona_app` `SELECT 1`, PostgreSQL connection snapshot, disk/connection threshold evaluation, synthetic alert delivery and explicit acknowledgement |
| OA-3 | `--stage OA3` | Live TLS session, `verify-full` certificate/hostname check, logging/rotation settings, backup/log artifact inventory, declared retention policy and Task Scheduler registration query |
| OA-4 | `--stage OA4` | PostgreSQL `max_connections`, reserved slots, pool min/max, process budget, bounded concurrent read-only `SELECT pg_sleep(...)` timings |
| OA-5 | `--stage OA5` | Eight individually reported, bounded and non-destructive operational drills |
| OA-6 | `--stage OA6` | SHA-256 evidence index, cross-stage status, outstanding-check register and gated operator sign-off |

## Install

Extract `Xaciona-PG94-OA1-through-OA6-Bulk-Implementation.zip` into the repository root, preserving the `scripts`, `tests` and `docs` directories. The package overlays files; it does not replace application source files or migration scripts.

It includes the OA-1 collectors used earlier:

- `scripts/database/windows/Invoke-PG94OA1-ReadOnly.ps1`
- `scripts/database/windows/Invoke-PG94OA1FollowUp-ReadOnly.ps1`

It adds:

- `scripts/database/windows/Invoke-PG94BulkAcceptance.ps1`
- `scripts/database/pg94_operational_acceptance.py`
- `scripts/database/common/pg94-oa1-exceptions.template.json`
- `scripts/database/common/pg94-retention-policy.template.json`
- `tests/database/test_pg94_operational_acceptance.py`

## Bulk run

Run from the repository root in 64-bit PowerShell 5.1 or PowerShell 7:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force
.\scripts\database\windows\Invoke-PG94BulkAcceptance.ps1
```

The launcher:

1. Runs the two read-only OA-1 collectors.
2. Resolves the actual application data directory and the live PostgreSQL service data directory from OA-1 evidence. OA-2 and DR-07 inspect both volumes rather than assuming the documented default path.
3. Reads the `xaciona_app` DPAPI blob under the same Windows user. The password is passed only through this process's environment to Python and is never written into evidence.
4. Runs OA-2, OA-3, OA-4, OA-5 and OA-6 sequentially.
4. Leaves the PowerShell session open and prints the evidence root.

The known default staging target is `127.0.0.1:5432/xaciona_pg42_test` as `xaciona_app`. The runner rejects remote hosts, non-`xaciona_pg*` databases and any role other than `xaciona_app`. Override only when you are deliberately targeting another isolated local staging database:

```powershell
.\scripts\database\windows\Invoke-PG94BulkAcceptance.ps1 `
  -DatabaseHost 127.0.0.1 -DatabasePort 5432 -DatabaseName xaciona_pg42_test
```

## Optional operational configuration

Set these environment variables before running the launcher, or pass the corresponding launcher parameters where available:

| Variable | Purpose | Default/requirement |
|---|---|---|
| `PG94_ALERT_WEBHOOK_URL` | Test alert receiver | Required for OA-2 delivery acceptance. HTTPS or loopback HTTP only. Receiver must acknowledge with JSON `{ "acknowledged": true, "event_id": "..." }` or `X-Xaciona-Acknowledged: true`. |
| `PG94_ALERT_WEBHOOK_TOKEN` | Optional bearer token for the test receiver | Optional; never included in evidence. |
| `PG94_BACKUP_DIR` | Directory containing retained PostgreSQL backup artifacts | Required for OA-3 artifact inventory and OA-5 backup drill. |
| `PG94_LOG_DIR` | Directory containing PostgreSQL log artifacts | Optional when the live PostgreSQL `log_directory` resolves to an existing local directory; set explicitly otherwise. |
| `PG94_TLS_ROOT_CERT` | CA certificate used for strict `verify-full` validation | Required when the server certificate is issued by a private/local CA not already trusted by libpq. |
| `PG94_RETENTION_POLICY_FILE` | Actual retention policy JSON | Required for OA-3 policy evidence. Populate the template with approved days, owner, enforcement reference, `approved_by` and timezone-aware `approved_utc`. Days must match the configured inventory thresholds. |
| `PG94_RETENTION_TASK_NAME` | Existing Windows Scheduled Task name enforcing retention | Required for a read-only scheduler registration check. No task is created by this package. |
| `PG94_BACKUP_RETENTION_DAYS` | Maximum age allowed for inventoried backup artifacts | Default 30 days; files older than this are flagged, never deleted. |
| `PG94_LOG_RETENTION_DAYS` | Maximum age allowed for inventoried log artifacts | Default 30 days; files older than this are flagged, never deleted. |
| `XACIONA_DB_POOL_MIN`, `XACIONA_DB_POOL_MAX` | App pool limits | Uses XACIONA's own config variable names; defaults match app configuration (2/10). |
| `PG94_APP_PROCESS_COUNT` | Number of app worker processes | Default 1; set to actual configured count. |
| `PG94_NON_APP_CONNECTION_RESERVE` | Capacity reserved for admin/migrator/monitoring/other clients | Default 10. |
| `PG94_LOAD_CONCURRENCY` | Maximum simultaneous test connections | Default 4; hard cap 16. |
| `PG94_LOAD_REQUESTS` | Total short read-only load probes | Default 16; hard cap 256. |
| `PG94_LOAD_P95_LIMIT_MS` | Controlled load p95 threshold | Default 1500 ms. |

The launcher reads the existing `CurrentUser` DPAPI credential blob directly (without invoking the provisioning helper that reapplies ACLs) and passes the decrypted password only through the child process environment. For an isolated test where that integration is unavailable, set `PG94_DB_PASSWORD` in the process environment before the run. Never put a password in a command-line argument or a checked-in file.

## OA-1 deviations and explicit exceptions

The current host inspection reported:

- `postgresql-x64-18` running as `NT AUTHORITY\NetworkService` with data directory `C:\Program Files\PostgreSQL\18\data`, instead of the documented dedicated service identity.
- `CodexSandboxUsers` has inherited read/execute access to the application data subtree; group inventory identified the `CodexSandboxOffline` and `CodexSandboxOnline` local accounts.

No ACL or service change is included. Do not change the service account, rename the service, or remove the sandbox group permission as part of the bulk run.

If the operator decides these are acceptable host-specific deviations, copy `pg94-oa1-exceptions.template.json` to `pg94-oa1-exceptions.json`. Bind each exception to `host_name` equal to the machine name in the report. Fill the exact observed service name, service logon name, `StartAccountSid`, and data directory. For the application-data reader exception, fill the exact resolved application `data_directory`, local group name, group SID (from an OA-1 follow-up `ApplicationDataAcl[].AccessRules[]` entry), complete group member list, and accepted rights `ReadAndExecute, Synchronize`. Provide `approved_by` plus a specific rationale for each exception. Both `approved` fields must be deliberately set to `true`. OA-1 also checks that the actual PostgreSQL data directory has a protected DACL with FullControl for SYSTEM, Administrators and the service identity, and no Everyone/Authenticated Users/BUILTIN\Users grant. A writable sandbox ACE cannot be approved as a read-only exception. The OA-6 report will classify OA-1 as `PASSED_WITH_APPROVED_EXCEPTIONS`, not as an unqualified pass. This is an audit record, not an ACL or service remediation.

If the operator does not approve them, leave the template absent/blank; OA-1 and OA-6 remain incomplete.

## Stage behavior and the eight drills

OA-2 sends exactly one synthetic warning event to test the alert pipeline if no live threshold is currently crossed; the payload marks it as synthetic and not a production incident. If disk or connection thresholds are crossed it sends the observed threshold alert instead. A webhook `2xx` without explicit acknowledgement is not accepted. Redirects are not followed. Disk checks cover both the resolved application data volume and live PostgreSQL data volume.

OA-3 never enables TLS, installs certificates, changes PostgreSQL settings, deletes expired files or creates a retention task. `verify-full` must succeed on the live endpoint. It also records PostgreSQL log collector/destination/rotation settings. File inventory does not prove that a retention job ran; the declared policy and read-only Task Scheduler evidence are separate required checks. The task evidence requires an enabled/ready task, a successful last result and a future scheduled run. PG-11 remains the full backup-management phase.

OA-4 opens a short-lived acceptance `psycopg_pool.ConnectionPool` using XACIONA's configured min/max/timeout/queue bounds, then performs bounded read-only `SELECT pg_sleep(parameter), 1` calls. It records the acceptance pool's statistics and latency; it does not introspect the separate already-running application process's in-memory pool instance. It does not create or delete databases, write rows, migrate schema, saturate all server connections or intentionally exhaust the pool.

OA-5 records exactly these eight drills:

1. PostgreSQL liveness and least-privileged identity.
2. Detection of a controlled local stream peer closure using socket-pair EOF.
3. Bounded concurrent connection behavior.
4. Alert delivery and acknowledgement.
5. TLS trust and hostname validation.
6. Backup archive listing/hash verification (no restore).
7. Disk-capacity threshold detector boundary and actual free-space reading (no disk filling).
8. A fresh read-only staging connection after a synthetic stream peer closure (no service restart).

The eighth drill verifies local stream EOF and then requires a successful new read-only staging connection. It does not interrupt a PostgreSQL connection or prove recovery of the running application pool. It is not a substitute for the PG-9.3 operator-controlled restart drill. OA-6 checks the required stage checks and binds OA-5 to the SHA-256 hashes of the selected OA-2 through OA-4 reports. Rerun OA-5 after replacing any of those reports.

## Application health and TLS configuration

The launcher defaults to `http://127.0.0.1:8484/healthz`. The normal `run.py` HTTP default is port 8000, while `--https` uses HTTPS on 8484. Set `-ApplicationHealthUrl` to the actual isolated application endpoint. For HTTPS, use a hostname and certificate trusted by the client. Do not bypass certificate validation.

For application PostgreSQL connections set `XACIONA_DB_SSL_MODE=verify-full` and `XACIONA_DB_SSL_ROOT_CERT` to the protected CA certificate file. `DATABASE_SSL_ROOT_CERT` is the fallback alias. Set `PG94_DB_SSLMODE=verify-full` and `PG94_TLS_ROOT_CERT` for the acceptance runner. The operator must verify the application process receives these settings and that the connection hostname matches the server certificate SAN.

The PostgreSQL administrator can use the following configuration template in an approved change plan. Replace the placeholders with absolute paths to the provisioned server certificate and key. The key must be readable only by the PostgreSQL service identity and authorized administrators. This example contains no certificate material.

```conf
ssl = on
ssl_cert_file = '<server-certificate-path>'
ssl_key_file = '<restricted-server-key-path>'
```

Review `pg_hba.conf` for the intended TLS-only application access rules and retain a tested administrative recovery path. Verify the certificate chain, expiry and SAN before the approved restart. Arrange expiry alerts and test renewal with the same hostname and trust configuration.

## Reports

Default report root:

```text
%LOCALAPPDATA%\XACIONA\PG94-Reports\
```

Stage-specific directories are `OA1`, `OA2`, `OA3`, `OA4`, `OA5`, `OA6`. Every stage produces JSON and Markdown. OA-6 hashes the selected evidence and lists outstanding checks. Reports contain host paths, service names, account names, and alert metadata; review before sharing outside the trusted operator group.

## Safety and acceptance boundaries

- Database target must be loopback and database name must begin `xaciona_pg`.
- Database role must be `xaciona_app`.
- Every SQL session is set `default_transaction_read_only=on` before queries.
- No database DML/DDL, migration, database creation/deletion, service control, ACL change, credential rotation, certificate installation, scheduled-task creation, backup deletion or retention cleanup occurs.
- Alert webhook delivery is the only external network action and carries one synthetic or threshold-only sanitized event; it is HTTPS except for loopback test endpoints.
- Only timestamped JSON/Markdown evidence reports are written.
- OA-6 remains incomplete until OA-1 through OA-5 are accepted and an operator identity plus `--approve-final` are explicitly supplied. In PowerShell, supply `-OperatorSignoff "<operator identity>" -ApproveFinal` only after reviewing the complete reports. This records PG-9.4 acceptance only; `cutover_authorized` remains `false` and PG-10 is separate.

## Run automated tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests\database\test_pg94_operational_acceptance.py -q
```

Run the full repository regression suite after overlaying the package:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

A green unit suite validates the collector's logic, not the host's Windows ACLs, live TLS, webhook receiver, actual retention schedule, or live PostgreSQL capacity. Those require the stage reports.
# Evidence target binding

OA-2 through OA-5 reports now record the non-secret configured host, port, database and application role. OA-6 rejects missing or mismatched target bindings and checks the observed database and role in OA-2 through OA-4 snapshots. Existing reports without these fields cannot establish this check. Collect new reports only under the authorized staging procedure. OA-6 still requires the matching OA-5 input hashes and explicit operator sign-off.

