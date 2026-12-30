# PG-9.4 Alerting and Incident Runbooks

This document defines the minimum operating procedure set for PG-9.4.2 and PG-9.4.5. Populate owner names/role references and local evidence references in the operator policy. Do not commit real recipient addresses, pager destinations, webhook URLs, secrets, or machine reports.

## Alert severity and routing

| Severity | Trigger | Minimum response |
|---|---|---|
| Warning | A warning threshold is crossed | Acknowledge, verify trend and impact, open/attach an incident record when persistent |
| Critical | A critical threshold is crossed | Page the primary on-call immediately; involve the incident commander at the approved escalation point |
| Recovery | Metric returns within the approved recovery band | Confirm stability, record recovery time and close only after follow-up actions are assigned |

Each severity needs an enabled route with a stable `recipient_ref`, such as an on-call rotation identifier. The consolidated acceptance policy stores role references rather than contact details. Record a real delivery test in the evidence record.

The standalone PG-9.4.2 monitoring path now supports optional HTTPS webhook dispatch through `scripts/database/pg94_alert_dispatch.py`. Keep `delivery_mode=manual_operator` until the notification owner approves the transport. For webhook mode, set `delivery_mode=https_webhook` and configure only the environment-variable names `warning_webhook_env`, `critical_webhook_env`, and `escalation_webhook_env` in the policy. The corresponding URL values must be supplied at process scope from the approved secret store; never place URL values, tokens, or recipient addresses in source control or the policy. Endpoints must use HTTPS, redirects are not followed, and URLs/response bodies are excluded from reports.

The evaluator remains offline. Delivery is a separate explicit action: first run the dispatcher without `--dispatch` to review its plan, then use `--dispatch` only after approval. The dispatcher records active alerts, retries failed deliveries, supports `--ack-metric <metric>`, and escalates an unacknowledged alert once after the larger of its severity acknowledgement window and `escalate_after_minutes`. It sends only allowlisted metric data and role references. The state file contains metric names and sanitized delivery state, not endpoints or secrets.

A static dashboard can be generated with `scripts/database/pg94_dashboard.py`. It embeds no scripts or external assets and is a point-in-time report viewer, not a live service. Do not expose it as a public endpoint without an independently approved access-control layer.

## Metric interpretation

- Disk free percentage is lower-is-worse. Keep warning threshold higher than critical.
- Pool utilization, waiters, idle-in-transaction sessions, transaction/query age and lock waits are higher-is-worse.
- Connection headroom is lower-is-worse. Recalculate it for the deployed worker count and all service consumers.
- `deadlocks_since_stats_reset` is cumulative. Alert on a measured delta or rate in a production monitoring system; do not mistake the lifetime counter for a per-minute value.
- A single PG-9.4.1 snapshot is a baseline, not a time series. Its in-process pool/application metrics belong to the read-only inventory probe, not the deployed application's workers. PG-9.4.2 therefore requires a separate live runtime telemetry source and evidence reference.
- Deadlock, checkout-failure and reconnect-failure counters are cumulative since the PostgreSQL statistics reset or probe process start. Use deltas over a defined interval in a real monitoring system; do not interpret a cumulative count as a rate.
- A snapshot cannot prove alert delivery or sustained service health.

## Startup runbook

1. Confirm the approved maintenance/change window and identify the incident owner.
2. Read the Windows service state, startup mode and recent sanitized application/PostgreSQL logs; do not start or restart services during routine diagnostics.
3. Verify the configured database target, protected credential availability under the actual application runtime identity, and PostgreSQL health using the approved read-only checks.
4. Verify the pool initializes, connections pass health checks, and a read-only application health probe succeeds.
5. If a change or restart is needed, stop this diagnostic procedure and obtain the separate operator authorization; record pre-change evidence and rollback criteria first.

## Shutdown runbook

1. Confirm the owner, maintenance window and impact notice.
2. Stop accepting new application work using the approved application deployment procedure.
3. Observe in-flight requests, active transactions and pool checkout/waiter metrics; do not kill sessions as an initial response.
4. Drain the pool and stop the application through its approved service manager, preserving logs and report evidence.
5. Any PostgreSQL service stop/restart requires explicit operator approval and the independent recovery procedure; this inventory/acceptance tool never performs it.

## Pool exhaustion runbook

1. Capture pool size/max, available connections, waiters, checkout timeout/failure counters and request latency.
2. Compare worker count × pool maximum plus monitoring, migrations, maintenance and other consumers against PostgreSQL usable slots.
3. Identify long-running transactions, idle-in-transaction sessions, lock waits and slow operations using sanitized diagnostics.
4. Avoid raising pool maximum until the full server connection budget and memory/resource constraints have been recalculated.
5. Escalate persistent saturation to the application/database owner; any worker or pool configuration change follows deployment approval and a controlled validation run.

## Database unavailable runbook

1. Confirm scope: application-only, host/network, PostgreSQL service, authentication, or a single database.
2. Collect service state, endpoint reachability, PostgreSQL startup/log status and application connection errors without collecting credentials or full DSNs.
3. Check whether the database is in recovery, whether connection slots are exhausted, and whether storage is critically constrained.
4. Do not repeatedly restart PostgreSQL or delete lock/PID files. Escalate to the database owner with exact timestamps and sanitized evidence.
5. Recovery actions require an approved incident/change record and a fresh read-only health check afterward. Use PG-9.3/PG-11 recovery procedures for restore operations; do not improvise restore commands.

## Credential unavailable runbook

1. Verify which Windows identity is executing the application and compare it with the DPAPI CurrentUser identity that protected the credential.
2. Confirm that the expected credential index/metadata exists without opening, printing or copying secret material.
3. Escalate to the credential owner; do not substitute a personal account, hard-code a password, or place secrets in environment files committed to source control.
4. Restore protected credential access using the approved DPAPI/key continuity procedure and dual control where required.
5. Verify authentication through the application runtime without logging the password or connection string; record only pass/fail, identity class and evidence reference.

## Escalation record

Maintain the following outside source control: primary on-call role, secondary on-call role, incident commander role, response windows, service owner, database owner, security owner, and approved contact system. Record acknowledgement, escalation and recovery timestamps in the organization's incident system. The JSON acceptance report includes only policy references and pass/fail evidence, not contact destinations.
