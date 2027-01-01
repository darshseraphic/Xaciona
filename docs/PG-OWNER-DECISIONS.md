# PostgreSQL owner decisions

This worksheet is blank for the authorized owners. Record decisions in
protected local evidence and retain only non-sensitive references here.
An empty cell grants no approval. Verify authority and scope independently.
RPO and RTO below are proposals for review.

| Decision | Gate | Options or evidence to review | Where it is recorded | Owner | Approval reference | Date |
|---|---|---|---|---|---|---|
| Service identity | PG-9.4 | Host-specific NetworkService exception or dedicated identity remediation and maintenance plan | Local PG94 operations policy / OA-1 exception record | | | |
| Application ACLs | PG-9.4 | Effective access review; exact read exception or scoped remediation | Local PG94 policy / OA-1 exception record | | | |
| Runtime identity | PG-9.4 | Approved Windows identity and app-role verifier | PG94 credential report | | | |
| Migration identity | PG-9.4 | Separate migration identity and verifier | PG94 role credential report | | | |
| Administrator identity | PG-9.4 | Separate DBA identity and verifier | PG94 role credential report | | | |
| Monitoring | PG-9.4 | Worker telemetry, warning and critical thresholds | Local pg94_2 policy | | | |
| Alert routing and escalation | PG-9.4 | Approved test receivers, acknowledgement and escalation owners | Local pg94_2 policy / OA-2 | | | |
| TLS scope | PG-9.4 | Hostnames, trust chain, expiry and renewal owner | Local pg94_4 policy / OA-3 | | | |
| Retention and legal holds | PG-9.4 / PG-11 | Backup, log, audit and file periods; hold and deletion authority | Protected retention policy | | | |
| Integrity cadence | PG-9.4 / PG-11 | Audit and durable-file review frequency and escalation | Local pg94_4 policy | | | |
| Workers and connections | PG-9.4 | Actual process count, pool bounds, other consumers and reserve | Local pg94_5 policy / OA-4 | | | |
| Runbook owners | PG-9.4 | Startup, shutdown, pool exhaustion, database and credential failures | Local pg94_5 policy | | | |
| Drill facilitator | PG-9.4 | Eight non-destructive drills and evidence references | Protected OA-5 attestations | | | |
| Final acceptance | PG-9.4 | Reviewed OA-6 digest and approval timestamp | Protected OA-6 record | | | |
| Soak acceptance | PG-9.5 | Minimum duration, workload, target and application version | Protected PG95 acceptance record | | | |
| Evidence freshness | PG-9.6 | Target identity, report ages and prerequisite approvals | Protected PG96 manifest | | | |
| Cutover binding | PG-10 | Source, target, snapshot and plan hashes, window and operator | Protected PG10 authorization record | | | |
| Recovery objectives | PG-11 | Proposed RPO 15 minutes and RTO 4 hours for owner review | Protected backup operations policy | | | |
| Backup interval and age | PG-11 | Approve schedule and maximum backup age | Protected backup configuration | | | |
| Recovery identity and storage | PG-11 | Recovery owner, protected storage and key access mechanism | Protected recovery policy | | | |
| Backup alerts | PG-11 | Receiver, escalation and acknowledgement | Protected monitoring policy | | | |
| WAL | PG-11 | Archive storage, continuity checks and configuration owner | Protected WAL operations policy | | | |

See the [host runbook](PG-HOST-RUNBOOK.md) for execution boundaries and
[PG-11 operations](PG11-BACKUP-OPERATIONS.md) for backup controls.
