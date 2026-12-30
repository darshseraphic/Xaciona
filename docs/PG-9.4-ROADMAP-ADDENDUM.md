# PG-9.4 roadmap status update

> **Implementation delivered for PG-9.4.1 through PG-9.4.6. Overall PG-9.4 remains open until the Windows staging evidence, operator policy, live delivery test, drill records and consolidated approval have been completed.**

| Subphase | Scope | Status |
|---|---|---|
| PG-9.4.1 | Read-only local-staging inventory: service/server posture, role ownership, TLS observation, pool diagnostics, connection budget, locks/transactions/deadlocks, database/WAL and disk capacity, DPAPI evidence and PG-9.3 linkage | **Implemented; execute the guarded PowerShell runner on the Windows staging host and review all 16 required checks.** |
| PG-9.4.2 | Warning/critical thresholds, alert routing, on-call ownership, escalation and diagnostic evaluation | **Consolidated evaluator and policy template implemented; approve thresholds/owners/routes and attach a real delivery-test record. The evaluator itself does not dispatch notifications.** |
| PG-9.4.3 | DPAPI/service-account operations, credential/key ownership and rotation/recovery runbooks | **Read-only Windows verifier, linked evidence validation and ownership/runbook checks implemented; run under the intended application identity and complete approvals.** |
| PG-9.4.4 | TLS/certificate policy, retention, audit and durable-file integrity operations | **Policy validation and evidence schema implemented; host scope, retention/legal-hold choices and current audit/file integrity reviews require owner approval/evidence.** |
| PG-9.4.5 | Worker-aware connection budget and startup/shutdown/pool exhaustion/database/credential runbooks | **Connection budget and runbook validation implemented; confirm actual worker topology, verify reserves, assign owners and review each runbook.** |
| PG-9.4.6 | Execute operational drills, collect evidence, close critical gaps and issue consolidated acceptance | **Eight-drill and final-approval validation implemented; conduct each non-destructive drill and record evidence before acceptance.** |

## Completion boundary

The repository now contains the implementation, templates, Windows launchers, runbooks and automated validation for all six PG-9.4 subphases. This is implementation completion, not operational acceptance. The final report must remain `review_required` while any required owner, approval, host check, delivery test, TLS/retention/integrity evidence, capacity proof, runbook review, drill or final sign-off is pending.

The development container cannot prove Windows DPAPI identity/ACL behavior, the live XACIONA Windows service identity, staging PostgreSQL health, notification delivery or operator drills. Those must be evidenced on the actual Windows staging deployment. Do not invent owners, thresholds, retention periods, RTO/RPO values or approvals.

PG-9.4 acceptance does not authorize PG-10 production cutover. SQLite remains production source of truth until a separate explicit PG-10 authorization and controlled go/no-go.
