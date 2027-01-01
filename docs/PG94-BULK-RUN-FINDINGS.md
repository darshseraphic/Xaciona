# PG-9.4 Bulk Run — Findings and Remediation Notes

Machine and account identifiers are redacted in this documentation copy.

**Evidence bundle reviewed:** `OA1-OA6.zip`  
**Bulk run generated:** 29 December 2026, approximately 11:20 Asia/Kolkata  
**Overall:** INCOMPLETE; OA-5 FAILED; production cutover remains unauthorized.

## What the submitted evidence establishes

- OA-1: the CurrentUser DPAPI index and all three protected credential blobs pass under `<local Windows user>`. The secrets/index DACLs pass. The running PostgreSQL service is `postgresql-x64-18`, account `NT AUTHORITY\NetworkService`, PID 5108, data directory `C:\Program Files\PostgreSQL\18\data`; this deviates from the documented Xaciona service/account/path. The actual PostgreSQL data-directory DACL passed the OA-6 allowlist check. Application data still has inherited read access for `<local sandbox-users group>`, whose two members are `the offline sandbox identity` and `the online sandbox identity`; OA-6 did not accept this exception.
- OA-2: application health did not answer at the configured loopback URL; the app health probe returned `URLError`. The database probe was classified as blocked because application liveness and the entire monitoring snapshot shared one try/except path. The snapshot queried privilege-sensitive PostgreSQL settings together with basic identity and health. Disk inventory did complete and showed approximately 55.36% free on the application and PostgreSQL data volume. No alert webhook was configured, so no notification was sent.
- OA-3: strict TLS `verify-full` did not complete. No backup directory, log directory, retention task or retention policy was configured. The combined server-settings query also prevented useful logging configuration evidence from being returned when a non-superuser could not inspect restricted settings.
- OA-4: connection capacity could not be established, so the controlled load test was correctly withheld. No connection load was generated.
- OA-5: DR-02 endpoint outage detection and DR-07 disk threshold logic passed. DR-01/03/04/05/06 were blocked because their upstream prerequisites were not available. DR-08 observed its synthetic closed-port failure but could not verify a fresh read-only connection to staging. The original report omitted the underlying sanitized exception evidence.
- OA-6: correctly refused final acceptance because OA-1 through OA-5 were not accepted and no explicit operator sign-off was supplied.

## Collector patch in this overlay

`pg94_operational_acceptance.py` now:

1. Separates mandatory application-role liveness (`SELECT 1` in a read-only session) from optional monitoring values.
2. Reads monitoring settings independently. A denied setting is recorded as an unavailable field rather than masking application health.
3. Does not grant `pg_monitor` or any other privilege to `xaciona_app`.
4. Evaluates disk thresholds independently from the optional database-connection metrics, and reports the missing connection-threshold evidence as `REVIEW_REQUIRED`.
5. Refuses OA-4 load if live connection headroom cannot be proven; no speculative load is started.
6. Adds sanitized error evidence to TLS, application health and DR-08 failure reports so the next run contains actionable failure types/SQLSTATEs without passwords.

The focused collector suite now reports **36 passed** (the original 32 plus 4 regression tests for privilege-limited snapshots, independent app liveness and safe OA-4 load gating).

## Remaining host prerequisites (not created by this patch)

- Start or identify the actual Xaciona application listener, then verify the correct `PG94_APP_HEALTH_URL`.
- Decide whether the existing PostgreSQL service is an explicitly approved development/staging exception or whether a dedicated Xaciona-managed instance is required. No service rename/account change is included.
- Remove `CodexSandboxUsers` read access from the application data subtree, or explicitly approve the exact read-only group exception after reviewing data sensitivity. This overlay does not change ACLs.
- Configure a genuine alert receiver at `PG94_ALERT_WEBHOOK_URL` and verify its explicit acknowledgement contract.
- Configure PostgreSQL TLS, CA trust and a certificate SAN matching `PG94_DB_HOST`; strict verification must pass before OA-3/DR-05 can pass.
- Set `PG94_BACKUP_DIR`, `PG94_LOG_DIR`, `PG94_RETENTION_POLICY_FILE`, and `PG94_RETENTION_TASK_NAME` to real, existing artifacts and an enabled, verified scheduled task. A template is not operational evidence.
- Resolve any remaining connection monitoring restriction using an approved read-only monitoring identity or host-side configuration evidence. Do not expand the application role's privileges merely to make acceptance green.
- Re-run OA-2 through OA-6 after the prerequisites are in place. OA-6 final sign-off remains a separate explicit operator action.

## Safety boundary

This overlay changes only the acceptance collector and tests. It does not change a service, ACL, credential, certificate store, database, migration ledger, backup/log file, retention task or application backend. Production SQLite remains untouched; PG-10 cutover is not authorized.
