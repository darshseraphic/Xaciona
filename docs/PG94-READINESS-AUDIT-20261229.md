# PG-9.4 readiness audit and implementation report

## Executive summary

PG-9.4 remains **BLOCKED** for operational acceptance. The existing collectors and application database abstraction were retained. Local focused tests passed. The supplied historical host review records unresolved service and data ACL deviations, unavailable health and alert delivery, missing TLS and retention infrastructure, and incomplete drills. No live acceptance, production operation or operator approval was performed.

## Baseline and evidence reviewed

- `app/database/config.py` and `backends/postgresql.py` / `postgresql_connection.py` provide backend selection, pool configuration and Psycopg adapters. `postgresql_migrations.py` registers 0001–0008.
- `app/main.py`, `app/lifecycle.py`, `app/routes/` and `app/server_monitor.py` provide readiness, startup and application operations. The health endpoint already exists and returns `status=ok`. The launcher default HTTP URL on 8484 does not match `run.py` defaults of HTTP 8000 or HTTPS 8484. The historical connection refusal also indicates the app was not listening during that run.
- `scripts/database/pg94_operational_acceptance.py`, `pg94_operational_readiness.py`, `pg94_operations.py`, `pg94_monitoring.py`, `pg94_alert_dispatch.py` and the Windows collectors implement the operational checks and evidence workflow.
- `docs/PG94-EVIDENCE-REVIEW-20261229.md` and the three DR-08 correction documents record successive implementations. The current probe uses socket-pair EOF. Earlier port-zero and TCP descriptions are historical. EOF and a fresh database query are a limited synthetic check; they do not prove a real database outage or running application pool recovery.
- `docs/PG-9.3-ACCEPTANCE.md`, the roadmap and `scripts/database/pg6_waived_file_payloads.json` record prior acceptance and the five unavailable historical payloads. Historical evidence was reviewed as recorded; the original staging reports were not independently rerun here. Staging 0006 and disposable-clone 0008 remain distinct.
- The initial Git working tree contained modified and untracked files. Existing changes were preserved. No migrations or database settings were applied.

## Changes and rationale

| File | Change |
|---|---|
| `app/database/config.py` | Add optional `XACIONA_DB_SSL_ROOT_CERT` with `DATABASE_SSL_ROOT_CERT` fallback and correct stale status text. |
| `app/database/backends/postgresql.py` | Forward the configured CA path to Psycopg as `sslrootcert`. Existing SSL defaults remain unchanged. |
| `scripts/database/pg94_operational_acceptance.py` | Fail closed on empty/unknown checks; validate stage identity and required checks; bind OA-5 to exact OA-2–OA-4 report hashes; block sign-off when evidence is incomplete; require dated retention approval. |
| `scripts/database/common/pg94-retention-policy.template.json` | Leave policy periods and approval blank for owner decisions. |
| `tests/database/test_pg94_operational_acceptance.py` | Exercise valid evidence, missing checks and stale dependencies using synthetic reports. |
| `tests/database/test_postgresql_backend.py` | Verify CA and SSL mode forwarding using a fake driver. |
| `docs/PG94-OPERATIONAL-ACCEPTANCE-RUNBOOK.md` | Clarify health URL, TLS settings, approval and synthetic drill scope. |
| `docs/POSTGRESQL-MIGRATION-ROADMAP.md`, `scripts/database/README.md` | Update status references while retaining historical records. |

## OA-1 through OA-6 acceptance checklist

| Area | Implementation and local testing | Staging evidence | Outstanding blocker / approval | Acceptance |
|---|---|---|---|---|
| OA-1 service and ACL | Read-only Windows collectors and scoped exception review | Historical incomplete | Resolve service deviation and inherited application-data reader access, or approve exact host-specific exceptions | BLOCKED |
| OA-2 health and alerts | Health, role, thresholds and acknowledgement checks tested with fixtures | Historical role and threshold checks passed; health and receiver unavailable | Run isolated app at its actual URL and configure approved test receiver | BLOCKED |
| OA-3 TLS and retention | Strict TLS probe, inventories and scheduler/policy checks implemented | Historical TLS failed; retention infrastructure absent | Configure server certificate/CA and hostname, protected artifacts and approved retention enforcement | BLOCKED |
| OA-4 capacity | Bounded read-only pool test and safety preflight implemented | Historical bounded smoke passed | Reconfirm current worker count, capacity and headroom | Historical PASS only |
| OA-5 drills | Eight checks, including socket-pair EOF and fresh read-only query | DR-01/02/03/07 historically passed; DR-04/05/06 blocked; DR-08 failed | Supply OA-2/OA-3 prerequisites and rerun DR-08 on staging | BLOCKED |
| OA-6 consolidation | Required checks, report hashes and sign-off gating tested | No current sign-off | Collect fresh evidence and review all exceptions | BLOCKED |

## Testing evidence

The following commands were executed from the repository root.

- `.\.venv\Scripts\python.exe -m pytest tests/database/test_pg94_operational_acceptance.py tests/database/test_pg94_operational_readiness.py tests/database/test_pg94_operations.py tests/database/test_pg94_monitoring.py tests/database/test_pg94_alert_dispatch.py tests/database/test_pg94_dashboard.py tests/database/test_pg943_credential_verifier_contract.py -q` returned 171 passed, 0 failed/errors/skipped before changes.
- `.\.venv\Scripts\python.exe -m pytest tests/database/test_pg94_operational_acceptance.py tests/database/test_pg94_operational_readiness.py tests/database/test_pg94_operations.py tests/database/test_pg94_monitoring.py tests/database/test_pg94_alert_dispatch.py tests/database/test_pg94_dashboard.py tests/database/test_pg943_credential_verifier_contract.py tests/database/test_database_config.py tests/database/test_postgresql_backend.py -q -p no:cacheprovider` returned 264 passed, 0 failed/errors/skipped after changes. One dependency deprecation warning was reported.
- `$env:XACIONA_DB_BACKEND='sqlite'; .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider` returned 935 passed, 9 failed, 0 errors, 6 skipped. Seven failures involved Windows hard-link access and two involved unavailable performance counters in the sandbox. A host-level retry failed during pytest temporary-directory cleanup. A retry with workspace-local temporary storage was rejected by the user at the approval prompt and was not run. Full regression acceptance remains open.
- No live PostgreSQL integration or staging acceptance was executed in this work package. PostgreSQL-specific tests above use fakes or isolated code paths.

## Security and operator procedure

No credentials, keys or connection strings were intentionally printed or written to the report. No service, ACL, credential, certificate, database or production backend changes were made. The collector can send a webhook when explicitly configured; it was not invoked against a live receiver here.

1. Review the actual Windows service identity, listener scope and authentication rules. Approve a precise exception or plan a dedicated service change. Remove unnecessary application-data read access through an authorized ACL change, or record an exact approved exception.
2. Configure the isolated application health URL and a real test alert receiver. Start the isolated application under the approved runtime identity. Verify the application role and DPAPI identity separately.
3. Have the PostgreSQL administrator configure SSL and a server certificate with a SAN matching the client host. Restrict the server key to the service identity and authorized administrators. Distribute the CA certificate securely, configure application and acceptance CA settings as described in the runbook, and arrange certificate expiry monitoring and rotation. Restart only in an approved maintenance window.
4. Obtain owner-approved retention periods, protected backup/log locations and a verified scheduled enforcement task. The collector inventories artifacts and checks the task; it never deletes backups. Verify actual archive readability and retention enforcement independently.
5. Follow `docs/PG94-OPERATIONAL-ACCEPTANCE-RUNBOOK.md` to run the read-only host checks against isolated staging. Review OA-1–OA-5 and report hashes before explicitly recording OA-6 sign-off. Any live recovery/service-failure drill needs separate authorization and isolation.

## Phase status

| Phase | Status |
|---|---|
| PG-3–PG-5 | ACCEPTED historically, per roadmap |
| PG-6 | ACCEPTED historically with five WAIVED missing payloads |
| PG-7–PG-8 | ACCEPTED historically, per roadmap |
| PG-9.1–PG-9.3 | ACCEPTED historically, per recorded evidence |
| PG-9.4 | IMPLEMENTED and locally TESTED in scope; BLOCKED pending host evidence and approval |
| PG-9.5–PG-9.6 | NOT STARTED; gated on PG-9.4 acceptance |
| PG-10 | NOT STARTED; cutover requires separate authorization |
| PG-11 | NOT STARTED as a complete management phase; PG-9.3 recovery evidence exists |
| PG-12 | DEFERRED until production stability and rollback-window closure |

The next unit is operator-controlled OA-1–OA-5 staging verification after infrastructure decisions and remediation. PG-9.5 load execution and production cutover remain gated.
