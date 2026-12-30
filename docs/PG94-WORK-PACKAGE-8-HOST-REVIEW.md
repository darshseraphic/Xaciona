# XACIONA WP-8 — PG-9.4 host review

## Outcome

**PG-9.4 remains BLOCKED.** Read-only Windows inventory and local probes were performed on the host matching the recorded staging machine. The designated staging database is `xaciona_pg42_test`. No database connection, credential decryption, alert delivery, service change, ACL change, certificate installation, retention deletion or production operation was performed in WP-8.

The local policy exists but has a placeholder runtime identity, no documented migration or administration identity, and pending approvals. The current Windows account is not thereby established as the application runtime identity. The credential verifier and database-dependent collectors were withheld until the approved identity is supplied. Historical evidence is identified below and does not establish fresh database acceptance.

## A. PG-9.4.1 inventory

The existing OA-1 follow-up collector ran on the Windows host. Its JSON and Markdown are in `artifacts/pg94-wp8-host/`.

| Check | Current result |
|---|---|
| PostgreSQL service | `postgresql-x64-18` running as NetworkService, automatic start. Documented Xaciona service absent. Exact exception or separately authorized remediation required. |
| Application service identity | No Xaciona-named Windows service found; deployed runtime identity remains unconfirmed. |
| PostgreSQL data ACL | Protected DACL collected for the actual service directory. Effective-access and service exception decisions remain operator-owned. |
| Application data ACL | Inherited CodexSandboxUsers ReadAndExecute on data, files and uploads_tmp. Group membership includes two sandbox accounts. Confidentiality exception or separately authorized remediation required. |
| Database roles, locks, transactions, deadlocks and live WAL settings | Fresh SQL inventory withheld pending approved runtime identity and credential access. |
| Disk and WAL volume | Read-only volume helper measured 54.69% free on the application, PostgreSQL and WAL volumes. All three are on the same volume. No approved threshold is inferred. |
| Pool and capacity | Collector-process defaults/configuration were pool min 2, max 10, max waiting 20. Deployed worker count and effective pool settings remain unverified. |
| PG-9.3 linkage | Existing offline validator confirmed the latest PG-9.3 recovery report, restart attestation, cleanup and source database match. This is historical recovery evidence. |
| DPAPI | Not accessed. Exact authorized runtime and separately controlled privileged identities remain unconfirmed. |

The latest historical PG-9.4.1 inventory passed offline validation. It is not a fresh 16-check host inventory.

## B. PG-9.4.2 monitoring and alerts

The existing loopback health check at the default endpoint returned connection refused. No application worker topology or live telemetry source was verified. The local policy lacks approved thresholds, warning/critical routes, escalation owners and delivery evidence. No notifications were sent. The prior OA-2 report was INCOMPLETE.

## C. PG-9.4.3 credentials

The policy lacks approved identity, ownership, rotation and recovery evidence. Run the existing DPAPI verifier only under each authorized identity. Keep the application, migration and administration profiles separate. No credentials were read, created or rotated in this work package.

## D. PG-9.4.4 TLS and retention

The collector process reports `prefer`; the deployed worker setting and negotiated TLS were not verified. The historical OA-3 report FAILED because the staging server did not support required TLS and retention inputs were missing. No current certificate or policy approval was supplied.

The application and PG-9.4 connection helpers now disable GSS encryption when `verify-full` is selected, including pooled acceptance connections. OA-3 separately checks the collector's application SSL setting so a strict probe override cannot prove the application configuration. This code has not been deployed or verified against a live TLS server. A successful strict probe still needs deployed-worker configuration evidence.

Backup/log inventory, scheduler execution, approved retention periods, legal holds, audit and durable-file review remain open. No backup was deleted or modified.

## E. PG-9.4.5 capacity

The offline overcommit simulation correctly returned a negative headroom of -4 for deliberately excessive synthetic inputs. No connection load was generated. The historical OA-4 bounded read-only test passed. Fresh worker-aware budget, pool exhaustion handling, startup/shutdown and recovery evidence remain pending. The local policy has no confirmed worker count or reviewed runbooks.

## F. PG-9.4.6 drills

| Drill | Preconditions and expected result | Actual / evidence | Cleanup and outstanding issue |
|---|---|---|---|
| DR-01 database liveness | Approved app identity, read-only staging SELECT succeeds | Historical PASS; fresh check withheld | No new session; identity needed |
| DR-02 peer closure | Local socket pair detects EOF | PASS for local probe, `partial-host-checks.json` | Both sockets closed; no service contacted |
| DR-03 bounded concurrency | Verified headroom and approved staging role; bounded pool succeeds | Historical PASS; no new load | No pool opened; fresh budget needed |
| DR-04 alert delivery | Approved test receiver and explicit acknowledgement | BLOCKED, no receiver authorization | No notification sent |
| DR-05 TLS | Trusted CA, hostname-valid certificate, negotiated TLS | BLOCKED, no fresh verified connection | No TLS changes |
| DR-06 backup | Approved archive, successful read-only listing and checksum | BLOCKED, no approved current backup path | No backup changed |
| DR-07 disk threshold | Approved thresholds and measured volumes | Volume inventory complete; historical detector PASS | No disk filling; threshold approval pending |
| DR-08 recovery | Controlled peer EOF followed by fresh read-only staging connection | Local EOF observed; historical PASS, fresh database recovery withheld | Local sockets closed; staging identity needed |

The separate offline budget simulation is in `offline-budget-simulation.json`. No facilitator or operator completion attestations were invented. The eight-drill policy review and OA-6 sign-off remain pending.

## G–H. Approvals and evidence

The fresh local evidence is in `artifacts/pg94-wp8-host/`. It includes `PG94-OA1-FollowUp-20261230-001605-252.json`, `partial-host-checks.json`, `disk-inventory.json`, `offline-budget-simulation.json` and `historical-evidence-review.json`. The offline policy validator passed PG-9.4.1 against the historical inventory and returned review required for PG-9.4.2–.6. It did not open a database.

Historical reports in the operator's `XACIONA/PG9-Reports` and `XACIONA/PG94-Reports` directories include `PG94-operational-readiness-20261228-233348-679-0c51179571.json` and the 20261229-133723/133724 OA-2–OA-6 reports. Their statuses were INCOMPLETE, FAILED, PASSED, INCOMPLETE and INCOMPLETE respectively.

The focused isolated tests for the TLS change passed 111 tests with one existing Starlette/httpx warning. JUnit and log are under `artifacts/pg94-wp8-host/20261229T185953Z-2014af14/`. These tests do not establish staging TLS acceptance.

## I–J. Next execution

1. Owner confirms the application runtime identity, migration and DBA identities, service/ACL exceptions or separately approved remediation, worker topology and monitoring ownership.
2. Under each exact approved identity, use `PG94-Test-CredentialStore.ps1 -ExpectedWindowsIdentity <approved-runtime-identity>` and `PG94-Test-RoleCredentialStore.ps1` for the two separately controlled privileged roles. Transfer sanitized reports only.
3. Once the staging target, worker count and identity are confirmed, run `PG94-Run-OperationalReadiness.ps1 -PostgreSQLDatabase xaciona_pg42_test -PostgreSQLHost 127.0.0.1 -PostgreSQLPort 5432 -ApplicationProcesses <verified-count> -PostgreSQLServiceName postgresql-x64-18` under the approved runtime identity. Expect a fresh 16-check inventory and linked PG-9.3 evidence.
4. Obtain approved warning/critical receivers, escalation owners, actual health endpoint, TLS trust/hostname evidence, retention/legal-hold policy, scheduler and integrity-review records. Use the existing [operational runbook](PG94-OPERATIONAL-ACCEPTANCE-RUNBOOK.md). The bulk collector can send alerts, so run it only after explicit test-receiver authorization. Record both severity deliveries and acknowledgements.
5. Complete the eight non-destructive drill records and consolidate with the existing policy validator. Only the authorized owner may sign off OA-6.

PG-9.5 and PG-9.6 remain gated. WP-7 remains separately blocked pending the protected representative-data handoff. Production cutover remains unauthorized.
