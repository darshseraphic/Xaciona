# PG-9.4.6 Non-Destructive Operational Drill Plan

All drills below are tabletop, offline simulation, or harmless delivery tests. They must not stop/restart PostgreSQL, rotate real credentials, run destructive SQL, modify production SQLite, or send load to production. Each record must include a facilitator, timezone-aware completion timestamp, evidence reference, result `passed`, and `non_destructive=true`.

| Drill key | Exercise | Pass criteria | Evidence to retain |
|---|---|---|---|
| `alert_route_test` | Send a controlled test notification through each configured severity route | Intended recipient role receives the message; acknowledgement and escalation owner are clear | Sanitized delivery confirmation with no contact secrets |
| `connection_budget_overcommit_simulation` | Use the offline connection-budget calculator with an intentionally excessive worker/pool combination | Calculator flags insufficient headroom without connecting to or changing PostgreSQL | Input values, expected/actual result and reviewer |
| `pool_exhaustion_tabletop` | Walk through the pool-exhaustion runbook using synthetic symptoms | Team captures pool metrics, identifies connection budget and selects escalation without increasing limits blindly | Tabletop notes and action owners |
| `service_startup_shutdown_tabletop` | Walk through start/stop and graceful drain decision points | Owners, change gates, checks and rollback criteria are clear; no service control is performed | Tabletop notes and runbook revision |
| `credential_recovery_tabletop` | Walk through DPAPI identity mismatch and protected credential recovery | Correct owner and identity are identified; secret material is not revealed; application-context verification plan is documented | Sanitized exercise record |
| `tls_certificate_expiry_tabletop` | Simulate certificate inside the expiry alert window and invalid chain/hostname outcomes | Renewal escalation and fail-closed connection behavior are documented | Synthetic certificate-check output; no private key |
| `backup_restore_recovery_review` | Review the accepted PG-9.3 restore and restart evidence and map it to the approved incident procedure | Report status, scope, cleanup and five PG-6 waiver exclusions are understood; no new restore is performed | PG-9.3 report references and reviewer notes |
| `audit_and_durable_file_integrity_review` | Walk through recurring audit-chain and durable-file manifest verification | Review cadence, owner, mismatch escalation and hold/deletion exception process are explicit | Checklist and integrity review record |

## Drill safety contract

The acceptance validator checks that every drill record explicitly says `non_destructive=true`. This is an operator attestation, not an independent sensor. A drill that actually needs a restart, credential rotation, TLS deployment, restore or database mutation must be separately planned and authorized, performed against an appropriate disposable environment, and evidenced independently. Do not mark a tabletop as a live failover or restore exercise.

## Completion

PG-9.4.6 may be approved only after PG-9.4.2 through PG-9.4.5 pass, all required drill records pass, and the final acceptance owner records an explicit timezone-aware approval timestamp. `scripts/database/pg94_operations.py` creates the consolidated report but does not sign on behalf of an operator.
