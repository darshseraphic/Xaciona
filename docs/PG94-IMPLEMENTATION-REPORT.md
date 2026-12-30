# XACIONA PG-9.4 OA-1 through OA-6 — Implementation Report

**Prepared:** 29 December 2026  
**Implementation status:** Prepared; live host acceptance pending  
**Production SQLite:** Not modified  
**PG-10 cutover:** Not authorized

## Work Package 2 regression review

The workspace-local isolated regression returned 935 passed, 9 failed, 6 skipped and 0 errors. Seven failures involve denied hard links and two involve unavailable Windows performance counters propagating through the dashboard. PG-9.4 remains BLOCKED. See [the regression and security review](PG94-WORK-PACKAGE-2-REGRESSION.md) for individual classifications and evidence.

## Work Package 3 regression hardening

The final isolated run returned 957 passed, 7 failed, 6 skipped and 0 errors. Dashboard resilience and publication cleanup regressions passed. Remaining hard-link failures require host verification. PG-9.4 remains BLOCKED. See [Work Package 3](PG94-WORK-PACKAGE-3.md).

## Scope delivered

This repository overlay implements the six PG-9.4 operational-acceptance workstreams and a sequential bulk launcher.

| Stage | Delivered implementation | Live evidence still required |
|---|---|---|
| OA-1 | Read-only Windows identity, DPAPI, service, actual PostgreSQL data-directory ACL, app-data ACL and local group collectors; strict host/path-bound exception checks | Current host collectors must run; the observed service deviation and sandbox-group read access require explicit disposition or remediation before acceptance |
| OA-2 | Loopback application health, read-only `xaciona_app` database check, database/connection/disk snapshots, threshold alert generation, webhook acknowledgement | Running app and staging PostgreSQL, disk evidence, reachable alert receiver and explicit acknowledgement |
| OA-3 | Live TLS session, `verify-full`, PostgreSQL logging/rotation configuration, backup/log inventory, retention declaration and read-only Task Scheduler evidence | Trusted certificate/hostname, current backup and log artifacts, approved retention policy, real successful retention task and next scheduled run |
| OA-4 | PostgreSQL connection-capacity budget and bounded read-only concurrency test using XACIONA's configured pool bounds | Live staging connection, accurate worker-process count/reserve and successful controlled pool load |
| OA-5 | Eight separately recorded operational drills | Results derived from current OA-2/OA-4 evidence plus TLS and backup evidence; DR-08 requires synthetic connection failure followed by successful staging recovery |
| OA-6 | Cross-stage report reconciliation, SHA-256 evidence index, failed-check register and mandatory explicit sign-off | All earlier stages accepted (including any explicitly approved exceptions) and operator sign-off |

## Safety design

- Database targets must be loopback and use a dedicated `xaciona_pg*` staging database.
- Database access must use `xaciona_app`; each database connection is switched to read-only before queries.
- OA-4 uses bounded read-only `SELECT pg_sleep(...)` probes; it does not exhaust the pool or PostgreSQL connection limit.
- OA-5 uses a deliberately unused loopback port; it does not stop/restart PostgreSQL.
- OA-3 inventories files and scheduling metadata only. It does not delete/rotate files, create tasks, install certificates or change PostgreSQL TLS/logging settings.
- OA-1 is read-only unless an operator separately chooses a remediation outside this package. The exception file records approval of precise host deviations; it does not change the machine.
- The only intended remote side effect is one sanitized synthetic/threshold alert POST to the explicitly configured webhook. Redirects are not followed and acknowledgement is mandatory.
- No migrations, DDL, database creation/deletion, data writes, service-control operations, ACL changes, credential rotation or backend switch are performed.
- OA-6 always records `cutover_authorized: false`.

## Verification performed during package preparation

| Verification | Result |
|---|---|
| Python bytecode compilation of `pg94_operational_acceptance.py` | PASS |
| Focused OA-1 through OA-6 Python unit tests | **32 passed, 0 failed** |
| End-to-end collector dry run in this build environment | OA-2 through OA-6 correctly emitted `INCOMPLETE` evidence because no live XACIONA Windows host, PostgreSQL credentials/driver, TLS, webhook or retention infrastructure was connected |
| PowerShell runtime validation | Not run; no PowerShell runtime is available in this build environment |
| Live Windows/PostgreSQL acceptance | Not run; the target host is not accessible from this build environment |

The dry run is a fail-closed behavior check, not acceptance evidence. It correctly did not convert missing prerequisites into passes.

## Known host-specific OA-1 findings carried forward

The operator's earlier inspections identified:

1. The running service is `postgresql-x64-18`, running as `NT AUTHORITY\\NetworkService`, with data directory `C:\\Program Files\\PostgreSQL\\18\\data`; this differs from the documented XACIONA service/account/path.
2. The actual PostgreSQL data directory has a protected DACL with FullControl for the service identity, SYSTEM and Administrators, plus reviewed creator-owner/current-user entries. The collector rechecks the actual path rather than the stale documented default.
3. `CodexSandboxUsers` has inherited read/execute access to the resolved application data subtree. The inspected local group members were `CodexSandboxOffline` and `CodexSandboxOnline`.
4. DPAPI CurrentUser credential decryption and the secrets/index ACL checks passed for the invoking Windows identity.

The service deviation and sandbox-group access are not auto-approved. The included exception template is intentionally blank. To accept them without remediation, an operator must enter the exact host name, service name/account/SID/data path, group name/SID/member list, accepted read-only rights, approver and rationale. The new OA-1 evidence must match those values exactly. Otherwise OA-1 remains incomplete. No service or ACL remediation is included in this overlay.

## Run order

1. Extract this overlay into the repository root.
2. Run `scripts/database/windows/Test-PG94OperationalAcceptance.ps1 -RunFullRepositorySuite`.
3. Configure the actual non-secret operational environment variables described in `docs/PG94-OPERATIONAL-ACCEPTANCE-RUNBOOK.md`; the launcher obtains `xaciona_app` from the invoking user's existing DPAPI blob when available.
4. Review and, only if explicitly intended, complete `scripts/database/common/pg94-oa1-exceptions.template.json` as `pg94-oa1-exceptions.json`.
5. Run `scripts/database/windows/Invoke-PG94BulkAcceptance.ps1` once. It gathers OA-1 evidence and runs OA-2 through OA-6 sequentially.
6. Review all six stage reports. A stage with `BLOCKED`, `REVIEW_REQUIRED`, `FAIL` or missing evidence must not be accepted.
7. Supply `-OperatorSignoff` and `-ApproveFinal` only after reviewing all evidence and approving the final PG-9.4 result.

## Final status

**PG-9.4 implementation: prepared.**  
**PG-9.4 operational acceptance: pending live Windows/PostgreSQL execution and operator review.**  
**PG-10 production cutover: not authorized.**
